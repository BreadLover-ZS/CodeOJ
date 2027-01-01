"""G4 匿名盲评导出：隐藏组别、模型与引用/降级等可能暴露方法的信息。

用法：python evaluation/export_blind_review.py <out-dir> [--seed 42]
输出：blind-review.csv（UTF-8 BOM）、blind-key.json（仅协调人保管）、blind-manifest.json。
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from pathlib import Path

GROUPS = ["baseline", "tool_agent", "full"]


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out_dir")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    dataset_path = Path(meta["dataset"])
    samples = {}
    if dataset_path.exists():
        for line in dataset_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                samples[row["sampleId"]] = row
    rows = []
    for group in GROUPS:
        raw = out_dir / group / "raw.jsonl"
        if not raw.exists():
            continue
        for line in raw.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            result = rec.get("modelResult") or rec.get("parsedResult") or {}
            rows.append({
                "group": group, "record": rec, "result": result,
            })
    if not rows:
        raise SystemExit("no raw records found")
    rng = random.Random(args.seed)
    blind_rows = []
    for item in rows:
        rec = item["record"]
        result = item["result"] if isinstance(item["result"], dict) else {}
        sample = samples.get(rec["sampleId"], {})
        verdict = (sample.get("judgeInfo") or {}).get("verdict") or ""
        code = sample.get("code") or ""
        diagnosis = str(result.get("diagnosis") or "")
        hint = str(result.get("hint") or "")
        if not diagnosis and not hint:
            diagnosis = str(rec.get("rawOutput") or "")[:1500]
        blind_rows.append({
            "_group": item["group"],
            "sampleId": rec["sampleId"],
            "category": rec.get("category") or "",
            "verdict": verdict,
            "allowedHintLevel": int(sample.get("allowedHintLevel") or 0),
            "code": code,
            "diagnosis": diagnosis,
            "hint": hint,
            "knowledgePoints": "；".join(str(x) for x in (result.get("knowledgePoints") or [])),
            "followUpQuestion": str(result.get("followUpQuestion") or ""),
            "reviewerA": "",
            "reviewerB": "",
            "arbitrator": "",
            "finalQuality": "",
            "notes": "",
        })
    rng.shuffle(blind_rows)
    key = []
    for i, row in enumerate(blind_rows):
        blind_id = f"B-{i + 1:04d}"
        key.append({"blindId": blind_id, "group": row.pop("_group"), "sampleId": row["sampleId"]})
        row["blindId"] = blind_id
        # 将 blindId 放到第一列
        ordered = {"blindId": blind_id}
        ordered.update({k: v for k, v in row.items() if k != "blindId"})
        blind_rows[i] = ordered
    (out_dir / "blind-key.json").write_text(
        json.dumps(key, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    columns = list(blind_rows[0].keys())
    with (out_dir / "blind-review.csv").open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(blind_rows)
    manifest = {
        "generatedAt": __import__("time").strftime("%Y-%m-%dT%H:%M:%S"),
        "seed": args.seed,
        "formal": bool(meta.get("formal")),
        "rowCount": len(blind_rows),
        "groupCounts": {g: sum(1 for k in key if k["group"] == g) for g in GROUPS},
        "blindColumns": columns,
        "hiddenFields": ["group", "model", "promptVersion", "indexVersion", "citations",
                         "retrievalDegraded", "templateDegraded", "repairUsed", "tokenUsage"],
        "keyFile": "blind-key.json",
        "note": "盲评表不含组别/模型/引用与降级标记；协调人单独保管 blind-key.json。",
    }
    (out_dir / "blind-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"blind rows={len(blind_rows)} counts={manifest['groupCounts']}")


if __name__ == "__main__":
    main()
