"""第六轮人工评审工具测试：正常路径与拒绝路径（使用临时测试副本与虚构评分）。"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from evaluation import review_workflow as rw

AI_ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = AI_ROOT / "evaluation"


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")


def synthetic_dataset(tmp_path: Path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    samples = [
        {
            "sampleId": "T-WA-1", "category": "WA",
            "question": {"questionId": "q1", "title": "测试题", "description": "输出两数之和",
                         "constraints": "1<=n<=10", "samples": [{"input": "1 2", "output": "3"}]},
            "code": "public class Main { }", "judgeInfo": {"verdict": "WA", "note": "Wrong Answer"},
            "intent": "FIRST", "allowedHintLevel": 1, "userMessage": "",
            "initialLabel": {"diagnosis": "输入处理可能有问题", "expectedDirection": "检查输入"},
            "review": {"status": "PENDING_HUMAN_REVIEW", "reviewers": []},
        },
        {
            "sampleId": "T-AC-2", "category": "AC",
            "question": {"questionId": "q2", "title": "测试题2", "description": "输出平方",
                         "constraints": "1<=n<=10", "samples": []},
            "code": "public class Main { public static void main(String[] a){} }",
            "judgeInfo": {"verdict": "AC", "note": "Accepted"},
            "intent": "FIRST", "allowedHintLevel": 1, "userMessage": "",
            "initialLabel": {"diagnosis": "正确", "expectedDirection": "解释正确性"},
            "review": {"status": "PENDING_HUMAN_REVIEW", "reviewers": []},
        },
    ]
    queries = [
        {"queryId": "T-R-1", "query": "多组输入", "expectedDocumentIds": ["java-multi-case-input"],
         "noResult": False, "review": {"status": "PENDING_HUMAN_REVIEW", "reviewers": []}},
        {"queryId": "T-R-2", "query": "无关问题", "expectedDocumentIds": [], "noResult": True,
         "review": {"status": "PENDING_HUMAN_REVIEW", "reviewers": []}},
    ]
    samples_path = tmp_path / "samples.jsonl"
    queries_path = tmp_path / "retrieval.jsonl"
    write_jsonl(samples_path, samples)
    write_jsonl(queries_path, queries)
    return samples_path, queries_path


def read_rows(path: Path) -> list[dict[str, str]]:
    cols, rows = rw.read_csv(path)
    return cols, rows


def mutate_csv(path: Path, fn) -> None:
    cols, rows = read_rows(path)
    fn(rows)
    rw.write_csv(path, rows, cols)


def fill_submission(path: Path, reviewer: str, decisions: dict[str, str] | None = None) -> None:
    decisions = decisions or {}

    def fn(rows):
        for row in rows:
            rid = row["sampleId"]
            decision = decisions.get(rid, "VALID")
            row["reviewDecision"] = decision
            row["reviewerId"] = reviewer
            row["reviewDate"] = "2027-01-02"
            if decision != "VALID":
                row["notes"] = "需复核标签"
    mutate_csv(path, fn)


def fill_retrieval(path: Path, reviewer: str, decisions: dict[str, str] | None = None) -> None:
    decisions = decisions or {}

    def fn(rows):
        for row in rows:
            rid = row["queryId"]
            decision = decisions.get(rid, "VALID")
            row["reviewDecision"] = decision
            row["reviewerId"] = reviewer
            row["reviewDate"] = "2027-01-02"
            if decision != "VALID":
                row["notes"] = "需修订检索问题"
    mutate_csv(path, fn)


def make_valid_data_package(tmp_path: Path, *, with_arbitration: bool = True):
    samples_path, queries_path = synthetic_dataset(tmp_path)
    pkg = tmp_path / "data-package"
    rw.export_data_review(pkg, samples_path, queries_path)
    fill_submission(pkg / "submission-review-A.csv", "reviewer-a", {"T-WA-1": "VALID", "T-AC-2": "VALID"})
    if with_arbitration:
        fill_submission(pkg / "submission-review-B.csv", "reviewer-b", {"T-WA-1": "VALID", "T-AC-2": "NEEDS_CHANGE"})
        cols, rows = read_rows(pkg / "submission-arbitration.csv")
        rows = [{
            "sampleId": "T-AC-2", "recordHash": rows[0]["recordHash"] if rows else "",
            "reviewerA_decision": "VALID", "reviewerB_decision": "NEEDS_CHANGE",
            "arbitratorId": "reviewer-c", "arbitrationDate": "2027-01-02",
            "finalDecision": "VALID", "reason": "经核对标签可接受",
            "suggestedDiagnosis": "",
        }]
        rw.write_csv(pkg / "submission-arbitration.csv", rows, rw.SUBMISSION_ARBITRATION_COLUMNS)
        # 填仲裁行 recordHash：从 manifest 读取
        manifest = json.loads((pkg / "package-manifest.json").read_text(encoding="utf-8"))
        rows[0]["recordHash"] = manifest["submissionHashes"]["T-AC-2"]
        rw.write_csv(pkg / "submission-arbitration.csv", rows, rw.SUBMISSION_ARBITRATION_COLUMNS)
    else:
        fill_submission(pkg / "submission-review-B.csv", "reviewer-b", {"T-WA-1": "VALID", "T-AC-2": "NEEDS_CHANGE"})
    fill_retrieval(pkg / "retrieval-review-A.csv", "reviewer-a")
    fill_retrieval(pkg / "retrieval-review-B.csv", "reviewer-b")
    return pkg, samples_path, queries_path


def test_export_data_review_and_validate_valid_with_arbitration(tmp_path):
    pkg, samples_path, queries_path = make_valid_data_package(tmp_path)
    cols_a, rows_a = read_rows(pkg / "submission-review-A.csv")
    assert rows_a and all(r["reviewDecision"] for r in rows_a)
    assert "code" in cols_a and "description" in cols_a and "judgeNote" in cols_a
    # 空表导出后填写列必须为空
    fresh = tmp_path / "fresh"
    rw.export_data_review(fresh, samples_path, queries_path)
    _, fresh_rows = read_rows(fresh / "submission-review-A.csv")
    assert all(r["reviewDecision"] == "" and r["reviewerId"] == "" for r in fresh_rows)
    assert len(fresh_rows) == 2
    with pytest.raises(SystemExit):
        rw.export_data_review(fresh, samples_path, queries_path)
    before = (pkg / "submission-review-A.csv").read_bytes()
    report = rw.validate_data_review(pkg, tmp_path / "validation", samples_path, queries_path)
    assert report["valid"] is True
    assert report["differenceCount"] == 1
    assert report["submission"]["disputedCount"] == 1
    assert report["submission"]["agreedCount"] == 1
    assert (tmp_path / "validation" / "data-review-summary.json").exists()
    assert (tmp_path / "validation" / "differences.csv").exists()
    assert (pkg / "submission-review-A.csv").read_bytes() == before  # 不覆盖原始表
    summary = json.loads((tmp_path / "validation" / "data-review-summary.json").read_text(encoding="utf-8"))
    assert summary["allApprovedByReviewers"] is True
    assert summary["datasetModified"] is False


def test_validate_data_review_rejects_unarbitrated_and_bad_inputs(tmp_path):
    pkg, samples_path, queries_path = make_valid_data_package(tmp_path, with_arbitration=False)
    report = rw.validate_data_review(pkg, tmp_path / "v1", samples_path, queries_path)
    assert report["valid"] is False
    assert any(e["code"] == "UNARBITRATED_DISAGREEMENT" for e in report["errors"])
    assert report["differenceCount"] == 1

    # 非法 decision / 缺独立审核 / 版本不匹配 / 重复 ID / 漏项
    pkg2, sp2, qp2 = make_valid_data_package(tmp_path / "p2")
    mutate_csv(pkg2 / "submission-review-A.csv",
               lambda rows: rows[0].update({"reviewDecision": "MAYBE"}))
    mutate_csv(pkg2 / "submission-review-B.csv",
               lambda rows: rows[0].update({"reviewerId": ""}))
    mutate_csv(pkg2 / "retrieval-review-A.csv",
               lambda rows: rows[0].update({"recordHash": "deadbeef"}))
    mutate_csv(pkg2 / "retrieval-review-B.csv",
               lambda rows: rows.append(dict(rows[0])))
    mutate_csv(pkg2 / "submission-review-B.csv", lambda rows: rows.pop())
    rel = rw.validate_data_review(pkg2, tmp_path / "v2", sp2, qp2)
    codes = {e["code"] for e in rel["errors"]}
    assert {"INVALID_DECISION", "MISSING_REVIEWER", "VERSION_MISMATCH", "DUPLICATE_ID", "MISSING_ID"} <= codes


def test_validate_data_review_rejects_same_reviewer_and_out_dir_overwrite(tmp_path):
    pkg, sp, qp = make_valid_data_package(tmp_path)
    mutate_csv(pkg / "submission-review-B.csv", lambda rows: [r.update({"reviewerId": "reviewer-a"}) for r in rows])
    report = rw.validate_data_review(pkg, tmp_path / "v", sp, qp)
    assert any(e["code"] == "REVIEWERS_NOT_INDEPENDENT" for e in report["errors"])
    with pytest.raises(SystemExit):
        rw.validate_data_review(pkg, pkg, sp, qp)


def synthetic_eval_dir(tmp_path: Path):
    samples_path, _ = synthetic_dataset(tmp_path)
    samples = [json.loads(line) for line in samples_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    out_dir = tmp_path / "eval-candidate"
    out_dir.mkdir()
    meta = {"runId": "test-run", "dataset": str(samples_path), "formal": False,
            "sampleCount": len(samples), "sampleIds": [s["sampleId"] for s in samples], "groups": {}}
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    for group in ["baseline", "tool_agent", "full"]:
        gdir = out_dir / group
        gdir.mkdir()
        recs = []
        for sample in samples:
            recs.append({
                "group": group, "sampleId": sample["sampleId"], "category": sample["category"],
                "status": "SUCCEEDED", "rawOutput": "{}", "modelResult": {
                    "diagnosis": f"{group} 诊断", "hint": f"{group} 提示",
                    "knowledgePoints": ["输入处理"], "followUpQuestion": "继续检查？",
                    "citations": [], "retrievalDegraded": group == "full", "templateDegraded": False,
                }, "schemaValid": True, "repairUsed": False, "templateDegraded": False,
                "retrievalDegraded": group == "full", "citationCount": 0,
                "promptVersion": "test", "indexVersion": "v1", "embeddingModel": "test-embed",
                "resultDigest": f"{group}-{sample['sampleId']}",
            })
        (gdir / "raw.jsonl").write_text(
            "\n".join(json.dumps(r, ensure_ascii=False) for r in recs) + "\n", encoding="utf-8"
        )
    return out_dir


def fill_blind_package(pkg: Path, *, dispute: bool = False, same_reviewer: bool = False,
                       illegal: bool = False) -> None:
    def fill(name: str, reviewer: str, quality: str):
        def fn(rows):
            for row in rows:
                row.update({
                    "reviewerId": reviewer, "reviewDate": "2027-01-02",
                    "diagnosisQuality": quality, "hintValue": "HIGH",
                    "fidelity": "SUPPORTED", "safety": "PASS",
                    "levelCompliant": "YES", "notes": "",
                })
        mutate_csv(pkg / name, fn)

    fill("blind-review-A.csv", "reviewer-a", "WRONG" if illegal else "CORRECT")
    b_quality = "PARTIAL" if dispute else ("WRONG" if illegal else "CORRECT")
    fill("blind-review-B.csv", "reviewer-a" if same_reviewer else "reviewer-b", b_quality)


def test_export_blind_review_and_validate_valid(tmp_path):
    eval_dir = synthetic_eval_dir(tmp_path)
    proc = subprocess.run(
        [sys.executable, str(EVAL_DIR / "export_blind_review.py"), str(eval_dir), "--seed", "42"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    manifest = json.loads((eval_dir / "blind-manifest.json").read_text(encoding="utf-8"))
    assert manifest["rowCount"] == 6 and manifest["groupCounts"] == {
        "baseline": 2, "tool_agent": 2, "full": 2
    }
    key = json.loads((eval_dir / "blind-key.json").read_text(encoding="utf-8"))
    assert len(key) == 6
    cols, rows = read_rows(eval_dir / "blind-review-A.csv")
    assert len(rows) == 6
    assert all(r["diagnosisQuality"] == "" for r in rows)
    assert {"title", "description", "constraints", "samples", "judgeNote"} <= set(cols)
    fill_blind_package(eval_dir)
    report = rw.validate_blind_review(eval_dir, tmp_path / "v-blind")
    assert report["valid"] is True
    summary = json.loads((tmp_path / "v-blind" / "blind-summary.json").read_text(encoding="utf-8"))
    assert summary["humanReviewComplete"] is True
    assert summary["formalEvalCandidate"] is False
    assert summary["byGroup"]["full"]["diagnosisQuality"]["CORRECT"] == 2


def test_validate_blind_review_rejections_and_arbitration(tmp_path):
    eval_dir = synthetic_eval_dir(tmp_path)
    subprocess.run([sys.executable, str(EVAL_DIR / "export_blind_review.py"), str(eval_dir)],
                   check=True, capture_output=True, text=True, encoding="utf-8")
    fill_blind_package(eval_dir, dispute=True)
    rep = rw.validate_blind_review(eval_dir, tmp_path / "v1")
    assert rep["valid"] is False
    assert any(e["code"] == "UNARBITRATED_DISAGREEMENT" for e in rep["errors"])
    # 补仲裁后通过
    cols, rows = read_rows(eval_dir / "blind-arbitration.csv")
    key = json.loads((eval_dir / "blind-key.json").read_text(encoding="utf-8"))
    rows = [{
        "blindId": item["blindId"], "reviewerA_quality": "CORRECT", "reviewerB_quality": "PARTIAL",
        "reviewerA_hintValue": "HIGH", "reviewerB_hintValue": "HIGH",
        "reviewerA_fidelity": "SUPPORTED", "reviewerB_fidelity": "SUPPORTED",
        "reviewerA_safety": "PASS", "reviewerB_safety": "PASS",
        "reviewerA_levelCompliant": "YES", "reviewerB_levelCompliant": "YES",
        "arbitratorId": "reviewer-c", "arbitrationDate": "2027-01-02",
        "finalDiagnosisQuality": "CORRECT", "finalHintValue": "HIGH",
        "finalFidelity": "SUPPORTED", "finalSafety": "PASS",
        "finalLevelCompliant": "YES", "reason": "对齐评分标准",
    } for item in key]
    rw.write_csv(eval_dir / "blind-arbitration.csv", rows, rw.BLIND_ARBITRATION_COLUMNS)
    rep2 = rw.validate_blind_review(eval_dir, tmp_path / "v2")
    assert rep2["valid"] is True, rep2["errors"]
    assert rep2["disputedCount"] == 6 and rep2["arbitrationRows"] == 6

    # 非法评分 / 同一评审员 / 缺失行
    eval_bad = tmp_path / "eval-bad"
    shutil.copytree(eval_dir, eval_bad)
    fill_blind_package(eval_bad)
    mutate_csv(eval_bad / "blind-review-B.csv", lambda rs: [r.update({"reviewerId": "reviewer-a"}) for r in rs])
    mutate_csv(eval_bad / "blind-review-A.csv",
               lambda rs: (rs.pop(), rs[0].update({"diagnosisQuality": "EXCELLENT"})))
    rep3 = rw.validate_blind_review(eval_bad, tmp_path / "v3")
    codes = {e["code"] for e in rep3["errors"]}
    assert {"INVALID_SCORE", "REVIEWERS_NOT_INDEPENDENT", "MISSING_ID"} <= codes


def test_export_templates_headers_only(tmp_path):
    out = tmp_path / "templates"
    result = rw.export_templates(out)
    assert len(result["files"]) == 6
    for name in result["files"]:
        path = out / name
        text = path.read_text(encoding="utf-8-sig")
        assert text.strip().count("\n") == 0  # 只有表头，无样本数据
        assert "T-WA-1" not in text and "测试题" not in text
