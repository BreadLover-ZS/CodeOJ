"""任务处理编排：MQ 消息 → claim → run 记录 → Agent 图 → ACK/NACK/Reject 结论。"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.engine import Engine

from app.agent.graph import AgentDeps, Recorder, build_graph, initial_state
from app.core.config import Settings
from app.core.errors import MessageDecodeError, StaleRunError, ToolError
from app.core.model_client import ModelClient
from app.core.timeutil import parse_iso, utcnow
from app.core.tokens import TokenCounter
from app.observability.logging import metrics
from app.repositories.db import session_scope
from app.repositories.ledger import LedgerRepository
from app.repositories.run_repository import RunRepository
from app.repositories.snapshot_repository import SnapshotRepository
from app.repositories.tool_call_repository import ToolCallRepository
from app.tools.java_client import JavaToolClient

MAX_MESSAGE_BYTES = 2048


@dataclass
class DispatchMessage:
    protocol_version: int
    event_type: str
    task_id: str
    event_id: str
    dispatch_generation: int
    trace_id: str
    published_at: str


@dataclass
class Outcome:
    action: str  # ack / nack / reject
    reason: str | None = None
    state: dict[str, Any] | None = None


def decode_dispatch_message(raw: bytes | str) -> DispatchMessage:
    if isinstance(raw, bytes):
        if len(raw) > MAX_MESSAGE_BYTES:
            raise MessageDecodeError("message too large")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MessageDecodeError("invalid utf-8") from exc
    else:
        text = raw
    try:
        data = json.loads(text)
    except Exception as exc:
        raise MessageDecodeError("invalid json") from exc
    if not isinstance(data, dict):
        raise MessageDecodeError("message must be object")
    protocol_version = data.get("protocolVersion")
    if not isinstance(protocol_version, int) or isinstance(protocol_version, bool) or protocol_version != 1:
        raise MessageDecodeError("unsupported protocolVersion")
    if data.get("eventType") != "AI_TASK_DISPATCH":
        raise MessageDecodeError("unsupported eventType")
    task_id = data.get("taskId")
    event_id = data.get("eventId")
    generation = data.get("dispatchGeneration")
    trace_id = data.get("traceId")
    published_at = data.get("publishedAt")
    if not isinstance(task_id, str) or not task_id.strip():
        raise MessageDecodeError("missing taskId")
    if not isinstance(event_id, str) or not event_id.strip():
        raise MessageDecodeError("missing eventId")
    if not isinstance(generation, int) or isinstance(generation, bool) or generation < 1:
        raise MessageDecodeError("invalid dispatchGeneration")
    if not isinstance(trace_id, str) or not trace_id.strip():
        raise MessageDecodeError("missing traceId")
    if not isinstance(published_at, str) or not published_at.strip():
        raise MessageDecodeError("missing publishedAt")
    return DispatchMessage(
        protocol_version=protocol_version,
        event_type="AI_TASK_DISPATCH",
        task_id=task_id.strip(),
        event_id=event_id.strip(),
        dispatch_generation=generation,
        trace_id=trace_id.strip(),
        published_at=published_at.strip(),
    )


class DbRecorder:
    """运行记录、工具调用、快照的持久化（每次操作独立短事务）。"""

    def __init__(self, engine: Engine, settings: Settings):
        self.engine = engine
        self.settings = settings

    def update_node(self, run_id: str, node: str) -> None:
        from app.repositories.db import init_engine  # noqa: F401  (engine 已初始化)

        with session_scope() as session:
            RunRepository(session).update_node(run_id, node)

    def record_tool(self, *, run_id: str, tool_name: str, args: object, status: str,
                    error_code: str | None, latency_ms: int) -> None:
        with session_scope() as session:
            repo = ToolCallRepository(session)
            call_no = repo.next_call_no(run_id)
            repo.record(
                run_id=run_id, call_no=call_no, tool_name=tool_name, args=args,
                status=status, error_code=error_code, latency_ms=latency_ms,
            )

    def record_refs(self, run_id: str, refs: list[dict[str, Any]]) -> None:
        with session_scope() as session:
            RunRepository(session).set_retrieval_refs(run_id, refs)

    def bind_session(self, run_id: str, session_id: str, session_version: int) -> None:
        with session_scope() as session:
            run = RunRepository(session).find(run_id)
            if run is not None:
                run.sessionId = session_id or run.sessionId
                if session_version:
                    run.sessionVersion = session_version

    def snapshot(self, run_id: str, kind: str, payload: dict[str, Any]) -> None:
        with session_scope() as session:
            SnapshotRepository(
                session, enabled=self.settings.context_snapshot_enabled,
                retention_days=self.settings.snapshot_retention_days,
            ).save(run_id=run_id, kind=kind, payload=payload)

    def model_call_done(self, *, run_id: str, call_no: int, purpose: str,
                        error_code: str | None, schema_valid: bool | None) -> None:
        # 模型调用明细与结算由 agent_model_call 账本记录，此处保留观测扩展点
        return None

    def finish(self, run_id: str, **kwargs: Any) -> None:
        with session_scope() as session:
            RunRepository(session).finish(run_id, **kwargs)


class TutoringRunner:
    def __init__(
        self,
        *,
        settings: Settings,
        java: JavaToolClient,
        model: ModelClient,
        counter: TokenCounter,
        ledger: LedgerRepository,
        retriever: Any,
        recorder: Recorder,
        engine: Engine,
    ):
        self.settings = settings
        self.deps = AgentDeps(
            settings=settings, java=java, model=model, counter=counter,
            ledger=ledger, retriever=retriever, recorder=recorder,
        )
        self.graph = build_graph(self.deps)
        self.engine = engine
        self._recorder = recorder

    async def handle_message(self, message: DispatchMessage) -> Outcome:
        settings = self.settings
        trace_id = message.trace_id or str(uuid.uuid4())
        try:
            claim = await self.deps.java.claim(
                message.task_id, message.event_id, message.dispatch_generation, trace_id
            )
        except StaleRunError:
            metrics.inc("ai_claim_stale_total")
            return Outcome("ack", reason="AI_STALE_RUN")
        except ToolError as exc:
            # Java/依赖异常：持久结果未知 → NACK/requeue，由恢复扫描兜底
            metrics.inc("ai_claim_errors_total")
            return Outcome("nack", reason=exc.code)
        if not claim.get("claimed"):
            reason = str(claim.get("reason"))
            metrics.inc("ai_claim_rejected_total")
            metrics.inc(f"ai_claim_rejected_{reason.lower()}_total")
            return Outcome("ack", reason=f"CLAIM_FALSE:{claim.get('reason')}")
        metrics.inc("ai_claim_granted_total")

        run_id = claim["runId"]
        run_generation = int(claim["runGeneration"])
        now = utcnow()
        try:
            deadline_wall = parse_iso(claim["executionDeadlineAt"])
            wall_remaining = max(1.0, (deadline_wall - now).total_seconds())
        except Exception:
            wall_remaining = float(settings.execution_deadline_seconds)
        run_seconds = min(settings.run_budget_seconds, max(1.0, wall_remaining - 25.0))
        deadline_at = time.monotonic() + run_seconds

        try:
            active_index_version = (
                getattr(self.deps.retriever, "active_index_version", lambda: "")() or ""
            )
        except Exception:
            active_index_version = ""
        with session_scope() as session:
            RunRepository(session).create_if_absent(
                run_id=run_id,
                task_id=message.task_id,
                run_generation=run_generation,
                session_id="",
                prompt_version=settings.prompt_version,
                model=settings.model_name,
                index_version=active_index_version,
                embedding_model=settings.embedding_model,
                allowed_hint_level=int(claim["allowedHintLevel"]),
                session_version=int(claim["sessionVersion"]),
                trace_id=trace_id[:36],
                started_at=now,
                deadline_at=deadline_wall if wall_remaining > 0 else now,
            )

        state = initial_state(
            settings=settings,
            task_id=message.task_id,
            run_id=run_id,
            run_generation=run_generation,
            session_version=int(claim["sessionVersion"]),
            allowed_hint_level=int(claim["allowedHintLevel"]),
            turn_no=int(claim["turnNo"]),
            intent=str(claim["intent"]),
            token_budget=int(claim["tokenBudget"]),
            deadline_at=deadline_at,
            trace_id=trace_id,
            index_version=active_index_version,
        )
        try:
            final_state = await self.graph.ainvoke(state, config={"recursion_limit": 40})
        except StaleRunError:
            self._mark_abandoned(run_id)
            return Outcome("ack", reason="AI_STALE_RUN")
        except ToolError as exc:
            return Outcome("nack", reason=exc.code)
        except Exception as exc:  # 未分类内部错误：fail 回写 AI_INTERNAL_ERROR（可恢复），回写失败则 NACK
            return await self._handle_unexpected(message, run_id, run_generation, exc)

        if final_state.get("completed"):
            metrics.inc("ai_worker_acked_total")
            return Outcome("ack", reason=final_state.get("node"), state=final_state)
        metrics.inc("ai_worker_nacked_total")
        return Outcome("nack", reason="INCOMPLETE")

    def _mark_abandoned(self, run_id: str) -> None:
        try:
            self._recorder.finish(run_id, status="ABANDONED", finished_at=utcnow(), error_code="AI_STALE_RUN")
        except Exception:
            pass

    async def _handle_unexpected(
        self, message: DispatchMessage, run_id: str, run_generation: int, exc: Exception
    ) -> Outcome:
        try:
            self._recorder.finish(
                run_id, status="FAILED", finished_at=utcnow(), error_code="AI_INTERNAL_ERROR"
            )
        except Exception:
            pass
        try:
            await self.deps.java.fail(
                message.task_id,
                {"runId": run_id, "runGeneration": run_generation, "errorCode": "AI_INTERNAL_ERROR"},
            )
            return Outcome("ack", reason="AI_INTERNAL_ERROR")
        except StaleRunError:
            return Outcome("ack", reason="AI_STALE_RUN")
        except Exception:
            return Outcome("nack", reason="AI_INTERNAL_ERROR")
