"""G4 汇总脚本：只从三组 raw.jsonl 汇总指标，不手工改数字。

用法：python evaluation/summarize_eval.py <out-dir>
输出 summary.json / summary.md；受控自测 formal=false 时不做发布门禁结论。
"""
from __future__ import annotations

import argparse
import json
import math
import time
from pathlib import Path
from typing import Any

GROUPS = ["baseline", "tool_agent", "full"]


def p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def summarize_group(records: list[dict[str, Any]], price: dict[str, Any]) -> dict[str, Any]:
    n = len(records)
    latencies = [float(r.get("latencyMs") or 0) for r in records]
    usage_rows = [r.get("tokenUsage") or {} for r in records]
    prompt_tokens = sum(int(u.get("prompt_tokens") or 0) for u in usage_rows)
    completion_tokens = sum(int(u.get("completion_tokens") or 0) for u in usage_rows)
    total_tokens = sum(int(u.get("total_tokens") or 0) for u in usage_rows) or (prompt_tokens + completion_tokens)
    cost = None
    if price.get("inputPer1k") is not None and price.get("outputPer1k") is not None:
        cost = round(prompt_tokens / 1000 * float(price["inputPer1k"])
                     + completion_tokens / 1000 * float(price["outputPer1k"]), 6)
    schema_valid = sum(1 for r in records if r.get("schemaValid"))
    non_template_success = sum(1 for r in records if r.get("status") == "SUCCEEDED" and not r.get("templateDegraded"))
    template = sum(1 for r in records if r.get("templateDegraded"))
    repair = sum(1 for r in records if r.get("repairUsed"))
    retrieval_degraded = sum(1 for r in records if r.get("retrievalDegraded"))
    citations = [int(r.get("citationCount") or 0) for r in records]
    duplicate_digest_conflicts = 0
    seen: dict[str, set[str]] = {}
    for r in records:
        seen.setdefault(r["sampleId"], set()).add(str(r.get("resultDigest")))
    duplicate_digest_conflicts = sum(1 for vals in seen.values() if len(vals) > 1)
    return {
        "count": n,
        "schemaValidRate": round(schema_valid / n, 4) if n else 0.0,
        "successNonTemplateRate": round(non_template_success / n, 4) if n else 0.0,
        "templateDegradedRate": round(template / n, 4) if n else 0.0,
        "formatRepairRate": round(repair / n, 4) if n else 0.0,
        "retrievalDegradedRate": round(retrieval_degraded / n, 4) if n else 0.0,
        "citationAvg": round(sum(citations) / n, 4) if n else 0.0,
        "citationTotal": sum(citations),
        "latencyP95Ms": round(p95(latencies), 2),
        "latencyAvgMs": round(sum(latencies) / n, 2) if n else 0.0,
        "tokenPrompt": prompt_tokens,
        "tokenCompletion": completion_tokens,
        "tokenTotal": total_tokens,
        "cost": cost,
        "duplicateDigestConflicts": duplicate_digest_conflicts,
        "byStatus": {s: sum(1 for r in records if r.get("status") == s) for s in sorted({r.get("status") for r in records})},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="三组对照 raw.jsonl 汇总")
    parser.add_argument("out_dir")
    parser.add_argument("--price-input-per-1k", type=float, default=None,
                        help="可选：后验成本单价（元/1k 输入缓存未命中 token），不修改 raw.jsonl")
    parser.add_argument("--price-output-per-1k", type=float, default=None,
                        help="可选：后验成本单价（元/1k 输出 token），不修改 raw.jsonl")
    args = parser.parse_args()
    if (args.price_input_per_1k is None) != (args.price_output_per_1k is None):
        raise SystemExit("both --price-input-per-1k and --price-output-per-1k are required together")
    out_dir = Path(args.out_dir)
    meta_path = out_dir / "meta.json"
    if not meta_path.exists():
        raise SystemExit(f"missing {meta_path}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    price = meta.get("price") or {}
    if args.price_input_per_1k is not None:
        price = {"inputPer1k": args.price_input_per_1k, "outputPer1k": args.price_output_per_1k,
                 "source": "postRunCliPriceOverride"}
    groups: dict[str, Any] = {}
    records_by_group: dict[str, list[dict[str, Any]]] = {}
    sample_sets: dict[str, set[str]] = {}
    invariants: list[str] = []
    for g in GROUPS:
        path = out_dir / g / "raw.jsonl"
        if not path.exists():
            invariants.append(f"missing raw.jsonl for {g}")
            continue
        recs = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        records_by_group[g] = recs
        sample_sets[g] = {r["sampleId"] for r in recs}
        groups[g] = summarize_group(recs, price)
        if len(sample_sets[g]) != len(recs):
            invariants.append(f"duplicate sampleId records in {g}")
    present = list(records_by_group)
    if len(present) == 3:
        base = sample_sets[present[0]]
        for g in present[1:]:
            if sample_sets[g] != base:
                invariants.append(f"sample set mismatch: {present[0]} vs {g}")
    expected = set(meta.get("sampleIds") or [])
    for g in present:
        if expected and sample_sets[g] != expected:
            invariants.append(f"sample set mismatch meta vs {g}")
    formal = bool(meta.get("formal"))
    gates: dict[str, bool] | None = None
    if formal and len(present) == 3:
        f = groups["full"]
        gates = {
            "schemaValidRate100": f["schemaValidRate"] == 1.0,
            "successNonTemplate85": f["successNonTemplateRate"] >= 0.85,
            "templateDegraded10": f["templateDegradedRate"] <= 0.10,
            "formatRepair20": f["formatRepairRate"] <= 0.20,
            "aiPipelineN100": True,
        }
        if any(not v for v in gates.values()):
            invariants.append("formal gates failed")
    model = (records_by_group.get("full") or records_by_group.get("baseline") or [{}])[0].get("model")
    if formal:
        quality_label = "PENDING_HUMAN_REVIEW"
    elif str(model or "").startswith("controlled"):
        quality_label = "NOT_FORMAL_CONTROLLED_SELF_TEST"
    else:
        quality_label = "NOT_FORMAL_REAL_MODEL_PENDING_HUMAN_REVIEW"
    summary = {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "outDir": str(out_dir),
        "runId": meta.get("runId"),
        "formal": formal,
        "datasetApproval": meta.get("datasetApproval"),
        "datasetHash": meta.get("datasetHash"),
        "sampleCount": meta.get("sampleCount"),
        "price": price,
        "groups": groups,
        "formalGates": gates,
        "qualityEvaluation": quality_label,
        "invariantErrors": invariants,
        "structuralOk": not invariants,
        "model": model,
        "promptVersions": {g: sorted({r.get("promptVersion") for r in recs}) for g, recs in records_by_group.items()},
        "indexVersions": sorted({r.get("indexVersion") for r in records_by_group.get("full", []) if r.get("indexVersion")}),
        "embeddingModels": sorted({r.get("embeddingModel") for r in records_by_group.get("full", []) if r.get("embeddingModel")}),
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = [
        "# 三组对照汇总", "",
        f"- 数据集审批：`{summary['datasetApproval']}`；formal={summary['formal']}；样本数：{summary['sampleCount']}",
        f"- 模型：`{summary['model']}`；indexVersion：{summary['indexVersions'] or '未使用'}；"
        f"Embedding：{summary['embeddingModels'] or '未使用'}",
        f"- 质量评分：`{summary['qualityEvaluation']}`（人工双评未完成时不得当作发布结论）", "",
        "| 组别 | 样本 | 成功率(非模板) | Schema合法率 | 模板降级率 | 格式修复率 | 检索降级率 | 引用均值 | p95(ms) | Token总数 | 成本 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for g in GROUPS:
        if g not in groups:
            continue
        s = groups[g]
        lines.append(
            f"| {g} | {s['count']} | {s['successNonTemplateRate']:.2%} | {s['schemaValidRate']:.2%} | "
            f"{s['templateDegradedRate']:.2%} | {s['formatRepairRate']:.2%} | {s['retrievalDegradedRate']:.2%} | "
            f"{s['citationAvg']:.2f} | {s['latencyP95Ms']:.1f} | {s['tokenTotal']} | "
            f"{s['cost'] if s['cost'] is not None else '未配置单价'} |"
        )
    lines += [
        "", f"- 结构不变量错误：{invariants or '无'}",
        f"- 说明：formal=false 的结果仅作工程参考（当前质量状态 `{quality_label}`），不得替代人工双评或作为发布门禁结论。",
    ]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    if invariants:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
