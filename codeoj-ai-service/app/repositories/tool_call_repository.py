"""agent_tool_call：只记录参数摘要（SHA-256），不保存原始参数。"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models.db import AgentToolCall


def args_digest(args: object) -> str:
    payload = json.dumps(args, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class ToolCallRepository:
    def __init__(self, session: Session):
        self.session = session

    def next_call_no(self, run_id: str) -> int:
        from sqlalchemy import func, select

        current = self.session.execute(
            select(func.coalesce(func.max(AgentToolCall.callNo), 0)).where(AgentToolCall.runId == run_id)
        ).scalar()
        return int(current or 0) + 1

    def record(
        self,
        *,
        run_id: str,
        call_no: int,
        tool_name: str,
        args: object,
        status: str,
        error_code: str | None,
        latency_ms: int,
        created_at: datetime | None = None,
    ) -> str:
        call_id = str(uuid.uuid4())
        self.session.add(
            AgentToolCall(
                id=call_id,
                runId=run_id,
                callNo=call_no,
                toolName=tool_name,
                argsDigest=args_digest(args),
                status=status,
                errorCode=error_code,
                latencyMs=latency_ms,
                createdAt=created_at or utcnow(),
            )
        )
        self.session.flush()
        return call_id
