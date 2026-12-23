"""17.3 数据保留清理：上下文快照 7 天、run/tool/model 运行记录 30 天。"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.engine import Engine

from app.core.config import Settings
from app.core.timeutil import utcnow
from app.models.db import AgentContextSnapshot, AgentModelCall, AgentRun, AgentToolCall

logger = logging.getLogger("codeoj.ai.cleanup")


@dataclass
class CleanupResult:
    snapshots: int
    tool_calls: int
    model_calls: int
    runs: int


@dataclass
class PurgeResult:
    task_id: str
    snapshots: int
    tool_calls: int
    model_calls: int
    runs: int


def purge_task(engine: Engine, task_id: str) -> PurgeResult:
    """17.3 管理删除流程：按 taskId 清理 Python run/tool/model 记录与上下文快照（幂等）。"""
    run_ids = select(AgentRun.runId).where(AgentRun.taskId == task_id)
    with engine.begin() as conn:
        snapshots = conn.execute(
            delete(AgentContextSnapshot).where(AgentContextSnapshot.runId.in_(run_ids))
        ).rowcount or 0
        tool_calls = conn.execute(
            delete(AgentToolCall).where(AgentToolCall.runId.in_(run_ids))
        ).rowcount or 0
        model_calls = conn.execute(
            delete(AgentModelCall).where(AgentModelCall.taskId == task_id)
        ).rowcount or 0
        runs = conn.execute(delete(AgentRun).where(AgentRun.taskId == task_id)).rowcount or 0
    logger.info("admin purge task completed: taskId=%s runs=%s", task_id, runs,
                extra={"justification": "admin_delete"})
    return PurgeResult(task_id, snapshots, tool_calls, model_calls, runs)


def cleanup_expired(engine: Engine, settings: Settings, now: datetime | None = None) -> CleanupResult:
    """按 expiresAt/startedAt/createdAt 删除过期记录；可重复执行（幂等）。"""
    now = now or utcnow()
    snapshot_cutoff = now
    run_cutoff = now - timedelta(days=settings.run_retention_days)
    with engine.begin() as conn:
        snapshots = conn.execute(
            delete(AgentContextSnapshot).where(AgentContextSnapshot.expiresAt < snapshot_cutoff)
        ).rowcount or 0
        tool_calls = conn.execute(
            delete(AgentToolCall).where(AgentToolCall.createdAt < run_cutoff)
        ).rowcount or 0
        model_calls = conn.execute(
            delete(AgentModelCall).where(AgentModelCall.startedAt < run_cutoff)
        ).rowcount or 0
        runs = conn.execute(
            delete(AgentRun).where(AgentRun.startedAt < run_cutoff)
        ).rowcount or 0
    result = CleanupResult(snapshots, tool_calls, model_calls, runs)
    logger.info(
        "retention cleanup completed",
        extra={"justification": "retention"},
        # structured detail kept in message for JSON logs
    )
    return result


async def retention_loop(engine: Engine, settings: Settings, interval_seconds: int) -> None:
    """后台定期清理循环；单次失败只记录日志，不中断循环。"""
    while True:
        try:
            cleanup_expired(engine, settings)
            metrics_inc_cleanup_success()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("retention cleanup failed")
        await asyncio.sleep(max(1, interval_seconds))


def metrics_inc_cleanup_success() -> None:
    from app.observability.logging import metrics

    metrics.inc("ai_retention_cleanup_total")


if __name__ == "__main__":  # 手动执行：python -m app.observability.cleanup [--task-id <id> ...]
    import argparse
    import json as json_module

    from app.repositories import db as db_module

    parser = argparse.ArgumentParser(description="CodeOJ AI 数据保留清理 / 管理删除")
    parser.add_argument(
        "--task-id", action="append", default=[],
        help="按 taskId 管理删除 Python run/账本/快照（可重复传入；Java 侧由 /inner/admin/ai-tutoring 删除）",
    )
    args = parser.parse_args()
    cfg = Settings()
    engine = db_module.init_engine(cfg.database_url)
    if args.task_id:
        outcomes = [purge_task(engine, task_id) for task_id in args.task_id]
        print(json_module.dumps([outcome.__dict__ for outcome in outcomes], ensure_ascii=False))
    else:
        outcome = cleanup_expired(engine, cfg)
        print(outcome)
