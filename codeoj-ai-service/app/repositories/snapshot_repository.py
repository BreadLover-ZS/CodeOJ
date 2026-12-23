"""agent_context_snapshot：默认关闭；开启时仅存白名单字段，≤64 KiB，保留 7 天。"""

from __future__ import annotations

import json
import uuid
from datetime import timedelta

from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.models.db import AgentContextSnapshot

MAX_SNAPSHOT_BYTES = 64 * 1024
ALLOWED_KINDS = {"TUTORING_CONTEXT", "SESSION_CONTEXT", "RETRIEVAL", "FINAL_PROMPT"}


class SnapshotRepository:
    def __init__(self, session: Session, enabled: bool, retention_days: int = 7):
        self.session = session
        self.enabled = enabled
        self.retention_days = retention_days

    def save(self, *, run_id: str, kind: str, payload: dict) -> str | None:
        if not self.enabled or kind not in ALLOWED_KINDS:
            return None
        encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > MAX_SNAPSHOT_BYTES:
            return None
        snapshot_id = str(uuid.uuid4())
        now = utcnow()
        self.session.add(
            AgentContextSnapshot(
                id=snapshot_id,
                runId=run_id,
                kind=kind,
                payload=encoded,
                createdAt=now,
                expiresAt=now + timedelta(days=self.retention_days),
            )
        )
        self.session.flush()
        return snapshot_id
