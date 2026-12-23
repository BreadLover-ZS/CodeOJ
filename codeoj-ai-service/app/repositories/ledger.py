"""8.6 Token 预算预留—结算账本（agent_model_call）。

不变量：Σ(SETTLED settledTokens) + Σ(RESERVED 预留全额) ≤ task.tokenBudget（检查—预留原子）。
- 检查与 RESERVED 写入在同一事务，MySQL 下用 GET_LOCK('ai-budget-{taskId}', 5) 串行化，提交后释放；
- 结算取 max(实际, 预留)，实际低于预留不返还；无 usage 按预留全额；
- 结果未知（超时/断连）的 RESERVED 永不释放；仅可证明请求未发出才 ABORTED；
- 实际 > 预留：按实际结算并标记 budgetOverrun，剩余可用预算变为负数，后续预约定失败（冻结）。
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import func, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models.db import AgentModelCall

_SQLITE_LOCK = threading.Lock()


@dataclass
class Reservation:
    call_id: str
    reserved_input: int
    reserved_output: int
    estimation_mode: str


@dataclass
class Settlement:
    call_id: str
    settled_tokens: int
    actual_total: int | None
    overrun: bool


@dataclass
class TaskUsage:
    settled_tokens: int
    reserved_tokens: int
    total_tokens: int


class LedgerRepository:
    def __init__(self, engine: Engine):
        self.engine = engine

    def _is_mysql(self) -> bool:
        return self.engine.dialect.name == "mysql"

    def _has_overrun(self, conn, task_id: str) -> bool:
        row = conn.execute(
            text(
                "SELECT COUNT(1) FROM agent_model_call WHERE taskId=:taskId "
                "AND ledgerState='SETTLED' AND settledTokens > reservedInputTokens + reservedOutputTokens"
            ),
            {"taskId": task_id},
        ).scalar()
        return bool(row and int(row) > 0)

    def _used_tokens(self, conn, task_id: str) -> int:
        row = conn.execute(
            text(
                "SELECT COALESCE(SUM(CASE WHEN ledgerState='SETTLED' THEN settledTokens "
                "WHEN ledgerState='RESERVED' THEN reservedInputTokens + reservedOutputTokens "
                "ELSE 0 END), 0) FROM agent_model_call WHERE taskId=:taskId"
            ),
            {"taskId": task_id},
        ).scalar()
        return int(row or 0)

    def reserve(
        self,
        *,
        task_id: str,
        run_id: str,
        call_no: int,
        purpose: str,
        model: str,
        reserved_input: int,
        reserved_output: int,
        token_budget: int,
        estimation_mode: str,
        now: datetime | None = None,
    ) -> Reservation | None:
        if reserved_input < 0 or reserved_output <= 0:
            raise ValueError("invalid reservation size")
        lock_name = f"ai-budget-{task_id}"
        if self._is_mysql():
            with self.engine.connect() as conn:
                acquired = conn.execute(text("SELECT GET_LOCK(:name, 5)"), {"name": lock_name}).scalar()
                if acquired != 1:
                    return None
                try:
                    conn.commit()
                    return self._reserve_in_tx(
                        conn, task_id, run_id, call_no, purpose, model,
                        reserved_input, reserved_output, token_budget, estimation_mode, now,
                    )
                finally:
                    try:
                        conn.execute(text("SELECT RELEASE_LOCK(:name)"), {"name": lock_name})
                        conn.commit()
                    except Exception:
                        pass
        with _SQLITE_LOCK:
            with self.engine.connect() as conn:
                return self._reserve_in_tx(
                    conn, task_id, run_id, call_no, purpose, model,
                    reserved_input, reserved_output, token_budget, estimation_mode, now,
                )

    def _reserve_in_tx(
        self, conn, task_id, run_id, call_no, purpose, model,
        reserved_input, reserved_output, token_budget, estimation_mode, now,
    ) -> Reservation | None:
        trans = conn.begin()
        try:
            # 8.6：只要该 task 曾出现实际用量 > 预留（budgetOverrun），立即冻结后续所有预留。
            if self._has_overrun(conn, task_id):
                trans.rollback()
                return None
            used = self._used_tokens(conn, task_id)
            cost = reserved_input + reserved_output
            if used + cost > token_budget:
                trans.rollback()
                return None
            call_id = str(uuid.uuid4())
            conn.execute(
                AgentModelCall.__table__.insert().values(
                    id=call_id,
                    runId=run_id,
                    taskId=task_id,
                    callNo=call_no,
                    purpose=purpose,
                    model=model,
                    ledgerState="RESERVED",
                    estimationMode=estimation_mode,
                    reservedInputTokens=reserved_input,
                    reservedOutputTokens=reserved_output,
                    startedAt=now or utcnow(),
                )
            )
            trans.commit()
            return Reservation(call_id, reserved_input, reserved_output, estimation_mode)
        except Exception:
            trans.rollback()
            raise

    def settle(
        self,
        call_id: str,
        *,
        actual_input: int | None,
        actual_output: int | None,
        usage_present: bool = True,
        http_status: int | None = None,
        schema_valid: bool | None = None,
        latency_ms: int | None = None,
        error_code: str | None = None,
        now: datetime | None = None,
    ) -> Settlement:
        with Session(self.engine) as session:
            call = session.get(AgentModelCall, call_id)
            if call is None:
                raise KeyError(call_id)
            if call.ledgerState != "RESERVED":
                return Settlement(
                    call_id,
                    int(call.settledTokens or 0),
                    (call.actualInputTokens or 0) + (call.actualOutputTokens or 0) if call.actualInputTokens is not None else None,
                    False,
                )
            reserved_total = call.reservedInputTokens + call.reservedOutputTokens
            if not usage_present:
                settled = reserved_total
                actual_total = None
                overrun = False
            else:
                actual_total = int(actual_input or 0) + int(actual_output or 0)
                settled = max(actual_total, reserved_total)
                overrun = actual_total > reserved_total
            call.ledgerState = "SETTLED"
            call.actualInputTokens = actual_input if usage_present else None
            call.actualOutputTokens = actual_output if usage_present else None
            call.settledTokens = settled
            call.httpStatus = http_status
            call.schemaValid = schema_valid
            call.latencyMs = latency_ms
            call.errorCode = error_code
            call.settledAt = now or utcnow()
            session.commit()
            return Settlement(call_id, settled, actual_total, overrun)

    def note_unknown(self, call_id: str, *, error_code: str, http_status: int | None = None,
                     latency_ms: int | None = None) -> None:
        """结果未知（请求可能已发出）：保持 RESERVED 永不释放，仅记录错误信息。"""
        with Session(self.engine) as session:
            call = session.get(AgentModelCall, call_id)
            if call is None or call.ledgerState != "RESERVED":
                return
            call.errorCode = error_code
            call.httpStatus = http_status
            call.latencyMs = latency_ms
            session.commit()

    def abort(self, call_id: str, *, error_code: str = "AI_MODEL_UNAVAILABLE", now: datetime | None = None) -> bool:
        """仅可证明请求未发出（如连接被拒/DNS 失败）时释放预留。"""
        with Session(self.engine) as session:
            call = session.get(AgentModelCall, call_id)
            if call is None or call.ledgerState != "RESERVED":
                return False
            call.ledgerState = "ABORTED"
            call.errorCode = error_code
            call.settledAt = now or utcnow()
            session.commit()
            return True

    def usage(self, task_id: str) -> TaskUsage:
        with Session(self.engine) as session:
            settled = session.execute(
                select(func.coalesce(func.sum(AgentModelCall.settledTokens), 0)).where(
                    AgentModelCall.taskId == task_id, AgentModelCall.ledgerState == "SETTLED"
                )
            ).scalar()
            reserved = session.execute(
                select(
                    func.coalesce(
                        func.sum(AgentModelCall.reservedInputTokens + AgentModelCall.reservedOutputTokens), 0
                    )
                ).where(AgentModelCall.taskId == task_id, AgentModelCall.ledgerState == "RESERVED")
            ).scalar()
        s = int(settled or 0)
        r = int(reserved or 0)
        return TaskUsage(settled_tokens=s, reserved_tokens=r, total_tokens=s + r)

    def calls(self, task_id: str) -> list[AgentModelCall]:
        with Session(self.engine) as session:
            return list(
                session.execute(
                    select(AgentModelCall)
                    .where(AgentModelCall.taskId == task_id)
                    .order_by(AgentModelCall.callNo, AgentModelCall.startedAt)
                ).scalars()
            )
