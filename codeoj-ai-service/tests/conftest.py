from __future__ import annotations

from typing import Any

import pytest

from app.core.config import Settings
from app.core.tokens import TokenCounter
from app.models.db import Base
from app.repositories import db as db_module
from app.repositories.ledger import LedgerRepository


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        ai_tutoring_enabled=True,
        ai_inner_auth_secret="unit-test-ai-secret",
        database_url_override=f"sqlite:///{tmp_path / 'ai-test.db'}",
        model_name="fake-model",
        model_tokenizer="cl100k_base",
        model_api_key="test",
        task_token_budget=60000,
        max_output_tokens=256,
        context_snapshot_enabled=False,
        run_budget_seconds=30.0,
    )


@pytest.fixture()
def engine(settings):
    engine = db_module.init_engine(settings.database_url)
    Base.metadata.create_all(engine)
    yield engine
    db_module.reset_engine()


@pytest.fixture()
def counter(settings) -> TokenCounter:
    return TokenCounter(settings.model_tokenizer, 64)


@pytest.fixture()
def ledger(engine) -> LedgerRepository:
    return LedgerRepository(engine)


class ScriptedModel:
    """Fake Model：按脚本返回响应或抛错，记录每次调用的 purpose/messages。"""

    def __init__(self, model_name: str = "fake-model"):
        self.model_name = model_name
        self.script: list[Any] = []
        self.calls: list[dict[str, Any]] = []

    def push(self, item: Any) -> "ScriptedModel":
        self.script.append(item)
        return self

    async def complete(self, messages, *, max_tokens: int, timeout: float, purpose: str):
        from app.core.model_client import ModelResponse

        self.calls.append({"messages": messages, "max_tokens": max_tokens, "timeout": timeout, "purpose": purpose})
        if not self.script:
            raise AssertionError(f"no scripted model response for {purpose}")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(messages, purpose)
        return ModelResponse(
            content=item,
            model=self.model_name,
            input_tokens=20,
            output_tokens=10,
            usage_present=True,
            http_status=200,
        )
