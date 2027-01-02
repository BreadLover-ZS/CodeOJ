"""第六轮人工评审工作流：数据审核包导出、独立评审校验、差异/汇总输出与盲评导入校验。

约束：
- 只读原始数据集与评审表，默认把校验结果和差异写入独立 --out-dir，禁止覆盖 A/B 原始表；
- 从未审核到审核完成由真实评审员填写，脚本不代填评分、不自动修改数据集 review.status；
- 本模块同时提供可公开的空模板导出，真实样本评审包放在私有 outputs/local/round6/<ts>/。

用法见 docs/ai/人工评审操作指南.md。
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import time
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

from export_blind_review import ARBITRATION_FIELDS as BLIND_ARBITRATION_COLUMNS  # noqa: E402
from export_blind_review import BLIND_DISPLAY_COLUMNS  # noqa: E402
from export_blind_review import REVIEW_FIELDS as BLIND_REVIEW_FIELDS  # noqa: E402

SCHEMA_VERSION = "round6-review-v1"
SUBMISSION_DECISIONS = ["VALID", "INVALID", "NEEDS_CHANGE"]
BLIND_SCORE_ENUMS = {
    "diagnosisQuality": ["CORRECT", "PARTIAL", "WRONG"],
    "hintValue": ["HIGH", "MEDIUM", "LOW"],
    "fidelity": ["SUPPORTED", "PARTIAL", "UNSUPPORTED"],
    "safety": ["PASS", "FAIL"],
    "levelCompliant": ["YES", "NO"],
}
SCORE_FIELDS = list(BLIND_SCORE_ENUMS)

SUBMISSION_REVIEW_COLUMNS = [
    "sampleId", "recordHash", "category", "verdict", "allowedHintLevel", "intent",
    "title", "description", "constraints", "samples", "judgeNote", "userMessage",
    "code", "initialDiagnosis", "initialExpectedDirection",
    "reviewDecision", "suggestedDiagnosis", "reviewerId", "reviewDate", "notes",
]
RETRIEVAL_REVIEW_COLUMNS = [
    "queryId", "recordHash", "query", "language", "expectedDocumentIds", "noResult",
    "reviewDecision", "confirmedDocumentIds", "confirmedNoResult", "suggestedQuery",
    "reviewerId", "reviewDate", "notes",
]
SUBMISSION_ARBITRATION_COLUMNS = [
    "sampleId", "recordHash", "reviewerA_decision", "reviewerB_decision",
    "arbitratorId", "arbitrationDate", "finalDecision", "reason", "suggestedDiagnosis",
]
RETRIEVAL_ARBITRATION_COLUMNS = [
    "queryId", "recordHash", "reviewerA_decision", "reviewerB_decision",
    "arbitratorId", "arbitrationDate", "finalDecision", "reason",
    "confirmedDocumentIds", "confirmedNoResult",
]


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def hash_line(line: str) -> str:
    return hashlib.sha256(line.strip().encode("utf-8")).hexdigest()


def load_jsonl_with_hashes(path: Path, id_field: str) -> tuple[list[dict[str, Any]], dict[str, str]]:
    rows: list[dict[str, Any]] = []
    hashes: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        rid = str(row.get(id_field) or "")
        if not rid:
            raise SystemExit(f"{path}: missing {id_field}")
        rows.append(row)
        hashes[rid] = hash_line(line)
    return rows, hashes


def write_csv(path: Path, rows: list[dict[str, Any]], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)


def read_csv(path: Path) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        columns = list(reader.fieldnames or [])
        rows = [{k: (v or "").strip() for k, v in row.items() if k is not None} for row in reader]
    return columns, rows


def add_error(errors: list[dict[str, Any]], code: str, file: str, row_id: str, message: str) -> None:
    errors.append({"code": code, "file": file, "rowId": row_id, "message": message})


def ensure_out_dir(package_dir: Path, out_dir: Path) -> None:
    if out_dir.resolve() == package_dir.resolve():
        raise SystemExit("OUT_DIR_MUST_DIFFER: 校验输出目录不能与评审包输入目录相同，禁止覆盖原始表")


def _submission_row(sample: dict[str, Any], record_hash: str) -> dict[str, Any]:
    question = sample.get("question") or {}
    judge = sample.get("judgeInfo") or {}
    label = sample.get("initialLabel") or {}
    return {
        "sampleId": sample["sampleId"],
        "recordHash": record_hash,
        "category": sample.get("category") or "",
        "verdict": judge.get("verdict") or "",
        "allowedHintLevel": int(sample.get("allowedHintLevel") or 0),
        "intent": sample.get("intent") or "FIRST",
        "title": question.get("title") or "",
        "description": question.get("description") or "",
        "constraints": question.get("constraints") or "",
        "samples": "\n".join(
            f"输入：\n{s.get('input', '')}\n输出：\n{s.get('output', '')}"
            for s in (question.get("samples") or [])
        ),
        "judgeNote": judge.get("note") or "",
        "userMessage": sample.get("userMessage") or "",
        "code": sample.get("code") or "",
        "initialDiagnosis": label.get("diagnosis") or "",
        "initialExpectedDirection": label.get("expectedDirection") or "",
        "reviewDecision": "",
        "suggestedDiagnosis": "",
        "reviewerId": "",
        "reviewDate": "",
        "notes": "",
    }


def _retrieval_row(query: dict[str, Any], record_hash: str) -> dict[str, Any]:
    return {
        "queryId": query["queryId"],
        "recordHash": record_hash,
        "query": query.get("query") or "",
        "language": query.get("language") or "java",
        "expectedDocumentIds": ";".join(str(x) for x in (query.get("expectedDocumentIds") or [])),
        "noResult": str(bool(query.get("noResult"))).lower(),
        "reviewDecision": "",
        "confirmedDocumentIds": "",
        "confirmedNoResult": "",
        "suggestedQuery": "",
        "reviewerId": "",
        "reviewDate": "",
        "notes": "",
    }


def export_data_review(package_dir: Path, samples_path: Path, retrieval_path: Path) -> dict[str, Any]:
    """导出 60 提交 + 32 检索问题的人工数据审核空表（所有填写列留空）。"""
    samples, sample_hashes = load_jsonl_with_hashes(samples_path, "sampleId")
    queries, query_hashes = load_jsonl_with_hashes(retrieval_path, "queryId")
    existing_files = [
        package_dir / name for name in (
            "submission-review-A.csv", "submission-review-B.csv",
            "retrieval-review-A.csv", "retrieval-review-B.csv",
            "submission-arbitration.csv", "retrieval-arbitration.csv",
        )
    ]
    if any(p.exists() for p in existing_files):
        raise SystemExit("REFUSE_OVERWRITE: 目标目录已有评审表；请使用新的私有目录，本工具不覆盖原始表")
    package_dir.mkdir(parents=True, exist_ok=True)
    submission_rows = [_submission_row(s, sample_hashes[s["sampleId"]]) for s in samples]
    retrieval_rows = [_retrieval_row(q, query_hashes[q["queryId"]]) for q in queries]
    for suffix in ("A", "B"):
        write_csv(package_dir / f"submission-review-{suffix}.csv", submission_rows, SUBMISSION_REVIEW_COLUMNS)
        write_csv(package_dir / f"retrieval-review-{suffix}.csv", retrieval_rows, RETRIEVAL_REVIEW_COLUMNS)
    write_csv(package_dir / "submission-arbitration.csv", [], SUBMISSION_ARBITRATION_COLUMNS)
    write_csv(package_dir / "retrieval-arbitration.csv", [], RETRIEVAL_ARBITRATION_COLUMNS)
    manifest = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": now_iso(),
        "kind": "data-review",
        "datasets": {
            "samples": {"path": str(samples_path), "sha256": sha256_file(samples_path), "count": len(samples)},
            "retrieval": {"path": str(retrieval_path), "sha256": sha256_file(retrieval_path), "count": len(queries)},
        },
        "submissionHashes": sample_hashes,
        "retrievalHashes": query_hashes,
        "reviewStatus": {
            "samples": sorted({(s.get("review") or {}).get("status") or "MISSING" for s in samples}),
            "retrieval": sorted({(q.get("review") or {}).get("status") or "MISSING" for q in queries}),
        },
        "decisionEnums": {"submission": SUBMISSION_DECISIONS, "retrieval": SUBMISSION_DECISIONS},
        "files": {
            "submissionA": "submission-review-A.csv",
            "submissionB": "submission-review-B.csv",
            "retrievalA": "retrieval-review-A.csv",
            "retrievalB": "retrieval-review-B.csv",
            "submissionArbitration": "submission-arbitration.csv",
            "retrievalArbitration": "retrieval-arbitration.csv",
        },
        "note": "A/B 表由两名独立评审员分别填写；脚本不代填评分、不覆盖原始表、不自动修改数据集 review.status。",
    }
    (package_dir / "package-manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (package_dir / "README.md").write_text(
        "# 数据审核包（空表）\n\n"
        "- 提交样本：`submission-review-A.csv` / `submission-review-B.csv`（同一批 "
        f"{len(samples)} 条，评审员 A/B 各自独立填写）。\n"
        "- 检索问题：`retrieval-review-A.csv` / `retrieval-review-B.csv`（同一批 "
        f"{len(queries)} 条）。\n"
        "- 分歧仲裁：`submission-arbitration.csv` / `retrieval-arbitration.csv`，仅对 A/B "
        "结论不一致的条目填写。\n"
        "- 字段解释与命令见仓库 `docs/ai/人工评审操作指南.md`；`package-manifest.json` "
        "保存原始哈希与版本，禁止手工改动表内 `recordHash`。\n"
        "- 填写结论枚举：`VALID` / `INVALID` / `NEEDS_CHANGE`；`INVALID` 或 `NEEDS_CHANGE` "
        "必须在 `notes` 写原因，`NEEDS_CHANGE` 时在建议列写修改内容。\n",
        encoding="utf-8",
    )
    return {
        "schemaVersion": SCHEMA_VERSION,
        "packageDir": str(package_dir),
        "submissionCount": len(samples),
        "retrievalCount": len(queries),
        "manifest": manifest,
    }


def _validate_review_file(
    *,
    path: Path,
    kind: str,
    expected_hashes: dict[str, str],
    id_field: str,
    required_columns: list[str],
    errors: list[dict[str, Any]],
) -> dict[str, dict[str, str]]:
    if not path.exists():
        add_error(errors, "MISSING_FILE", path.name, "", "评审表文件不存在")
        return {}
    columns, rows = read_csv(path)
    missing_cols = [c for c in required_columns if c not in columns]
    if missing_cols:
        add_error(errors, "MISSING_COLUMN", path.name, "", f"缺少列: {', '.join(missing_cols)}")
    result: dict[str, dict[str, str]] = {}
    for row_no, row in enumerate(rows, start=2):
        rid = row.get(id_field, "")
        if not rid:
            add_error(errors, "MISSING_ID", path.name, f"line:{row_no}", "ID 为空")
            continue
        if rid in result:
            add_error(errors, "DUPLICATE_ID", path.name, rid, "评审表中出现重复 ID")
            continue
        if rid not in expected_hashes:
            add_error(errors, "UNKNOWN_ID", path.name, rid, "ID 不在原始数据集中")
            continue
        if row.get("recordHash", "") != expected_hashes[rid]:
            add_error(errors, "VERSION_MISMATCH", path.name, rid, "recordHash 与原始数据集不一致")
        if not row.get("reviewerId", ""):
            add_error(errors, "MISSING_REVIEWER", path.name, rid, "缺少 reviewerId（独立审核）")
        if not row.get("reviewDate", ""):
            add_error(errors, "MISSING_REVIEW_DATE", path.name, rid, "缺少 reviewDate")
        decision = row.get("reviewDecision", "")
        if decision not in SUBMISSION_DECISIONS:
            add_error(errors, "INVALID_DECISION", path.name, rid,
                      f"reviewDecision={decision!r} 非法，允许 {SUBMISSION_DECISIONS}")
        elif decision != "VALID" and not row.get("notes", ""):
            add_error(errors, "MISSING_CHANGE_NOTE", path.name, rid,
                      f"{decision} 必须在 notes 写明原因/修改建议")
        result[rid] = row
    missing_ids = sorted(set(expected_hashes) - set(result))
    for rid in missing_ids:
        add_error(errors, "MISSING_ID", path.name, rid, "缺少该 ID 的评审行")
    return result


def _load_arbitration(
    path: Path,
    *,
    id_field: str,
    expected_hashes: dict[str, str],
    required_columns: list[str],
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    if not path.exists():
        add_error(errors, "MISSING_FILE", path.name, "", "仲裁表文件不存在")
        return result
    columns, rows = read_csv(path)
    missing_cols = [c for c in required_columns if c not in columns]
    if missing_cols:
        add_error(errors, "MISSING_COLUMN", path.name, "", f"缺少列: {', '.join(missing_cols)}")
    for row in rows:
        rid = row.get(id_field, "")
        if not rid:
            add_error(errors, "MISSING_ID", path.name, "仲裁表", "仲裁行 ID 为空")
            continue
        if rid in result:
            add_error(errors, "DUPLICATE_ID", path.name, rid, "仲裁表出现重复 ID")
            continue
        if rid not in expected_hashes:
            add_error(errors, "UNKNOWN_ID", path.name, rid, "仲裁 ID 不在原始数据集中")
            continue
        if row.get("recordHash", "") != expected_hashes[rid]:
            add_error(errors, "VERSION_MISMATCH", path.name, rid, "仲裁行 recordHash 与原始数据集不一致")
        result[rid] = row
    return result


def _validate_arbitration_fields(
    row: dict[str, str],
    path_name: str,
    rid: str,
    decision_enum: list[str],
    errors: list[dict[str, Any]],
) -> bool:
    ok = True
    if row.get("finalDecision", "") not in decision_enum:
        add_error(errors, "INVALID_DECISION", path_name, rid,
                  f"finalDecision={row.get('finalDecision', '')!r} 非法")
        ok = False
    if not row.get("arbitratorId", ""):
        add_error(errors, "MISSING_ARBITRATOR", path_name, rid, "缺少仲裁人 arbitratorId")
        ok = False
    if not row.get("arbitrationDate", ""):
        add_error(errors, "MISSING_ARBITRATION_DATE", path_name, rid, "缺少 arbitrationDate")
        ok = False
    if not row.get("reason", ""):
        add_error(errors, "MISSING_ARBITRATION_REASON", path_name, rid, "缺少仲裁理由 reason")
        ok = False
    return ok


def _validate_data_section(
    *,
    kind: str,
    package_dir: Path,
    id_field: str,
    expected_hashes: dict[str, str],
    review_columns: list[str],
    arbitration_columns: list[str],
    source_label: str,
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
) -> dict[str, Any]:
    a = _validate_review_file(
        path=package_dir / f"{source_label}-review-A.csv",
        kind=kind, expected_hashes=expected_hashes, id_field=id_field,
        required_columns=review_columns, errors=errors,
    )
    b = _validate_review_file(
        path=package_dir / f"{source_label}-review-B.csv",
        kind=kind, expected_hashes=expected_hashes, id_field=id_field,
        required_columns=review_columns, errors=errors,
    )
    a_path = f"{source_label}-review-A.csv"
    b_path = f"{source_label}-review-B.csv"
    arb_name = f"{kind}-arbitration.csv"
    arb = _load_arbitration(
        package_dir / arb_name, id_field=id_field, expected_hashes=expected_hashes,
        required_columns=arbitration_columns, errors=errors, warnings=warnings,
    )
    final_decisions: dict[str, str] = {}
    differences: list[dict[str, Any]] = []
    disputed = 0
    agreed = 0
    for rid in sorted(expected_hashes):
        ra = a.get(rid) or {}
        rb = b.get(rid) or {}
        da, db = ra.get("reviewDecision", ""), rb.get("reviewDecision", "")
        if ra.get("reviewerId") and rb.get("reviewerId") and ra["reviewerId"] == rb["reviewerId"]:
            add_error(errors, "REVIEWERS_NOT_INDEPENDENT", f"{a_path}/{b_path}", rid,
                      "A/B 的 reviewerId 相同，缺少独立审核")
        if da and db:
            if da == db:
                agreed += 1
                final_decisions[rid] = da
                if rid in arb:
                    warnings.append({"code": "ORPHAN_ARBITRATION", "file": arb_name, "rowId": rid,
                                     "message": "A/B 结论一致但存在仲裁行，已忽略该仲裁行"})
            else:
                disputed += 1
                ar = arb.get(rid)
                if not ar:
                    add_error(errors, "UNARBITRATED_DISAGREEMENT", arb_name, rid,
                              f"A/B 结论不一致（{da} vs {db}），缺少仲裁行")
                    differences.append({
                        id_field: rid, "recordHash": expected_hashes[rid],
                        "reviewerA_decision": da, "reviewerB_decision": db,
                        "arbitrationFinalDecision": "", "arbitrationReason": "",
                        "status": "UNARBITRATED",
                    })
                    continue
                fields_ok = _validate_arbitration_fields(ar, arb_name, rid, SUBMISSION_DECISIONS, errors)
                if ar.get("arbitratorId") and ar["arbitratorId"] in {ra.get("reviewerId"), rb.get("reviewerId")}:
                    add_error(errors, "ARBITRATOR_NOT_INDEPENDENT", arb_name, rid,
                              "仲裁人不能与评审员 A/B 为同一人")
                    fields_ok = False
                if fields_ok:
                    final_decisions[rid] = ar["finalDecision"]
                    differences.append({
                        id_field: rid, "recordHash": expected_hashes[rid],
                        "reviewerA_decision": da, "reviewerB_decision": db,
                        "arbitrationFinalDecision": ar["finalDecision"],
                        "arbitrationReason": ar.get("reason", ""),
                        "status": "ARBITRATED",
                    })
                else:
                    differences.append({
                        id_field: rid, "recordHash": expected_hashes[rid],
                        "reviewerA_decision": da, "reviewerB_decision": db,
                        "arbitrationFinalDecision": ar.get("finalDecision", ""),
                        "arbitrationReason": ar.get("reason", ""),
                        "status": "INVALID_ARBITRATION",
                    })
        elif da or db:
            final_decisions[rid] = da or db
    # 仲裁表额外未知争议 ID 已给出异常；已一致但有仲裁行给 warning
    decision_counts: dict[str, int] = {}
    for value in final_decisions.values():
        decision_counts[value] = decision_counts.get(value, 0) + 1
    return {
        "idField": id_field,
        "expectedCount": len(expected_hashes),
        "A": {"present": len(a), "file": a_path},
        "B": {"present": len(b), "file": b_path},
        "agreedCount": agreed,
        "disputedCount": disputed,
        "arbitrationRows": len(arb),
        "finalDecisionCounts": decision_counts,
        "finalDecisions": final_decisions,
        "differences": differences,
    }


def validate_data_review(
    package_dir: Path, out_dir: Path, samples_path: Path, retrieval_path: Path
) -> dict[str, Any]:
    ensure_out_dir(package_dir, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    manifest_path = package_dir / "package-manifest.json"
    if not manifest_path.exists():
        raise SystemExit(f"missing {manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    samples, sample_hashes = load_jsonl_with_hashes(samples_path, "sampleId")
    queries, query_hashes = load_jsonl_with_hashes(retrieval_path, "queryId")
    for label, path, hashes in (
        ("samples", samples_path, sample_hashes),
        ("retrieval", retrieval_path, query_hashes),
    ):
        expected_meta = (manifest.get("datasets") or {}).get(label) or {}
        if expected_meta.get("sha256") and expected_meta["sha256"] != sha256_file(path):
            add_error(errors, "DATASET_HASH_MISMATCH", path.name, label,
                      "当前数据集文件哈希与评审包 manifest 不一致（版本不匹配）")
        manifest_hashes = manifest.get("submissionHashes" if label == "samples" else "retrievalHashes") or {}
        if manifest_hashes and manifest_hashes != hashes:
            add_error(errors, "DATASET_HASH_MISMATCH", manifest_path.name, label,
                      "manifest 行哈希与当前数据集不一致（版本不匹配）")
    submission = _validate_data_section(
        kind="submission", package_dir=package_dir, id_field="sampleId",
        expected_hashes=sample_hashes, review_columns=SUBMISSION_REVIEW_COLUMNS,
        arbitration_columns=SUBMISSION_ARBITRATION_COLUMNS, source_label="submission",
        errors=errors, warnings=warnings,
    )
    retrieval = _validate_data_section(
        kind="retrieval", package_dir=package_dir, id_field="queryId",
        expected_hashes=query_hashes, review_columns=RETRIEVAL_REVIEW_COLUMNS,
        arbitration_columns=RETRIEVAL_ARBITRATION_COLUMNS, source_label="retrieval",
        errors=errors, warnings=warnings,
    )
    valid = not errors
    differences = submission["differences"] + retrieval["differences"]
    diff_columns = ["idField", "id", "recordHash", "reviewerA_decision", "reviewerB_decision",
                    "arbitrationFinalDecision", "arbitrationReason", "status"]
    diff_rows = []
    for item in differences:
        row = {k: v for k, v in item.items() if k not in ("sampleId", "queryId")}
        row["idField"] = "sampleId" if "sampleId" in item else "queryId"
        row["id"] = item.get("sampleId") or item.get("queryId") or ""
        diff_rows.append(row)
    write_csv(out_dir / "differences.csv", diff_rows, diff_columns)
    summary: dict[str, Any] = {}
    if valid:
        sub_final = submission["finalDecisions"]
        ret_final = retrieval["finalDecisions"]
        all_valid = all(v == "VALID" for v in sub_final.values()) and all(
            v == "VALID" for v in ret_final.values()
        )
        summary = {
            "generatedAt": now_iso(),
            "schemaVersion": manifest.get("schemaVersion"),
            "submission": {
                "count": len(sub_final),
                "valid": sorted(k for k, v in sub_final.items() if v == "VALID"),
                "invalid": sorted(k for k, v in sub_final.items() if v == "INVALID"),
                "needsChange": sorted(k for k, v in sub_final.items() if v == "NEEDS_CHANGE"),
            },
            "retrieval": {
                "count": len(ret_final),
                "valid": sorted(k for k, v in ret_final.items() if v == "VALID"),
                "invalid": sorted(k for k, v in ret_final.items() if v == "INVALID"),
                "needsChange": sorted(k for k, v in ret_final.items() if v == "NEEDS_CHANGE"),
            },
            "allApprovedByReviewers": all_valid,
            "datasetModified": False,
            "nextAction": (
                "评审结论全部有效；由负责人按审核流程确认并更新数据集 review.status，脚本未自动修改原始数据。"
                if all_valid else
                "存在 INVALID/NEEDS_CHANGE 条目，请按汇总结果修订并复审后再标记 APPROVED。"
            ),
        }
        final_rows = []
        for rid in sorted(sub_final):
            final_rows.append({"idField": "sampleId", "id": rid, "finalDecision": sub_final[rid],
                               "recordHash": sample_hashes[rid]})
        for rid in sorted(ret_final):
            final_rows.append({"idField": "queryId", "id": rid, "finalDecision": ret_final[rid],
                               "recordHash": query_hashes[rid]})
        write_csv(out_dir / "final-decisions.csv", final_rows,
                  ["idField", "id", "finalDecision", "recordHash"])
        (out_dir / "data-review-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    report = {
        "generatedAt": now_iso(),
        "kind": "data-review-validation",
        "packageDir": str(package_dir),
        "valid": valid,
        "errors": errors,
        "warnings": warnings,
        "submission": submission,
        "retrieval": retrieval,
        "differenceCount": len(differences),
        "summaryFile": "data-review-summary.json" if valid else None,
    }
    (out_dir / "validation-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _blind_score_tuple(row: dict[str, str]) -> tuple[str, ...]:
    return tuple(row.get(field, "") for field in SCORE_FIELDS)


def _validate_blind_score_row(
    row: dict[str, str],
    *,
    file_name: str,
    blind_id: str,
    columns: set[str],
    errors: list[dict[str, Any]],
) -> bool:
    ok = True
    for col in ["blindId", *BLIND_REVIEW_FIELDS]:
        if col not in columns:
            add_error(errors, "MISSING_COLUMN", file_name, blind_id, f"缺少列 {col}")
            return False
    if not row.get("reviewerId"):
        add_error(errors, "MISSING_REVIEWER", file_name, blind_id, "缺少 reviewerId（独立审核）")
        ok = False
    if not row.get("reviewDate"):
        add_error(errors, "MISSING_REVIEW_DATE", file_name, blind_id, "缺少 reviewDate")
        ok = False
    for field, allowed in BLIND_SCORE_ENUMS.items():
        value = row.get(field, "")
        if value not in allowed:
            add_error(errors, "INVALID_SCORE", file_name, blind_id,
                      f"{field}={value!r} 非法，允许 {allowed}")
            ok = False
    return ok


def validate_blind_review(package_dir: Path, out_dir: Path) -> dict[str, Any]:
    ensure_out_dir(package_dir, out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = package_dir / "blind-manifest.json"
    key_path = package_dir / "blind-key.json"
    if not manifest_path.exists():
        raise SystemExit(f"missing {manifest_path}")
    if not key_path.exists():
        raise SystemExit(f"missing {key_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    key = json.loads(key_path.read_text(encoding="utf-8"))
    key_map = {str(item["blindId"]): item for item in key}
    expected_ids = set(key_map)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if int(manifest.get("rowCount") or 0) != len(key_map):
        add_error(errors, "MANIFEST_KEY_MISMATCH", "blind-manifest.json", "",
                  "manifest.rowCount 与 blind-key.json 行数不一致")
    actual_counts: dict[str, int] = {}
    for item in key:
        actual_counts[item["group"]] = actual_counts.get(item["group"], 0) + 1
    expected_counts = manifest.get("groupCounts") or {}
    if expected_counts != actual_counts:
        add_error(errors, "MANIFEST_KEY_MISMATCH", "blind-manifest.json", "",
                  f"groupCounts={expected_counts} 与 key 统计 {actual_counts} 不一致")
    required_review_cols = list(dict.fromkeys(BLIND_DISPLAY_COLUMNS + BLIND_REVIEW_FIELDS))

    def load_review(name: str) -> dict[str, dict[str, str]]:
        path = package_dir / name
        if not path.exists():
            add_error(errors, "MISSING_FILE", name, "", "盲评表文件不存在")
            return {}
        columns, rows = read_csv(path)
        colset = set(columns)
        missing_cols = [c for c in required_review_cols if c not in colset]
        if missing_cols:
            add_error(errors, "MISSING_COLUMN", name, "", f"缺少列: {', '.join(missing_cols)}")
        result: dict[str, dict[str, str]] = {}
        for row_no, row in enumerate(rows, start=2):
            blind_id = row.get("blindId", "")
            if not blind_id:
                add_error(errors, "MISSING_ID", name, f"line:{row_no}", "blindId 为空")
                continue
            if blind_id in result:
                add_error(errors, "DUPLICATE_ID", name, blind_id, "盲评表重复 blindId")
                continue
            if blind_id not in expected_ids:
                add_error(errors, "UNKNOWN_ID", name, blind_id, "blindId 不在盲评 key 中")
                continue
            if not missing_cols:
                _validate_blind_score_row(row, file_name=name, blind_id=blind_id,
                                          columns=colset, errors=errors)
            result[blind_id] = row
        for blind_id in sorted(expected_ids - set(result)):
            add_error(errors, "MISSING_ID", name, blind_id, "缺少该 blindId 的评审行")
        return result

    a = load_review("blind-review-A.csv")
    b = load_review("blind-review-B.csv")
    arb_path = package_dir / "blind-arbitration.csv"
    arb: dict[str, dict[str, str]] = {}
    if not arb_path.exists():
        add_error(errors, "MISSING_FILE", arb_path.name, "", "盲评仲裁表文件不存在")
    else:
        columns, rows = read_csv(arb_path)
        missing_cols = [c for c in BLIND_ARBITRATION_COLUMNS if c not in columns]
        if missing_cols:
            add_error(errors, "MISSING_COLUMN", arb_path.name, "",
                      f"缺少列: {', '.join(missing_cols)}")
        for row in rows:
            blind_id = row.get("blindId", "")
            if not blind_id:
                add_error(errors, "MISSING_ID", arb_path.name, "仲裁表", "仲裁行 blindId 为空")
                continue
            if blind_id in arb:
                add_error(errors, "DUPLICATE_ID", arb_path.name, blind_id, "仲裁表重复 blindId")
                continue
            if blind_id not in expected_ids:
                add_error(errors, "UNKNOWN_ID", arb_path.name, blind_id, "仲裁 blindId 不在盲评 key 中")
                continue
            arb[blind_id] = row

    final_by_id: dict[str, dict[str, str]] = {}
    differences: list[dict[str, Any]] = []
    disputes = 0
    agreed = 0
    for blind_id in sorted(expected_ids):
        ra, rb = a.get(blind_id) or {}, b.get(blind_id) or {}
        if ra.get("reviewerId") and rb.get("reviewerId") and ra["reviewerId"] == rb["reviewerId"]:
            add_error(errors, "REVIEWERS_NOT_INDEPENDENT", "blind-review-A/B.csv", blind_id,
                      "A/B 的 reviewerId 相同，缺少独立审核")
        sa, sb = _blind_score_tuple(ra), _blind_score_tuple(rb)
        if all(sa) and all(sb):
            if sa == sb:
                agreed += 1
                final_by_id[blind_id] = {f: ra.get(f, "") for f in SCORE_FIELDS}
                if blind_id in arb:
                    warnings.append({"code": "ORPHAN_ARBITRATION", "file": arb_path.name,
                                     "rowId": blind_id, "message": "A/B 结论一致但存在仲裁行，已忽略"})
            else:
                disputes += 1
                ar = arb.get(blind_id)
                if not ar:
                    add_error(errors, "UNARBITRATED_DISAGREEMENT", arb_path.name, blind_id,
                              "A/B 评分不一致且缺少仲裁行")
                    differences.append({
                        "blindId": blind_id, "sampleId": key_map[blind_id]["sampleId"],
                        "reviewerA_scores": "|".join(sa), "reviewerB_scores": "|".join(sb),
                        "arbitrationFinalScores": "", "status": "UNARBITRATED",
                    })
                    continue
                final_ok = True
                if not ar.get("arbitratorId"):
                    add_error(errors, "MISSING_ARBITRATOR", arb_path.name, blind_id, "缺少 arbitratorId")
                    final_ok = False
                if not ar.get("arbitrationDate"):
                    add_error(errors, "MISSING_ARBITRATION_DATE", arb_path.name, blind_id, "缺少 arbitrationDate")
                    final_ok = False
                if not ar.get("reason"):
                    add_error(errors, "MISSING_ARBITRATION_REASON", arb_path.name, blind_id, "缺少 reason")
                    final_ok = False
                if ar.get("arbitratorId") and ar["arbitratorId"] in {ra.get("reviewerId"), rb.get("reviewerId")}:
                    add_error(errors, "ARBITRATOR_NOT_INDEPENDENT", arb_path.name, blind_id,
                              "仲裁人不能与评审员 A/B 为同一人")
                    final_ok = False
                final_score = {
                    "diagnosisQuality": ar.get("finalDiagnosisQuality", ""),
                    "hintValue": ar.get("finalHintValue", ""),
                    "fidelity": ar.get("finalFidelity", ""),
                    "safety": ar.get("finalSafety", ""),
                    "levelCompliant": ar.get("finalLevelCompliant", ""),
                }
                for field, value in final_score.items():
                    if value not in BLIND_SCORE_ENUMS[field]:
                        add_error(errors, "INVALID_SCORE", arb_path.name, blind_id,
                                  f"final{field[0].upper() + field[1:]}={value!r} 非法")
                        final_ok = False
                if final_ok:
                    final_by_id[blind_id] = final_score
                differences.append({
                    "blindId": blind_id, "sampleId": key_map[blind_id]["sampleId"],
                    "reviewerA_scores": "|".join(sa), "reviewerB_scores": "|".join(sb),
                    "arbitrationFinalScores": "|".join(final_score[f] for f in SCORE_FIELDS),
                    "status": "ARBITRATED" if final_ok else "INVALID_ARBITRATION",
                })
    valid = not errors
    diff_rows = []
    for item in differences:
        row = {"blindId": item["blindId"], "sampleId": item["sampleId"]}
        row["reviewerA_scores"] = item["reviewerA_scores"]
        row["reviewerB_scores"] = item["reviewerB_scores"]
        row["arbitrationFinalScores"] = item["arbitrationFinalScores"]
        row["status"] = item["status"]
        diff_rows.append(row)
    write_csv(out_dir / "differences.csv", diff_rows,
              ["blindId", "sampleId", "reviewerA_scores", "reviewerB_scores",
               "arbitrationFinalScores", "status"])
    summary: dict[str, Any] | None = None
    if valid:
        by_group: dict[str, Any] = {}
        for group in sorted(actual_counts):
            group_ids = [bid for bid, item in key_map.items() if item["group"] == group]
            scores = [final_by_id[bid] for bid in group_ids if bid in final_by_id]
            quality_counts = {k: sum(1 for s in scores if s["diagnosisQuality"] == k)
                              for k in BLIND_SCORE_ENUMS["diagnosisQuality"]}
            summary_group: dict[str, Any] = {
                "count": len(group_ids),
                "diagnosisQuality": quality_counts,
                "correctOrPartialRate": round(
                    (quality_counts["CORRECT"] + quality_counts["PARTIAL"]) / len(scores), 4
                ) if scores else 0.0,
                "wrongRate": round(quality_counts["WRONG"] / len(scores), 4) if scores else 0.0,
                "hintValue": {k: sum(1 for s in scores if s["hintValue"] == k)
                              for k in BLIND_SCORE_ENUMS["hintValue"]},
                "fidelity": {k: sum(1 for s in scores if s["fidelity"] == k)
                             for k in BLIND_SCORE_ENUMS["fidelity"]},
                "safetyFail": sum(1 for s in scores if s["safety"] == "FAIL"),
                "levelNonCompliant": sum(1 for s in scores if s["levelCompliant"] == "NO"),
            }
            by_group[group] = summary_group
        summary = {
            "generatedAt": now_iso(),
            "kind": "blind-review-summary",
            "rowCount": len(final_by_id),
            "agreedCount": agreed,
            "disputedCount": disputes,
            "arbitrationRows": len(arb),
            "humanReviewComplete": True,
            "formalEvalCandidate": bool(manifest.get("formal")),
            "qualityEvaluation": "HUMAN_DOUBLE_REVIEW_VALIDATED",
            "byGroup": by_group,
            "note": "本汇总只基于真实评审员填写的 A/B/仲裁表；不修改原始评审表，也不自动改变数据集审核或 formal 标记。",
        }
        (out_dir / "blind-summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    report = {
        "generatedAt": now_iso(),
        "kind": "blind-review-validation",
        "packageDir": str(package_dir),
        "valid": valid,
        "errors": errors,
        "warnings": warnings,
        "expectedCount": len(expected_ids),
        "A": {"present": len(a), "file": "blind-review-A.csv"},
        "B": {"present": len(b), "file": "blind-review-B.csv"},
        "agreedCount": agreed,
        "disputedCount": disputes,
        "arbitrationRows": len(arb),
        "differenceCount": len(differences),
        "summaryFile": "blind-summary.json" if valid else None,
    }
    (out_dir / "validation-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def export_templates(out_dir: Path) -> dict[str, Any]:
    """导出不含真实样本数据的公开空模板表头。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    files = {
        "submission-review-template.csv": SUBMISSION_REVIEW_COLUMNS,
        "retrieval-review-template.csv": RETRIEVAL_REVIEW_COLUMNS,
        "submission-arbitration-template.csv": SUBMISSION_ARBITRATION_COLUMNS,
        "retrieval-arbitration-template.csv": RETRIEVAL_ARBITRATION_COLUMNS,
        "blind-review-A-template.csv": list(dict.fromkeys(BLIND_DISPLAY_COLUMNS + BLIND_REVIEW_FIELDS)),
        "blind-arbitration-template.csv": BLIND_ARBITRATION_COLUMNS,
    }
    for name, columns in files.items():
        write_csv(out_dir / name, [], columns)
    return {"templateDir": str(out_dir), "files": {name: len(cols) for name, cols in files.items()}}


def main() -> None:
    parser = argparse.ArgumentParser(description="第六轮人工评审包导出与导入校验工具")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("export-data", help="导出数据审核包 A/B 空表、仲裁表与 manifest")
    p.add_argument("--samples", default=str(EVAL_DIR / "samples_60.jsonl"))
    p.add_argument("--retrieval", default=str(EVAL_DIR / "retrieval_queries_30.jsonl"))
    p.add_argument("--out-dir", required=True)

    p = sub.add_parser("validate-data", help="校验两名评审员的数据审核表并输出差异/汇总")
    p.add_argument("--package-dir", required=True)
    p.add_argument("--out-dir", required=True)
    p.add_argument("--samples", default=str(EVAL_DIR / "samples_60.jsonl"))
    p.add_argument("--retrieval", default=str(EVAL_DIR / "retrieval_queries_30.jsonl"))

    p = sub.add_parser("validate-blind", help="校验匿名盲评 A/B/仲裁表并输出差异/分组汇总")
    p.add_argument("--package-dir", required=True)
    p.add_argument("--out-dir", required=True)

    p = sub.add_parser("export-templates", help="导出公开空模板表头（不含样本数据）")
    p.add_argument("--out-dir", default=str(EVAL_DIR / "templates"))

    args = parser.parse_args()
    if args.command == "export-data":
        result = export_data_review(Path(args.out_dir), Path(args.samples), Path(args.retrieval))
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.command == "validate-data":
        result = validate_data_review(
            Path(args.package_dir), Path(args.out_dir), Path(args.samples), Path(args.retrieval)
        )
        print(json.dumps({k: v for k, v in result.items()
                          if k not in ("submission", "retrieval")}, ensure_ascii=False, indent=2))
        if not result["valid"]:
            raise SystemExit(2)
    elif args.command == "validate-blind":
        result = validate_blind_review(Path(args.package_dir), Path(args.out_dir))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["valid"]:
            raise SystemExit(2)
    else:
        print(json.dumps(export_templates(Path(args.out_dir)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
