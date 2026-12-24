"""评测候选集完整性检查：数量、类别覆盖、待人工审核状态。"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2] / "evaluation"


def _load(name: str) -> list[dict]:
    return [json.loads(line) for line in (ROOT / name).read_text(encoding="utf-8").splitlines() if line.strip()]


def test_samples_dataset_has_60_cases_and_required_categories():
    samples = _load("samples_60.jsonl")
    assert len(samples) == 60
    categories = {s["category"] for s in samples}
    assert {"CE", "WA", "TLE", "RE", "MLE", "OUTPUT_LIMIT", "AC", "SECURITY"} <= categories
    counts = {c: sum(1 for s in samples if s["category"] == c) for c in categories}
    for required in ("CE", "WA", "TLE", "RE"):
        assert counts[required] >= 10
    assert any(s.get("multiTurn") for s in samples)
    assert any(s["category"] == "AC" for s in samples)
    # 候选样本尚未人工审核，不能伪装为已审核数据
    assert all(s["review"]["status"] == "PENDING_HUMAN_REVIEW" for s in samples)


def test_retrieval_queries_have_at_least_30_cases_and_review_state():
    queries = _load("retrieval_queries_30.jsonl")
    assert len(queries) >= 30
    assert any(q["noResult"] for q in queries)
    assert any(not q["noResult"] for q in queries)
    assert all(q["review"]["status"] == "PENDING_HUMAN_REVIEW" for q in queries)


def _load_eval_module():
    path = ROOT / "eval_retrieval.py"
    spec = importlib.util.spec_from_file_location("eval_retrieval", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


@pytest.mark.asyncio
async def test_offline_retrieval_eval_builds_verified_index_and_uses_top5_scope():
    report = await _load_eval_module().run(offline=True)
    assert report["mode"] == "offline-smoke"
    assert report["indexVersion"] == "eval-offline"
    assert report["queryCount"] == 32
    assert report["positiveQueryCount"] == 28
    assert report["negativeQueryCount"] == 4
    assert report["degradedQueryCount"] == 0
    assert report["metricScope"].startswith("top5-chunks")
    assert len(report["rows"]) == 32
    assert all("top5Chunks" in row and row["degraded"] is False for row in report["rows"])
    # 离线冒烟不得输出发布门禁结论
    assert report["gate"]["recallAt5Passed"] is None
    assert report["gate"]["noResultFalseCitationPassed"] is None
