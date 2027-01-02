"""人工评审工具自测：只操作临时副本与虚构评分，不修改真实评审表/数据集。

覆盖正常路径（A/B 一致 + 分歧仲裁）、拒绝路径（未仲裁分歧、非法评分、禁止覆盖输入目录），
并把每条 CLI 命令的标准输出与退出码写入私有自测目录，供负责人复核命令可用性。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent
if str(EVAL_DIR) not in sys.path:
    sys.path.insert(0, str(EVAL_DIR))

import review_workflow as rw  # noqa: E402


def run_cli(label: str, args: list[str], log_dir: Path, expect: int) -> dict:
    proc = subprocess.run(
        [sys.executable, *args], capture_output=True, text=True, encoding="utf-8"
    )
    (log_dir / f"{label}.log").write_text(
        f"COMMAND: {sys.executable} {' '.join(args)}\nEXIT: {proc.returncode}\n"
        f"--- STDOUT ---\n{proc.stdout}\n--- STDERR ---\n{proc.stderr}\n",
        encoding="utf-8",
    )
    if proc.returncode != expect:
        raise SystemExit(f"{label}: expected exit {expect}, got {proc.returncode}\n{proc.stderr}")
    return {"label": label, "exit": proc.returncode, "log": str(log_dir / f"{label}.log")}


def fill_data_package(pkg: Path, *, create_dispute: bool) -> None:
    def fill(path: Path, id_field: str, reviewer: str, overrides: dict[str, dict]) -> None:
        cols, rows = rw.read_csv(path)
        for row in rows:
            rid = row[id_field]
            row["reviewDecision"] = overrides.get(rid, {}).get("decision", "VALID")
            row["reviewerId"] = reviewer
            row["reviewDate"] = "2027-01-02"
            if row["reviewDecision"] != "VALID":
                row["notes"] = "selftest：标记需修订"
        rw.write_csv(path, rows, cols)

    sub_overrides = {"WA-01": {"decision": "NEEDS_CHANGE"}} if create_dispute else {}
    fill(pkg / "submission-review-A.csv", "sampleId", "selftest-reviewer-a", {})
    fill(pkg / "submission-review-B.csv", "sampleId", "selftest-reviewer-b", sub_overrides)
    fill(pkg / "retrieval-review-A.csv", "queryId", "selftest-reviewer-a", {})
    fill(pkg / "retrieval-review-B.csv", "queryId", "selftest-reviewer-b", {})
    if create_dispute:
        manifest = json.loads((pkg / "package-manifest.json").read_text(encoding="utf-8"))
        rows = [{
            "sampleId": "WA-01", "recordHash": manifest["submissionHashes"]["WA-01"],
            "reviewerA_decision": "VALID", "reviewerB_decision": "NEEDS_CHANGE",
            "arbitratorId": "selftest-arbitrator-c", "arbitrationDate": "2027-01-02",
            "finalDecision": "VALID", "reason": "selftest 仲裁：对齐标签说明",
            "suggestedDiagnosis": "",
        }]
        rw.write_csv(pkg / "submission-arbitration.csv", rows, rw.SUBMISSION_ARBITRATION_COLUMNS)


def fill_blind_package(pkg: Path, *, illegal: bool = False) -> None:
    for name, reviewer in (("blind-review-A.csv", "selftest-reviewer-a"),
                           ("blind-review-B.csv", "selftest-reviewer-b")):
        cols, rows = rw.read_csv(pkg / name)
        for i, row in enumerate(rows):
            row.update({
                "reviewerId": reviewer, "reviewDate": "2027-01-02",
                "diagnosisQuality": "INVALID_VALUE" if illegal and i == 0 else "CORRECT",
                "hintValue": "HIGH", "fidelity": "SUPPORTED",
                "safety": "PASS", "levelCompliant": "YES", "notes": "selftest 虚构评分",
            })
        rw.write_csv(pkg / name, rows, cols)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-package", required=True)
    parser.add_argument("--blind-package", default="")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--samples", default=str(EVAL_DIR / "samples_60.jsonl"))
    parser.add_argument("--retrieval", default=str(EVAL_DIR / "retrieval_queries_30.jsonl"))
    args = parser.parse_args()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    logs = out_dir / "logs"
    logs.mkdir(exist_ok=True)
    workflow_script = str(EVAL_DIR / "review_workflow.py")
    samples_arg = str(Path(args.samples).resolve())
    retrieval_arg = str(Path(args.retrieval).resolve())
    results: list[dict] = []

    results.append(run_cli(
        "export-templates",
        [workflow_script, "export-templates", "--out-dir", str(out_dir / "templates-export")],
        logs, expect=0,
    ))
    results.append(run_cli(
        "export-data",
        [workflow_script, "export-data", "--samples", samples_arg, "--retrieval", retrieval_arg,
         "--out-dir", str(out_dir / "data-export-copy")],
        logs, expect=0,
    ))
    results.append(run_cli(
        "export-data-reject-overwrite",
        [workflow_script, "export-data", "--samples", samples_arg, "--retrieval", retrieval_arg,
         "--out-dir", str(out_dir / "data-export-copy")],
        logs, expect=1,
    ))

    valid_pkg = out_dir / "data-package-copy-valid"
    if valid_pkg.exists():
        shutil.rmtree(valid_pkg)
    shutil.copytree(Path(args.data_package).resolve(), valid_pkg)
    fill_data_package(valid_pkg, create_dispute=True)
    results.append(run_cli(
        "validate-data-valid",
        [workflow_script, "validate-data", "--package-dir", str(valid_pkg),
         "--out-dir", str(out_dir / "validation-valid"), "--samples", samples_arg,
         "--retrieval", retrieval_arg],
        logs, expect=0,
    ))

    reject_pkg = out_dir / "data-package-copy-reject"
    if reject_pkg.exists():
        shutil.rmtree(reject_pkg)
    shutil.copytree(valid_pkg, reject_pkg)
    cols, _ = rw.read_csv(reject_pkg / "submission-arbitration.csv")
    rw.write_csv(reject_pkg / "submission-arbitration.csv", [], cols)  # 删除仲裁制造未仲裁分歧
    results.append(run_cli(
        "validate-data-reject-unarbitrated",
        [workflow_script, "validate-data", "--package-dir", str(reject_pkg),
         "--out-dir", str(out_dir / "validation-reject"), "--samples", samples_arg,
         "--retrieval", retrieval_arg],
        logs, expect=2,
    ))
    # 禁止覆盖输入目录（校验输出目录必须独立）
    results.append(run_cli(
        "validate-data-reject-overwrite",
        [workflow_script, "validate-data", "--package-dir", str(reject_pkg),
         "--out-dir", str(reject_pkg), "--samples", samples_arg,
         "--retrieval", retrieval_arg],
        logs, expect=1,
    ))

    if args.blind_package:
        blind_valid = out_dir / "blind-package-copy-valid"
        if blind_valid.exists():
            shutil.rmtree(blind_valid)
        shutil.copytree(Path(args.blind_package).resolve(), blind_valid)
        fill_blind_package(blind_valid)
        results.append(run_cli(
            "validate-blind-valid",
            [workflow_script, "validate-blind", "--package-dir", str(blind_valid),
             "--out-dir", str(out_dir / "blind-validation-valid")],
            logs, expect=0,
        ))
        blind_reject = out_dir / "blind-package-copy-reject"
        if blind_reject.exists():
            shutil.rmtree(blind_reject)
        shutil.copytree(Path(args.blind_package).resolve(), blind_reject)
        fill_blind_package(blind_reject, illegal=True)
        results.append(run_cli(
            "validate-blind-reject-illegal-score",
            [workflow_script, "validate-blind", "--package-dir", str(blind_reject),
             "--out-dir", str(out_dir / "blind-validation-reject")],
            logs, expect=2,
        ))

    summary = {
        "generatedAt": rw.now_iso(),
        "note": "所有评分均由 selftest 虚构，仅验证工具命令与校验路径；不是真实人工评审结论。",
        "results": results,
    }
    (out_dir / "selftest-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
