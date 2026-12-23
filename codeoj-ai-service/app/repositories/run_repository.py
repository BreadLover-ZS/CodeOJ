"""agent_run 运行记录仓库。"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.db import AgentRun


class RunRepository:
    def __init__(self, session: Session):
        self.session = session

    def find(self, run_id: str) -> AgentRun | None:
        return self.session.get(AgentRun, run_id)

    def create_if_absent(
        self,
        *,
        run_id: str,
        task_id: str,
        run_generation: int,
        session_id: str,
        prompt_version: str,
        model: str,
        index_version: str,
        embedding_model: str,
        allowed_hint_level: int,
        session_version: int,
        trace_id: str,
        started_at: datetime,
        deadline_at: datetime,
        graph_node: str = "prepare",
    ) -> tuple[AgentRun, bool]:
        existing = self.find(run_id)
        if existing is not None:
            return existing, False
        existing_generation = self.session.execute(
            select(AgentRun).where(
                AgentRun.taskId == task_id, AgentRun.runGeneration == run_generation
            )
        ).scalar_one_or_none()
        if existing_generation is not None:
            return existing_generation, False
        run = AgentRun(
            runId=run_id,
            taskId=task_id,
            runGeneration=run_generation,
            sessionId=session_id or "",
            graphNode=graph_node,
            status="RUNNING",
            promptVersion=prompt_version,
            model=model,
            indexVersion=index_version,
            embeddingModel=embedding_model,
            allowedHintLevel=allowed_hint_level,
            sessionVersion=session_version,
            citationInvalidCount=0,
            templateDegraded=False,
            retrievalDegraded=False,
            repairUsed=False,
            traceId=trace_id,
            startedAt=started_at,
            deadlineAt=deadline_at,
        )
        self.session.add(run)
        self.session.flush()
        return run, True

    def update_node(self, run_id: str, node: str) -> None:
        run = self.find(run_id)
        if run is not None:
            run.graphNode = node

    def set_retrieval_refs(self, run_id: str, refs: list[dict]) -> None:
        run = self.find(run_id)
        if run is not None:
            run.retrievalRefs = json.dumps(refs, ensure_ascii=False, separators=(",", ":"))

    def finish(
        self,
        run_id: str,
        *,
        status: str,
        finished_at: datetime,
        error_code: str | None = None,
        template_degraded: bool | None = None,
        retrieval_degraded: bool | None = None,
        repair_used: bool | None = None,
        citation_invalid_count: int | None = None,
    ) -> None:
        run = self.find(run_id)
        if run is None:
            return
        run.status = status
        run.finishedAt = finished_at
        if error_code is not None:
            run.errorCode = error_code
        if template_degraded is not None:
            run.templateDegraded = template_degraded
        if retrieval_degraded is not None:
            run.retrievalDegraded = retrieval_degraded
        if repair_used is not None:
            run.repairUsed = repair_used
        if citation_invalid_count is not None:
            run.citationInvalidCount = citation_invalid_count
