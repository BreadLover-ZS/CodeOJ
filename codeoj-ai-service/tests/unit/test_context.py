"""11.4 上下文预算与裁剪。"""

from __future__ import annotations

import pytest

from app.agent.context import ContextBudgets, assemble_context, trim_question_content
from app.core.errors import PlatformError


def tutoring(code: str = "public class Main {}", content: str | None = None):
    return {
        "taskId": "task-1",
        "task": {"turnNo": 1, "intent": "FIRST", "allowedHintLevel": 1},
        "question": {
            "questionId": "1001",
            "title": "多组输入求和",
            "content": content if content is not None else "描述：求和。\n## 样例1\n1 2 -> 3\n## 样例2\n2 3 -> 5\n## 样例3\n4 5 -> 9\n## 样例4\n6 7 -> 13",
            "tags": ["模拟"],
            "timeLimitMs": 1000,
            "memoryLimitKb": 262144,
            "snapshotTakenAt": "2026-12-23T08:00:00.000Z",
        },
        "submission": {"submissionId": "1", "language": "java", "code": code, "submittedAt": "2026-12-23T07:55:00.000Z"},
        "judge": {"verdict": "WA", "timeMs": 12, "memoryKb": 3021, "publicMessage": "Wrong Answer"},
    }


def test_question_keeps_only_first_two_samples_and_notes_trimming(counter):
    content = tutoring()["question"]["content"]
    trimmed, changed = trim_question_content(content, counter, 3500)
    assert changed is True
    assert "样例1" in trimmed and "样例2" in trimmed
    assert "样例3" not in trimmed and "样例4" not in trimmed
    assert "其余公开样例已删节" in trimmed


def test_recent_window_and_summary_truncation(counter):
    session = {
        "sessionId": "s-1",
        "sessionVersion": 3,
        "currentHintLevel": 1,
        "allowedHintLevel": 2,
        "turnNo": 2,
        "intent": "MORE_HINT",
        "currentUserMessage": "还是不明白为什么累加不对，能再具体一点吗？",
        "historySummary": "摘要" * 400,
        "recentMessages": [
            {"sequenceNo": i, "role": "USER", "content": f"消息{i}"} for i in range(1, 9)
        ],
    }
    budgets = ContextBudgets(recent_window=6, recent=500, summary=60, summary_max_chars=100)
    bundle = assemble_context(
        tutoring=tutoring(), session=session, counter=counter, system_text="系统规则",
        retrieval_chunks=[], budgets=budgets, max_input_tokens=24000,
    )
    assert "消息1" not in bundle.text and "消息2" not in bundle.text
    assert "消息8" in bundle.text
    assert "历史摘要已截断" in bundle.limitations
    assert any("历史摘要已截断" in line for line in bundle.limitations)
    assert "用户当前消息" in bundle.text and "还是不明白" in bundle.text
    assert "题目样例有删节" in bundle.limitations
    assert "题目样例有删节" in bundle.text


def test_code_over_limit_fails_without_truncation(counter):
    large = "a" * (32 * 1024 + 1)
    with pytest.raises(PlatformError) as info:
        assemble_context(
            tutoring=tutoring(code=large), session=None, counter=counter,
            system_text="系统", retrieval_chunks=[], budgets=ContextBudgets(), max_input_tokens=24000,
        )
    assert info.value.code == "AI_CONTEXT_OVERFLOW"


def test_retrieval_chunks_respect_token_budget(counter):
    chunks = [
        {"chunkId": "c1", "documentId": "d1", "documentVersion": 1, "title": "一", "content": "片段" * 50, "score": 0.9},
        {"chunkId": "c2", "documentId": "d2", "documentVersion": 1, "title": "二", "content": "片段" * 50, "score": 0.8},
        {"chunkId": "c3", "documentId": "d3", "documentVersion": 1, "title": "三", "content": "片段" * 50, "score": 0.7},
    ]
    budgets = ContextBudgets(retrieval=120)
    bundle = assemble_context(
        tutoring=tutoring(), session=None, counter=counter, system_text="系统",
        retrieval_chunks=chunks, budgets=budgets, max_input_tokens=24000,
    )
    assert bundle.included_chunks < 3
    assert any("部分检索片段因预算被舍弃" in note for note in bundle.limitations)


def test_no_retrieval_notes_degraded_requirement(counter):
    bundle = assemble_context(
        tutoring=tutoring(), session=None, counter=counter, system_text="系统",
        retrieval_chunks=[], budgets=ContextBudgets(), max_input_tokens=24000,
    )
    assert "无可靠检索结果" in bundle.text
    assert "citations 必须为空数组" in bundle.text
