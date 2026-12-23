"""监控指标、数据保留清理与模型客户端重试边界。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core.errors import ModelError
from app.core.model_client import ModelResponse, OpenAIChatClient
from app.core.timeutil import utcnow
from app.models.db import AgentContextSnapshot, AgentModelCall, AgentRun, AgentToolCall
from app.observability.cleanup import cleanup_expired, purge_task
from app.observability.logging import metrics
from app.repositories.db import session_scope


def test_mq_dlq_routing_key_matches_java_contract(settings):
    # Java AiTaskMessagingConfiguration.DLQ_ROUTING_KEY 同为 ai.task.quarantine
    assert settings.mq_dlq_routing_key == "ai.task.quarantine"


def test_metrics_records_counters_and_timings():
    metrics.reset()
    metrics.inc("ai_test_total", 2)
    metrics.observe("ai_test_latency_ms", 12.5)
    snap = metrics.snapshot()
    assert snap["ai_test_total"] == 2
    assert snap["ai_test_latency_ms_count"] == 1
    assert snap["ai_test_latency_ms_avg_ms"] == 12.5
    assert snap["ai_test_latency_ms_max_ms"] == 12.5


def test_cleanup_deletes_expired_snapshots_and_old_runs(settings, engine):
    now = utcnow()
    with session_scope() as session:
        session.add(AgentContextSnapshot(
            id="expired-snap", runId="run-old", kind="FINAL_PROMPT", payload="{}",
            createdAt=now - timedelta(days=8), expiresAt=now - timedelta(days=1),
        ))
        session.add(AgentContextSnapshot(
            id="fresh-snap", runId="run-new", kind="FINAL_PROMPT", payload="{}",
            createdAt=now, expiresAt=now + timedelta(days=7),
        ))
        for run_id, started in (("run-old", now - timedelta(days=31)), ("run-new", now - timedelta(days=1))):
            session.add(AgentRun(
                runId=run_id, taskId="task-1", runGeneration=1 if run_id == "run-old" else 2,
                sessionId="s1", graphNode="persist_and_complete", status="SUCCEEDED",
                promptVersion="tutoring-v1", model="m", indexVersion="v1", embeddingModel="e",
                allowedHintLevel=1, sessionVersion=1, traceId="t1",
                startedAt=started, deadlineAt=started + timedelta(seconds=60), finishedAt=started,
            ))
        session.add(AgentToolCall(
            id="old-tool", runId="run-old", callNo=1, toolName="get_tutoring_context",
            argsDigest="a" * 64, status="SUCCEEDED", latencyMs=5, createdAt=now - timedelta(days=31),
        ))
        session.add(AgentModelCall(
            id="old-model", runId="run-old", taskId="task-1", callNo=1, purpose="PLAN",
            model="m", ledgerState="SETTLED", estimationMode="TOKENIZER",
            reservedInputTokens=10, reservedOutputTokens=10, settledTokens=20,
            startedAt=now - timedelta(days=31), settledAt=now - timedelta(days=31),
        ))

    first = cleanup_expired(engine, settings, now=now)
    assert first.snapshots == 1 and first.runs == 1 and first.tool_calls == 1 and first.model_calls == 1
    second = cleanup_expired(engine, settings, now=now)
    assert second.snapshots == 0 and second.runs == 0 and second.tool_calls == 0 and second.model_calls == 0

    with session_scope() as session:
        snaps = list(session.execute(select(AgentContextSnapshot)).scalars())
        assert [s.id for s in snaps] == ["fresh-snap"]
        runs = list(session.execute(select(AgentRun)).scalars())
        assert [r.runId for r in runs] == ["run-new"]


def test_purge_task_deletes_runs_ledger_tools_and_snapshots_only_for_target(engine):
    now = utcnow()
    with session_scope() as session:
        for task_id, run_id in (("task-purge", "run-purge"), ("task-keep", "run-keep")):
            session.add(AgentRun(
                runId=run_id, taskId=task_id, runGeneration=1, sessionId="s1",
                graphNode="persist_and_complete", status="SUCCEEDED",
                promptVersion="tutoring-v1", model="m", indexVersion="v1", embeddingModel="e",
                allowedHintLevel=1, sessionVersion=1, traceId="t1",
                startedAt=now, deadlineAt=now + timedelta(seconds=60), finishedAt=now,
            ))
            session.add(AgentToolCall(
                id=f"tool-{run_id}", runId=run_id, callNo=1, toolName="get_tutoring_context",
                argsDigest="a" * 64, status="SUCCEEDED", latencyMs=5, createdAt=now,
            ))
            session.add(AgentModelCall(
                id=f"model-{run_id}", runId=run_id, taskId=task_id, callNo=1, purpose="PLAN",
                model="m", ledgerState="SETTLED", estimationMode="TOKENIZER",
                reservedInputTokens=10, reservedOutputTokens=10, settledTokens=20,
                startedAt=now, settledAt=now,
            ))
            session.add(AgentContextSnapshot(
                id=f"snap-{run_id}", runId=run_id, kind="FINAL_PROMPT", payload="{}",
                createdAt=now, expiresAt=now + timedelta(days=7),
            ))

    result = purge_task(engine, "task-purge")
    assert result.runs == 1 and result.tool_calls == 1 and result.model_calls == 1 and result.snapshots == 1
    with session_scope() as session:
        assert [r.runId for r in session.execute(select(AgentRun)).scalars()] == ["run-keep"]
        assert [t.id for t in session.execute(select(AgentToolCall)).scalars()] == ["tool-run-keep"]
        assert [m.id for m in session.execute(select(AgentModelCall)).scalars()] == ["model-run-keep"]
        assert [s.id for s in session.execute(select(AgentContextSnapshot)).scalars()] == ["snap-run-keep"]
    # 幂等
    again = purge_task(engine, "task-purge")
    assert again.runs == 0 and again.model_calls == 0 and again.tool_calls == 0 and again.snapshots == 0


@pytest.mark.asyncio
async def test_openai_chat_client_does_not_retry_internally(monkeypatch):
    client = OpenAIChatClient(
        base_url="http://model.invalid/v1", api_key="k", model_name="m",
        max_retries=1, backoff_seconds=0,
    )
    attempts = 0

    async def fake_post(payload, timeout):
        nonlocal attempts
        attempts += 1
        raise ModelError("AI_MODEL_TIMEOUT", "read timeout", retryable=True, sent=True)

    monkeypatch.setattr(client, "_post", fake_post)
    with pytest.raises(ModelError) as exc_info:
        await client.complete([{"role": "user", "content": "hi"}], max_tokens=16, timeout=1, purpose="PLAN")
    assert exc_info.value.code == "AI_MODEL_TIMEOUT"
    assert attempts == 1  # 每次 HTTP 尝试由 Agent 图单独预留，客户端不得暗中重试

    async def ok_post(payload, timeout):
        class Resp:
            status_code = 200
            def json(self):
                return {"choices": [{"message": {"content": "{}"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 2}}

        return Resp()

    monkeypatch.setattr(client, "_post", ok_post)
    response = await client.complete([{"role": "user", "content": "hi"}], max_tokens=16, timeout=1, purpose="PLAN")
    assert isinstance(response, ModelResponse) and response.usage_present is True
