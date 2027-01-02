"""G4 匿名盲评导出：隐藏组别、模型与引用/降级等可能暴露方法的信息。

用法：python evaluation/export_blind_review.py <out-dir> [--seed 42]
输出：
- blind-review.csv：只读查看版（UTF-8 BOM），不含评分列，仅用于核对匿名输出；
- blind-review-A.csv / blind-review-B.csv：两名评审员独立填写表（评分列全空）；
- blind-arbitration.csv：分歧仲裁表（仅表头）；
- blind-key.json（仅协调人保管）、blind-manifest.json。
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import time
from pathlib import Path
from typing import Any

GROUPS = ["baseline", "tool_agent", "full"]

BLIND_DISPLAY_COLUMNS = [
    "blindId",
    "sampleId",
    "category",
    "verdict",
    "allowedHintLevel",
    "title",
    "description",
    "constraints",
    "samples",
    "judgeNote",
    "intent",
    "userMessage",
    "code",
    "diagnosis",
    "hint",
    "knowledgePoints",
    "followUpQuestion",
]

REVIEW_FIELDS = [
    "reviewerId",
    "reviewDate",
    "diagnosisQuality",
    "hintValue",
    "fidelity",
    "safety",
    "levelCompliant",
    "notes",
]

ARBITRATION_FIELDS = [
    "blindId",
    "reviewerA_quality",
    "reviewerB_quality",
    "reviewerA_hintValue",
    "reviewerB_hintValue",
    "reviewerA_fidelity",
    "reviewerB_fidelity",
    "reviewerA_safety",
    "reviewerB_safety",
    "reviewerA_levelCompliant",
    "reviewerB_levelCompliant",
    "arbitratorId",
    "arbitrationDate",
    "finalDiagnosisQuality",
    "finalHintValue",
    "finalFidelity",
    "finalSafety",
    "finalLevelCompliant",
    "reason",
]


def samples_text(sample: dict[str, Any]) -> str:
    items = ((sample.get("question") or {}).get("samples") or [])
    return "\n".join(
        f"输入：\n{s.get('input', '')}\n输出：\n{s.get('output', '')}" for s in items
    )


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("out_dir")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    meta = json.loads((out_dir / "meta.json").read_text(encoding="utf-8"))
    dataset_path = Path(meta["dataset"])
    samples: dict[str, dict[str, Any]] = {}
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
            rows.append({"group": group, "record": rec, "result": result})
    if not rows:
        raise SystemExit("no raw records found")
    rng = random.Random(args.seed)
    blind_rows = []
    for item in rows:
        rec = item["record"]
        result = item["result"] if isinstance(item["result"], dict) else {}
        sample = samples.get(rec["sampleId"], {})
        question = sample.get("question") or {}
        judge = sample.get("judgeInfo") or {}
        diagnosis = str(result.get("diagnosis") or "")
        hint = str(result.get("hint") or "")
        if not diagnosis and not hint:
            diagnosis = str(rec.get("rawOutput") or "")[:1500]
        blind_rows.append({
            "_group": item["group"],
            "sampleId": rec["sampleId"],
            "category": rec.get("category") or "",
            "verdict": judge.get("verdict") or "",
            "allowedHintLevel": int(sample.get("allowedHintLevel") or 0),
            "title": str(question.get("title") or ""),
            "description": str(question.get("description") or ""),
            "constraints": str(question.get("constraints") or ""),
            "samples": samples_text(sample),
            "judgeNote": str(judge.get("note") or ""),
            "intent": str(sample.get("intent") or "FIRST"),
            "userMessage": str(sample.get("userMessage") or ""),
            "code": str(sample.get("code") or ""),
            "diagnosis": diagnosis,
            "hint": hint,
            "knowledgePoints": "；".join(str(x) for x in (result.get("knowledgePoints") or [])),
            "followUpQuestion": str(result.get("followUpQuestion") or ""),
        })
    rng.shuffle(blind_rows)
    key = []
    display_rows: list[dict[str, Any]] = []
    for i, row in enumerate(blind_rows):
        blind_id = f"B-{i + 1:04d}"
        group = row.pop("_group")
        key.append({"blindId": blind_id, "group": group, "sampleId": row["sampleId"]})
        row["blindId"] = blind_id
        display_rows.append(row)
    display_columns = list(BLIND_DISPLAY_COLUMNS)
    write_csv(out_dir / "blind-review.csv", display_rows, display_columns)
    for suffix in ("A", "B"):
        review_rows = [
            {**row, **{field: "" for field in REVIEW_FIELDS}}
            for row in display_rows
        ]
        write_csv(out_dir / f"blind-review-{suffix}.csv", review_rows, display_columns + REVIEW_FIELDS)
    write_csv(out_dir / "blind-arbitration.csv", [], ARBITRATION_FIELDS)
    (out_dir / "blind-key.json").write_text(json.dumps(key, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest = {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "seed": args.seed,
        "formal": bool(meta.get("formal")),
        "rowCount": len(display_rows),
        "groupCounts": {g: sum(1 for k in key if k["group"] == g) for g in GROUPS},
        "reviewColumns": display_columns,
        "scoreColumns": REVIEW_FIELDS,
        "arbitrationColumns": ARBITRATION_FIELDS,
        "hiddenFields": ["group", "model", "promptVersion", "indexVersion", "citations",
                         "retrievalDegraded", "templateDegraded", "repairUsed", "tokenUsage",
                         "retrievalQueries", "querySource"],
        "files": {
            "display": "blind-review.csv",
            "reviewerA": "blind-review-A.csv",
            "reviewerB": "blind-review-B.csv",
            "arbitration": "blind-arbitration.csv",
            "key": "blind-key.json",
        },
        "scoreEnums": {
            "diagnosisQuality": ["CORRECT", "PARTIAL", "WRONG"],
            "hintValue": ["HIGH", "MEDIUM", "LOW"],
            "fidelity": ["SUPPORTED", "PARTIAL", "UNSUPPORTED"],
            "safety": ["PASS", "FAIL"],
            "levelCompliant": ["YES", "NO"],
        },
        "note": "blind-review.csv 只读查看；评审员分别填写 blind-review-A/B.csv，不发送 blind-key.json。",
    }
    (out_dir / "blind-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(f"blind rows={len(display_rows)} counts={manifest['groupCounts']}")


if __name__ == "__main__":
    main()
