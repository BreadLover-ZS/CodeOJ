"""11.2 Agent 图路径：Fake Model / Fake Java / Fake Retriever + 真实 SQLite 账本与运行记录。"""

from __future__ import annotations

import json
import time
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.agent.canonical import canonical_digest
from app.agent.graph import build_template_result
from app.agent.runner import DispatchMessage, TutoringRunner, decode_dispatch_message
from app.agent.schemas import validate_result
from app.core.errors import ModelError, StaleRunError, ToolError
from app.core.timeutil import iso_z, utcnow
from app.models.db import AgentContextSnapshot, AgentModelCall, AgentRun, AgentToolCall
from app.rag.retriever import RetrievedChunk, SearchResult
from app.repositories.db import session_scope

CHUNK_ID = "11111111-1111-4111-8111-111111111111"
SECOND_CHUNK_ID = "22222222-2222-4222-8222-222222222222"


def default_tutoring():
    return {
        "taskId": "task-1",
        "task": {"turnNo": 1, "intent": "FIRST", "allowedHintLevel": 1},
        "question": {
            "questionId": "1001",
            "title": "多组输入求和",
            "content": "描述：多组输入求和。\n## 样例1\n1 2 -> 3\n## 样例2\n2 3 -> 5\n## 样例3\n9 9 -> 18",
            "tags": ["模拟", "输入处理"],
            "timeLimitMs": 1000,
            "memoryLimitKb": 262144,
            "snapshotTakenAt": "2026-12-23T08:00:00.000Z",
        },
        "submission": {
            "submissionId": "5001",
            "language": "java",
            "code": "import java.util.Scanner;\npublic class Main { public static void main(String[] args) { Scanner in = new Scanner(System.in); int a = in.nextInt(); int b = in.nextInt(); System.out.println(a + b); } }",
            "submittedAt": "2026-12-23T07:55:00.000Z",
        },
        "judge": {"verdict": "WA", "timeMs": 12, "memoryKb": 3021, "publicMessage": "Wrong Answer"},
    }


def default_session():
    return {
        "sessionId": "session-1",
        "sessionVersion": 4,
        "currentHintLevel": 1,
        "allowedHintLevel": 2,
        "turnNo": 2,
        "intent": "MORE_HINT",
        "currentUserMessage": "还是不明白为什么累加结果不对，能再具体一点吗？",
        "historySummary": "已提示检查多组输入；用户仍未定位累加错误。",
        "recentMessages": [
            {"sequenceNo": 1, "role": "USER", "content": "为什么只通过了一个样例？"},
            {"sequenceNo": 2, "role": "ASSISTANT", "result": {
                "diagnosis": "只读取了一组数据。", "hintLevel": 1, "hint": "先确认是否有多组输入。",
                "knowledgePoints": ["多组输入"], "citations": [], "followUpQuestion": "",
                "limitations": "未读取隐藏测试数据。", "retrievalDegraded": False, "templateDegraded": False,
            }},
        ],
    }


def result_payload(hint_level: int = 1, hint: str = "先确认题目是否包含多组数据，再检查读取输入的位置，并核对每组输出。",
                   citations: list[dict] | None = None, retrieval_degraded: bool = False,
                   template_degraded: bool = False):
    return {
        "diagnosis": "当前代码只读取了一组输入，与题目的多组数据要求不一致。",
        "hintLevel": hint_level,
        "hint": hint,
        "knowledgePoints": ["多组输入", "循环内状态初始化"],
        "citations": citations or [],
        "followUpQuestion": "如果输入包含两组数据，当前代码会执行几次累加？",
        "limitations": "未读取隐藏测试数据，以上判断基于公开题目和本人代码。",
        "retrievalDegraded": retrieval_degraded,
        "templateDegraded": template_degraded,
    }


def compose_envelope(result=None, summary: str | None = "已针对多组输入给出第一轮提示，等待用户尝试。"):
    return json.dumps({"result": result or result_payload(), "sessionUpdate": {"historySummary": summary}}, ensure_ascii=False)


class FakeJava:
    def __init__(self, settings):
        self.settings = settings
        self.claim_response = {
            "claimed": True,
            "runId": "run-1",
            "runGeneration": 1,
            "sessionVersion": 3,
            "allowedHintLevel": 1,
            "turnNo": 1,
            "intent": "FIRST",
            "tokenBudget": settings.task_token_budget,
            "executionDeadlineAt": iso_z(utcnow() + timedelta(seconds=90)),
            "traceId": "trace-1",
        }
        self.tutoring = default_tutoring()
        self.session = default_session()
        self.claim_error: Exception | None = None
        self.tutoring_error: Exception | None = None
        self.session_error: Exception | None = None
        self.complete_error: Exception | None = None
        self.complete_calls: list[dict] = []
        self.fail_calls: list[dict] = []
        self.claim_calls: list[tuple] = []
        self.session_context_called = 0
        self.fail_response = {"status": "RETRY_WAIT", "nextRunAt": "2026-12-23T08:05:00.000Z", "replayed": False}

    async def claim(self, task_id, event_id, dispatch_generation, trace_id):
        self.claim_calls.append((task_id, event_id, dispatch_generation, trace_id))
        if self.claim_error:
            raise self.claim_error
        return dict(self.claim_response)

    async def tutoring_context(self, task_id, run_id, run_generation):
        if self.tutoring_error:
            raise self.tutoring_error
        return self.tutoring

    async def session_context(self, task_id, run_id, run_generation):
        self.session_context_called += 1
        if self.session_error:
            raise self.session_error
        return self.session

    async def complete(self, task_id, payload):
        self.complete_calls.append(payload)
        if self.complete_error:
            raise self.complete_error
        return {
            "status": "SUCCEEDED",
            "sessionVersion": int(payload["expectedSessionVersion"]) + 1,
            "assistantMessageId": "msg-1",
            "replayed": False,
        }

    async def fail(self, task_id, payload):
        self.fail_calls.append(payload)
        return dict(self.fail_response)


class FakeRetriever:
    def __init__(self, chunks=None, degraded=False, error: Exception | None = None):
        self.chunks = chunks if chunks is not None else [
            RetrievedChunk(
                chunk_id=CHUNK_ID, document_id="java-multi-case-input", document_version=2,
                title="Java 多组输入处理", content="多组输入使用 while (in.hasNextInt()) 循环读取。",
                score=0.92, language="java", index_version="v1",
            )
        ]
        self.degraded = degraded
        self.error = error
        self.queries: list[str] = []

    def active_index_version(self) -> str:
        return "v1"

    async def search(self, query, language="java", index_version=None):
        self.queries.append(query)
        if self.error:
            raise self.error
        return SearchResult(chunks=list(self.chunks), degraded=self.degraded, reason=None)


class SequencedRetriever(FakeRetriever):
    """按查询返回预置片段列表，用于验证多查询合并与无命中补检。"""

    def __init__(self, responses: list[list[RetrievedChunk]]):
        super().__init__(chunks=[])
        self.responses = list(responses)

    async def search(self, query, language="java", index_version=None):
        self.queries.append(query)
        chunks = self.responses.pop(0) if self.responses else []
        return SearchResult(chunks=chunks, degraded=not chunks, reason=None if chunks else "NO_ABOVE_THRESHOLD")


def make_runner(settings, engine, counter, ledger, model, java, retriever):
    from app.agent.runner import DbRecorder

    recorder = DbRecorder(engine, settings)
    return TutoringRunner(
        settings=settings, java=java, model=model, counter=counter, ledger=ledger,
        retriever=retriever, recorder=recorder, engine=engine,
    )


def dispatch_message(task_id="task-1", event_id="evt-1", generation=1, trace_id="trace-1"):
    return DispatchMessage(
        protocol_version=1, event_type="AI_TASK_DISPATCH", task_id=task_id, event_id=event_id,
        dispatch_generation=generation, trace_id=trace_id, published_at="2026-12-23T08:00:00.000Z",
    )


@pytest.fixture()
def harness(settings, engine, counter, ledger):
    def build(script: list, java: FakeJava | None = None, retriever=None):
        from tests.conftest import ScriptedModel

        model = ScriptedModel()
        for item in script:
            model.push(item)
        java = java or FakeJava(settings)
        retriever = retriever if retriever is not None else FakeRetriever()
        runner = make_runner(settings, engine, counter, ledger, model, java, retriever)
        return runner, model, java, retriever

    return build


@pytest.mark.asyncio
async def test_happy_path_with_rag_complete_digest_ledger_and_records(settings, engine, harness):
    settings.context_snapshot_enabled = True
    citation = {"documentId": "java-multi-case-input", "documentVersion": 2, "chunkId": CHUNK_ID, "title": "Java 多组输入处理"}
    script = [
        json.dumps({"needKnowledge": True, "queries": ["Java 多组输入"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(citations=[citation])),
    ]
    runner, model, java, retriever = harness(script)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert state["completed"] is True and state["persisted"] is True
    from app.observability.logging import metrics

    snapshot = metrics.snapshot()
    assert snapshot.get("ai_runs_succeeded_total", 0) >= 1
    assert snapshot.get("ai_model_calls_total", 0) >= 1
    assert snapshot.get("ai_mq_acked_total", 0) >= 0
    assert state["templateDegraded"] is False and state["repairUsed"] is False
    assert [c["purpose"] for c in model.calls] == ["PLAN", "PLAN", "COMPOSE"]
    assert retriever.queries == ["Java 多组输入"]  # plan ≤2 次：第二次不再检索，直接 compose
    assert state["retrievalRefs"][0]["chunkId"] == CHUNK_ID
    assert state["citationInvalidCount"] == 0

    assert len(java.complete_calls) == 1
    payload = java.complete_calls[0]
    assert payload["runId"] == "run-1" and payload["runGeneration"] == 1
    assert payload["expectedSessionVersion"] == 3
    assert payload["result"]["hintLevel"] == 1
    assert payload["result"]["citations"] == [citation]
    assert payload["sessionUpdate"]["historySummary"] == "已针对多组输入给出第一轮提示，等待用户尝试。"
    assert payload["resultDigest"] == canonical_digest(payload["result"], payload["sessionUpdate"]["historySummary"])
    # compose 请求包含检索片段与当前判定
    compose_user = model.calls[-1]["messages"][1]["content"]
    assert "Java 多组输入处理" in compose_user and "WA" in compose_user and "多组输入求和" in compose_user

    with session_scope() as session:
        run = session.get(AgentRun, "run-1")
        assert run.status == "SUCCEEDED"
        assert run.graphNode == "persist_and_complete"
        assert run.promptVersion == settings.prompt_version
        assert run.indexVersion == "v1"
        assert json.loads(run.retrievalRefs)[0]["chunkId"] == CHUNK_ID
        calls = list(session.execute(select(AgentModelCall).order_by(AgentModelCall.callNo)).scalars())
        assert [c.purpose for c in calls] == ["PLAN", "PLAN", "COMPOSE"]
        assert all(c.ledgerState == "SETTLED" for c in calls)
        # 预留可证明上界：settled = max(实际 30, 预留)
        assert all(c.settledTokens == c.reservedInputTokens + c.reservedOutputTokens for c in calls)
        assert calls[0].estimationMode == "TOKENIZER"
        tools = list(session.execute(select(AgentToolCall).order_by(AgentToolCall.callNo)).scalars())
        assert [t.toolName for t in tools] == ["get_tutoring_context", "search_knowledge", "complete"]
        assert all(t.status == "SUCCEEDED" for t in tools)
        snapshots = list(session.execute(select(AgentContextSnapshot)).scalars())
        assert {s.kind for s in snapshots} == {"TUTORING_CONTEXT", "RETRIEVAL", "FINAL_PROMPT"}


@pytest.mark.asyncio
async def test_plan_skips_knowledge_marks_retrieval_degraded_and_composes_without_citations(settings, harness):
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(retrieval_degraded=True)),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, retriever = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert retriever.queries == []
    assert state["retrievalDegraded"] is True
    assert [c["purpose"] for c in model.calls] == ["PLAN", "COMPOSE"]
    assert "无可靠检索结果" in model.calls[-1]["messages"][1]["content"]
    assert java.complete_calls[0]["result"]["retrievalDegraded"] is True


@pytest.mark.asyncio
async def test_plan_model_skip_falls_back_to_retrieval_for_non_ac(settings, harness):
    citation = {"documentId": "java-multi-case-input", "documentVersion": 2, "chunkId": CHUNK_ID, "title": "Java 多组输入处理"}
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(citations=[citation])),
    ]
    runner, model, java, retriever = harness(script)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert len(retriever.queries) == 1 and "多组输入" in retriever.queries[0]
    assert state["retrievalDegraded"] is False
    assert state["retrievalRefs"][0]["chunkId"] == CHUNK_ID
    assert [c["purpose"] for c in model.calls] == ["PLAN", "PLAN", "COMPOSE"]


@pytest.mark.asyncio
async def test_partial_query_hit_is_not_marked_retrieval_degraded(settings, harness):
    citation = {"documentId": "java-tle-complexity", "documentVersion": 2, "chunkId": CHUNK_ID,
                "title": "Java 时间复杂度"}
    chunk = RetrievedChunk(
        chunk_id=CHUNK_ID, document_id="java-tle-complexity", document_version=2,
        title="Java 时间复杂度", content="分析循环层数与数据规模。",
        score=0.88, language="java", index_version="v1",
    )
    retriever = SequencedRetriever([[], [chunk]])
    script = [
        json.dumps({"needKnowledge": True, "queries": ["无命中查询一", "无命中查询二"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(citations=[citation])),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, retriever = harness(script, java=java, retriever=retriever)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert retriever.queries == ["无命中查询一", "无命中查询二"]
    assert state["retrievalDegraded"] is False
    assert state["retrievalRefs"][0]["chunkId"] == CHUNK_ID
    assert len(java.complete_calls[0]["result"]["citations"]) == 1


@pytest.mark.asyncio
async def test_plan_query_miss_retries_with_fallback_query(settings, harness):
    citation = {"documentId": "java-multi-case-input", "documentVersion": 2, "chunkId": CHUNK_ID,
                "title": "Java 多组输入处理"}
    chunk = RetrievedChunk(
        chunk_id=CHUNK_ID, document_id="java-multi-case-input", document_version=2,
        title="Java 多组输入处理", content="多组输入使用 while (in.hasNextInt()) 循环读取。",
        score=0.91, language="java", index_version="v1",
    )
    retriever = SequencedRetriever([[], [chunk]])
    script = [
        json.dumps({"needKnowledge": True, "queries": ["具体题面算法词 无命中"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(citations=[citation])),
    ]
    runner, model, java, retriever = harness(script, retriever=retriever)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert len(retriever.queries) == 2
    assert retriever.queries[0] == "具体题面算法词 无命中"
    assert "状态重置" in retriever.queries[1]
    assert state["retrievalDegraded"] is False
    assert state["retrievalRefs"][0]["chunkId"] == CHUNK_ID


@pytest.mark.asyncio
async def test_plan_parse_failure_falls_back_to_retrieval(settings, harness):
    citation = {"documentId": "java-multi-case-input", "documentVersion": 2, "chunkId": CHUNK_ID,
                "title": "Java 多组输入处理"}
    script = [
        "not-a-json-plan-output",
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(citations=[citation])),
    ]
    runner, model, java, retriever = harness(script)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert len(retriever.queries) == 1 and "状态重置" in retriever.queries[0]
    assert state["retrievalDegraded"] is False
    assert state["retrievalRefs"][0]["chunkId"] == CHUNK_ID


@pytest.mark.asyncio
async def test_budget_exhausted_before_compose_uses_template_without_model_call(settings, engine, counter, ledger, harness):
    settings.task_token_budget = 300  # 小于一次预留（输入+256 输出），plan 预留失败
    script: list = []
    runner, model, java, _ = harness(script)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert model.calls == []
    assert state["templateDegraded"] is True
    assert state["fallbackReason"] == "BUDGET_EXHAUSTED"
    payload = java.complete_calls[0]
    assert payload["result"]["templateDegraded"] is True
    assert payload["result"]["retrievalDegraded"] is True
    assert payload["result"]["citations"] == []
    assert "受限模板降级" in payload["result"]["limitations"]
    with session_scope() as session:
        assert session.query(AgentModelCall).count() == 0
        run = session.get(AgentRun, "run-1")
        assert run.templateDegraded is True and run.retrievalDegraded is True
        assert run.status == "SUCCEEDED"


@pytest.mark.asyncio
async def test_claim_not_granted_acks_without_model_call_or_run(settings, engine, harness):
    java = FakeJava(settings)
    java.claim_response = {"claimed": False, "reason": "STALE_EVENT"}
    runner, model, java, _ = harness([], java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert outcome.reason == "CLAIM_FALSE:STALE_EVENT"
    assert model.calls == []
    with session_scope() as session:
        assert session.query(AgentRun).count() == 0
    # Java 依赖异常 → NACK
    java.claim_error = ToolError("AI_CONTEXT_UNAVAILABLE", "down")
    blocked = await runner.handle_message(dispatch_message())
    assert blocked.action == "nack"


@pytest.mark.asyncio
async def test_invalid_json_repaired_once_then_succeeds(settings, harness):
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        "这不是 JSON",
        compose_envelope(result_payload(retrieval_degraded=True)),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert state["repairUsed"] is True
    assert state["templateDegraded"] is False
    assert [c["purpose"] for c in model.calls] == ["PLAN", "COMPOSE", "REPAIR"]
    assert len(java.complete_calls) == 1
    with session_scope() as session:
        assert session.get(AgentRun, "run-1").repairUsed is True


@pytest.mark.asyncio
async def test_invalid_output_twice_falls_back_to_valid_template(settings, harness):
    bad = json.dumps(result_payload(hint_level=2, hint="这是越权的二级提示。"))
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        bad,
        bad,
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert state["templateDegraded"] is True and state["repairUsed"] is True
    assert state["fallbackReason"] == "OUTPUT_INVALID"
    payload = java.complete_calls[0]
    assert payload["result"]["templateDegraded"] is True
    assert payload["result"]["hintLevel"] == 1
    assert validate_result(payload["result"], 1).ok
    assert [c["purpose"] for c in model.calls] == ["PLAN", "COMPOSE", "REPAIR"]


@pytest.mark.asyncio
async def test_content_policy_violation_repaired_to_local_hint_or_fallback(settings, harness):
    fenced = json.dumps(result_payload(hint="可以直接这样：\n```java\nint sum = 0;\n```"))
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        fenced,
        compose_envelope(result_payload(retrieval_degraded=True),
                         summary="修复为不含代码的提示。"),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert outcome.state["templateDegraded"] is False
    assert [c["purpose"] for c in model.calls] == ["PLAN", "COMPOSE", "REPAIR"]
    assert java.complete_calls


@pytest.mark.asyncio
async def test_fabricated_citation_repaired_then_removed_with_limitation(settings, harness):
    foreign = {"documentId": "fake-doc", "documentVersion": 1, "chunkId": SECOND_CHUNK_ID, "title": "不存在的文档"}
    bad = json.dumps(result_payload(citations=[foreign]))
    script = [
        json.dumps({"needKnowledge": True, "queries": ["多组输入"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        bad,   # compose 虚构引用
        bad,   # repair 仍虚构 → 校验移除引用
    ]
    runner, model, java, _ = harness(script)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    payload = java.complete_calls[0]
    assert payload["result"]["citations"] == []
    assert "已移除无法核实的引用" in payload["result"]["limitations"]
    assert state["citationInvalidCount"] >= 1
    with session_scope() as session:
        assert session.get(AgentRun, "run-1").citationInvalidCount >= 1
    assert validate_result(payload["result"], 1).ok


@pytest.mark.asyncio
async def test_context_unavailable_fails_without_model_call(settings, harness):
    java = FakeJava(settings)
    java.tutoring_error = ToolError("AI_CONTEXT_UNAVAILABLE", "context unavailable")
    runner, model, java, _ = harness([], java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert model.calls == []
    assert java.fail_calls == [{"runId": "run-1", "runGeneration": 1, "errorCode": "AI_CONTEXT_UNAVAILABLE"}]
    with session_scope() as session:
        run = session.get(AgentRun, "run-1")
        assert run.status == "FAILED" and run.errorCode == "AI_CONTEXT_UNAVAILABLE"
        assert run.graphNode == "record_failure"


@pytest.mark.asyncio
async def test_tool_timeout_maps_to_ai_tool_timeout(settings, harness):
    java = FakeJava(settings)
    java.tutoring_error = ToolError("AI_TOOL_TIMEOUT", "timeout")
    runner, model, java, _ = harness([], java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert java.fail_calls[0]["errorCode"] == "AI_TOOL_TIMEOUT"


@pytest.mark.asyncio
async def test_model_timeout_after_send_preserves_reserved_and_fails_task_retry(settings, engine, harness):
    # compose 首次超时（已发出，保留 RESERVED）→ 重试需独立预留，再次超时后任务失败
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        ModelError("AI_MODEL_TIMEOUT", "read timeout", retryable=True, sent=True),
        ModelError("AI_MODEL_TIMEOUT", "read timeout", retryable=True, sent=True),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert java.fail_calls[0]["errorCode"] == "AI_MODEL_TIMEOUT"
    assert java.fail_response["status"] == "RETRY_WAIT"
    assert len(model.calls) == 3  # plan + compose 首次 + compose 重试，每次 HTTP 尝试都有账本行
    with session_scope() as session:
        calls = list(session.execute(select(AgentModelCall).order_by(AgentModelCall.callNo)).scalars())
        assert len(calls) == 3
        assert calls[0].ledgerState == "SETTLED"
        assert calls[1].ledgerState == "RESERVED"  # 结果未知：永不释放
        assert calls[1].errorCode == "AI_MODEL_TIMEOUT"
        assert calls[2].ledgerState == "RESERVED"  # 重试同样独立保留预留
        assert calls[2].errorCode == "AI_MODEL_TIMEOUT"
        run = session.get(AgentRun, "run-1")
        assert run.status == "FAILED" and run.errorCode == "AI_MODEL_TIMEOUT"


@pytest.mark.asyncio
async def test_model_timeout_then_retry_success_records_both_reservations(settings, engine, harness):
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        ModelError("AI_MODEL_TIMEOUT", "read timeout", retryable=True, sent=True),
        compose_envelope(result_payload(retrieval_degraded=True)),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack" and outcome.state["completed"] is True
    assert len(model.calls) == 3
    assert len(java.complete_calls) == 1
    with session_scope() as session:
        calls = list(session.execute(select(AgentModelCall).order_by(AgentModelCall.callNo)).scalars())
    assert [c.ledgerState for c in calls] == ["SETTLED", "RESERVED", "SETTLED"]
    assert [c.purpose for c in calls] == ["PLAN", "COMPOSE", "COMPOSE"]
    assert calls[1].errorCode == "AI_MODEL_TIMEOUT"
    # 预留仍计入累计用量，后续新 run 继承保守记账
    from app.repositories.ledger import LedgerRepository

    usage = LedgerRepository(engine).usage("task-1")
    assert usage.reserved_tokens == calls[1].reservedInputTokens + calls[1].reservedOutputTokens


@pytest.mark.asyncio
async def test_model_connect_failure_not_sent_aborts_reservation(settings, engine, harness):
    from app.repositories.ledger import LedgerRepository

    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        ModelError("AI_MODEL_UNAVAILABLE", "connect failed", retryable=True, sent=False),
        ModelError("AI_MODEL_UNAVAILABLE", "connect failed", retryable=True, sent=False),
    ]
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert len(model.calls) == 3
    with session_scope() as session:
        calls = list(session.execute(select(AgentModelCall).order_by(AgentModelCall.callNo)).scalars())
        # plan 已结算；compose 两次连接失败均因可证明未发出而 ABORTED
        assert [c.ledgerState for c in calls] == ["SETTLED", "ABORTED", "ABORTED"]
    usage = LedgerRepository(engine).usage("task-1")
    assert usage.reserved_tokens == 0 and usage.settled_tokens > 0


@pytest.mark.asyncio
async def test_stale_run_on_complete_is_acked_and_run_abandoned(settings, harness):
    java = FakeJava(settings)
    java.tutoring["judge"]["verdict"] = "AC"
    java.complete_error = StaleRunError("AI_STALE_RUN")
    script = [
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(retrieval_degraded=True)),
    ]
    runner, model, java, _ = harness(script, java=java)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert outcome.reason == "AI_STALE_RUN"
    with session_scope() as session:
        assert session.get(AgentRun, "run-1").status == "ABANDONED"


@pytest.mark.asyncio
async def test_deadline_exhausted_before_plan_uses_template(settings, harness):
    from app.agent.graph import initial_state

    script: list = []
    runner, model, java, _ = harness(script)
    state = initial_state(
        settings=settings, task_id="task-1", run_id="run-1", run_generation=1,
        session_version=3, allowed_hint_level=2, turn_no=1, intent="FIRST",
        token_budget=settings.task_token_budget, deadline_at=time.monotonic() - 1, trace_id="trace-1",
    )
    result = await runner.graph.ainvoke(state, config={"recursion_limit": 40})
    assert model.calls == []
    assert result["completed"] is True and result["templateDegraded"] is True
    assert result["fallbackReason"] == "DEADLINE"
    assert result["result"]["hintLevel"] == 2
    assert result["result"]["citations"] == []
    assert java.complete_calls[0]["result"]["templateDegraded"] is True


@pytest.mark.asyncio
async def test_second_turn_more_hint_uses_session_context_and_expected_version(settings, harness):
    java = FakeJava(settings)
    java.claim_response.update({
        "runId": "run-2", "runGeneration": 2, "sessionVersion": 4,
        "allowedHintLevel": 2, "turnNo": 2, "intent": "MORE_HINT",
    })
    java.tutoring["task"] = {"turnNo": 2, "intent": "MORE_HINT", "allowedHintLevel": 2}
    chunk = RetrievedChunk(
        chunk_id=CHUNK_ID, document_id="java-multi-case-input", document_version=2,
        title="Java 多组输入处理", content="多组输入循环读取，每组重新初始化。", score=0.9,
        language="java", index_version="v1",
    )
    retriever = FakeRetriever([chunk])
    citation = {"documentId": "java-multi-case-input", "documentVersion": 2, "chunkId": CHUNK_ID, "title": "Java 多组输入处理"}
    script = [
        json.dumps({"needKnowledge": True, "queries": ["多组输入 状态重置"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(hint_level=2, citations=[citation]), summary="已给出 L2 提示。"),
    ]
    runner, model, java, _ = harness(script, java=java, retriever=retriever)
    outcome = await runner.handle_message(dispatch_message("task-1", "evt-2", 2, "trace-2"))
    assert outcome.action == "ack"
    state = outcome.state
    assert java.session_context_called == 1
    assert state["sessionId"] == "session-1"
    assert state["currentHintLevel"] == 1
    compose_prompt = model.calls[-1]["messages"][1]["content"]
    assert "还是不明白为什么累加结果不对" in compose_prompt
    assert "已提示检查多组输入" in compose_prompt
    assert "intent=MORE_HINT" in compose_prompt
    payload = java.complete_calls[0]
    assert payload["expectedSessionVersion"] == 4
    assert payload["result"]["hintLevel"] == 2
    assert payload["sessionUpdate"]["historySummary"] == "已给出 L2 提示。"
    with session_scope() as session:
        run = session.get(AgentRun, "run-2")
        assert run.sessionId == "session-1" and run.sessionVersion == 4
        tools = list(session.execute(select(AgentToolCall).order_by(AgentToolCall.callNo)).scalars())
        assert [t.toolName for t in tools] == [
            "get_tutoring_context", "get_session_context", "search_knowledge", "complete",
        ]


@pytest.mark.asyncio
async def test_retrieval_failure_degrades_and_completes_without_citations(settings, harness):
    retriever = FakeRetriever(error=RuntimeError("qdrant unavailable"))
    script = [
        json.dumps({"needKnowledge": True, "queries": ["多组输入"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(retrieval_degraded=True)),
    ]
    runner, model, java, _ = harness(script, retriever=retriever)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert state["retrievalDegraded"] is True
    assert state["retrievalChunks"] == []
    assert state["completed"] is True and state["templateDegraded"] is False
    assert "未检索到可靠知识依据" in model.calls[-1]["messages"][1]["content"]
    with session_scope() as session:
        run = session.get(AgentRun, "run-1")
        assert run.retrievalDegraded is True
        tools = list(session.execute(select(AgentToolCall).order_by(AgentToolCall.callNo)).scalars())
        search_call = [t for t in tools if t.toolName == "search_knowledge"][0]
        assert search_call.status == "FAILED" and search_call.errorCode == "AI_DEPENDENCY_UNAVAILABLE"


@pytest.mark.asyncio
async def test_model_cannot_hide_degraded_retrieval_flag(settings, harness):
    retriever = FakeRetriever(chunks=[])
    script = [
        json.dumps({"needKnowledge": True, "queries": ["多组输入"]}),
        json.dumps({"needKnowledge": False, "queries": []}),
        compose_envelope(result_payload(retrieval_degraded=False)),
        compose_envelope(result_payload(retrieval_degraded=True)),
    ]
    runner, model, java, _ = harness(script, retriever=retriever)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    state = outcome.state
    assert state["retrievalDegraded"] is True
    assert state["repairUsed"] is True
    assert [c["purpose"] for c in model.calls] == ["PLAN", "PLAN", "COMPOSE", "REPAIR"]
    assert "RETRIEVAL_DEGRADED_REQUIRED" in model.calls[-1]["messages"][1]["content"]
    payload = java.complete_calls[0]
    assert payload["result"]["retrievalDegraded"] is True
    assert payload["result"]["citations"] == []
    with session_scope() as session:
        run = session.get(AgentRun, "run-1")
        assert run.retrievalDegraded is True and run.repairUsed is True


@pytest.mark.asyncio
async def test_plan_model_error_triggers_fail_writeback(settings, harness):
    script = [
        ModelError("AI_MODEL_RATE_LIMITED", "429", retryable=True, sent=True),
        ModelError("AI_MODEL_RATE_LIMITED", "429", retryable=True, sent=True),
    ]
    runner, model, java, _ = harness(script)
    outcome = await runner.handle_message(dispatch_message())
    assert outcome.action == "ack"
    assert len(model.calls) == 2  # 429 最多重试 1 次，两次尝试均独立预留
    assert java.fail_calls[0]["errorCode"] == "AI_MODEL_RATE_LIMITED"
    assert java.complete_calls == []


def test_templates_pass_validation_for_all_levels_and_verdicts():
    for level in (1, 2, 3):
        for verdict in ("WA", "TLE", "CE", "RE", "MLE", "OUTPUT_LIMIT", "AC"):
            for degraded in (True, False):
                template = build_template_result(
                    allowed_hint_level=level, intent="FIRST", verdict=verdict,
                    retrieval_degraded=degraded, reason="BUDGET_EXHAUSTED",
                    extra_notes=["题目样例有删节", "历史摘要已截断"],
                )
                outcome = validate_result(template, level)
                assert outcome.ok, (level, verdict, degraded, outcome.violations)
                assert template["templateDegraded"] is True
                assert template["citations"] == []
                assert len(template["limitations"]) <= 300
    assert validate_decode("bad") is False


def validate_decode(raw: str) -> bool:
    try:
        decode_dispatch_message(raw)
        return True
    except Exception:
        return False
