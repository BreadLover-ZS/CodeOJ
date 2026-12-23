"""FastAPI 应用入口：启动自检（配置/凭据/模型 Tokenizer/依赖），失败拒绝启动。"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app.api.routes import router
from app.bootstrap import AppContainer, build_container, verify_broker_dependencies, verify_database
from app.consumer.worker import RabbitConsumer, RedisRedeliveryTracker, TaskConsumer
from app.core.config import Settings, get_settings
from app.observability.cleanup import retention_loop
from app.observability.logging import configure_logging

logger = logging.getLogger("codeoj.ai.main")
container: AppContainer | None = None
_rabbit_consumer: RabbitConsumer | None = None


def create_app(settings: Settings | None = None, start_consumer: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        global container, _rabbit_consumer
        settings_ = settings or get_settings()
        configure_logging(settings_.log_level)
        container = build_container(settings_)
        verify_database(settings_, container.engine)
        if start_consumer and settings_.ai_tutoring_enabled:
            await verify_broker_dependencies(settings_)
        logger.info("ai service started", extra={"justification": "startup"})
        cleanup_task = asyncio.create_task(
            retention_loop(container.engine, settings_, settings_.cleanup_interval_seconds)
        )
        if start_consumer and settings_.ai_tutoring_enabled:
            try:
                tracker = RedisRedeliveryTracker(settings_.redis_url, settings_.redelivery_ttl_seconds)
                task_consumer = TaskConsumer(container.runner, tracker, settings_)
                _rabbit_consumer = RabbitConsumer(settings_, task_consumer)
                await _rabbit_consumer.start()
            except Exception:
                logger.exception("consumer startup failed")
                raise
        yield
        cleanup_task.cancel()
        try:
            await cleanup_task
        except (asyncio.CancelledError, Exception):
            pass
        if _rabbit_consumer is not None:
            await _rabbit_consumer.stop()

    app = FastAPI(title="CodeOJ AI Service", version="0.1.0", lifespan=lifespan)
    app.include_router(router)
    return app


app = create_app()
