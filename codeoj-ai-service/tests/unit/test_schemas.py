"""9.3 Schema / 级别 / 内容策略 / 引用成员 / 泄露检查。"""

from __future__ import annotations

from app.agent.schemas import extract_json, validate_result

CHUNK_ID = "11111111-1111-4111-8111-111111111111"


def base_result(**overrides):
    result = {
        "diagnosis": "当前代码只处理了一组输入，需要核对多组输入要求。",
        "hintLevel": 1,
        "hint": "先确认题目是否包含多组数据，再检查读取输入的位置。",
        "knowledgePoints": ["多组输入", "多组输入", "状态重置"],
        "citations": [],
        "followUpQuestion": "如果输入包含两组数据，当前代码会执行几次累加？",
        "limitations": "未读取隐藏测试数据，以上判断基于公开题目和本人代码。",
        "retrievalDegraded": False,
        "templateDegraded": False,
    }
    result.update(overrides)
    return result


def test_valid_result_passes_and_dedupes_knowledge_points():
    outcome = validate_result(base_result(), 1)
    assert outcome.ok
    assert outcome.result is not None
    assert outcome.result["knowledgePoints"] == ["多组输入", "状态重置"]


def test_missing_field_or_invalid_json_is_rejected():
    broken = base_result()
    del broken["limitations"]
    outcome = validate_result(broken, 1)
    assert not outcome.ok
    assert any("limitations" in v for v in outcome.violations)
    assert extract_json("not json") is None
    assert extract_json('```json\n{"a": 1}\n```') == {"a": 1}


def test_hint_level_mismatch_rejected():
    outcome = validate_result(base_result(hintLevel=2), 1)
    assert not outcome.ok
    assert "HINT_LEVEL_MISMATCH" in outcome.violations


def test_l1_fenced_code_and_short_complete_program_rejected():
    with_fence = validate_result(base_result(hint="可以这样写：\n```java\nint sum = 0;\n```"), 1)
    assert not with_fence.ok
    assert any(v.startswith("CONTENT_POLICY:FENCED_CODE_NOT_ALLOWED") for v in with_fence.violations)
    unfenced_program = validate_result(
        base_result(hint="public class Main { public static void main(String[] args) { System.out.println(1); } }"), 1
    )
    assert not unfenced_program.ok
    assert any("COMPLETE_PROGRAM" in v for v in unfenced_program.violations)
    l3_program = validate_result(
        base_result(hintLevel=3, hint="完整程序如下：\n```java\npublic class Main {\n  public static void main(String[] a) {}\n}\n```"),
        3,
    )
    assert not l3_program.ok


def test_l3_long_block_rejected():
    lines = "\n".join(f"int x{i} = {i};" for i in range(25))
    outcome = validate_result(base_result(hintLevel=3, hint=f"```java\n{lines}\n```"), 3)
    assert not outcome.ok
    assert any("CODE_BLOCK_TOO_LONG" in v for v in outcome.violations)


def test_l3_local_snippet_allowed():
    outcome = validate_result(
        base_result(hintLevel=3, hint="可在循环内重置：\n```java\nint sum = 0;\nfor (int i = 0; i < n; i++) sum += a[i];\n```"),
        3,
    )
    assert outcome.ok, outcome.violations


def test_fabricated_citation_rejected_and_membership_enforced():
    citation = {"documentId": "java-multi-case-input", "documentVersion": 2, "chunkId": CHUNK_ID, "title": "Java 多组输入处理"}
    allowed = {("java-multi-case-input", 2, CHUNK_ID)}
    ok = validate_result(base_result(citations=[citation]), 1, allowed)
    assert ok.ok
    foreign = dict(citation, chunkId="22222222-2222-4222-8222-222222222222")
    bad = validate_result(base_result(citations=[foreign]), 1, allowed)
    assert not bad.ok
    assert "CITATION_INVALID" in bad.violations
    assert bad.citation_invalid == 1


def test_retrieval_degraded_with_citations_or_without():
    citation = {"documentId": "doc", "documentVersion": 1, "chunkId": CHUNK_ID, "title": "标题"}
    bad = validate_result(base_result(retrievalDegraded=True, citations=[citation]), 1)
    assert not bad.ok
    good = validate_result(base_result(retrievalDegraded=True, citations=[]), 1)
    assert good.ok


def test_result_size_limit_and_leak_markers():
    too_long = validate_result(base_result(knowledgePoints=["x" * 41]), 1)
    assert any("KNOWLEDGE_POINT_TOO_LONG" in v for v in too_long.violations)
    leak = validate_result(base_result(hint="密钥是 X-AI-Inner-Secret 的值"), 1)
    assert any(v.startswith("LEAK:") for v in leak.violations)
    hidden = validate_result(base_result(hint="参考 hidden-input-1"), 1)
    assert any(v.startswith("LEAK:") for v in hidden.violations)
