"""共享契约向量（Java/Python 一致）：9.5 摘要规范化 + 2.3.1 内容策略。"""

from __future__ import annotations

import json
from pathlib import Path

from app.agent.canonical import canonical_combined_json, canonical_digest, canonical_result_json
from app.agent.content_policy import violations

VECTORS = Path(__file__).parent


def _load(name: str):
    return json.loads((VECTORS / name).read_text(encoding="utf-8"))


def test_canonical_vectors_match_java_contract():
    vectors = _load("canonical_vectors.json")["vectors"]
    assert len(vectors) == 4
    for vector in vectors:
        result = vector["result"]
        history = vector["sessionUpdate"]["historySummary"]
        assert canonical_result_json(result) == vector["expectedResultJson"], vector["name"]
        assert canonical_combined_json(result, history) == vector["expectedCombinedJson"], vector["name"]
        assert canonical_digest(result, history) == vector["expectedDigest"], vector["name"]


def test_content_policy_vectors_match_java_contract():
    vectors = _load("content_policy_vectors.json")["vectors"]
    assert len(vectors) == 14
    for vector in vectors:
        texts = vector["texts"]
        actual = violations(vector["hintLevel"], texts)
        assert sorted(actual) == sorted(vector["expectedViolations"]), vector["name"]
        assert (not actual) == vector["expectedAllowed"], vector["name"]
