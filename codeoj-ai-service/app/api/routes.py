"""FastAPI 内部接口与健康检查（Python 内部 API 不通过 Gateway 对公网暴露）。"""

from __future__ import annotations

from fastapi import APIRouter, Response
from sqlalchemy import text

from app.bootstrap import AppContainer
from app.core.config import Settings
from app.observability.logging import metrics

router = APIRouter()


def _container() -> AppContainer:
    from app.main import container

    if container is None:
        raise RuntimeError("container not initialized")
    return container


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(response: Response) -> dict[str, object]:
    container = _container()
    settings: Settings = container.settings
    problems = settings.startup_problems()
    db_ok = True
    try:
        with container.engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception:
        db_ok = False
    ready = not problems and db_ok
    if not ready:
        response.status_code = 503
    return {
        "status": "ready" if ready else "not_ready",
        "enabled": settings.ai_tutoring_enabled,
        "configProblems": problems,
        "database": db_ok,
    }


@router.get("/metrics")
async def metrics_view() -> dict[str, int | float]:
    return metrics.snapshot()
