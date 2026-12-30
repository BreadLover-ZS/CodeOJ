"""服务装配与健康检查、启动自检。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.bootstrap import build_container, verify_database
from app.core.config import Settings
from app.main import create_app


def test_startup_self_check_rejects_missing_secret_and_bad_window(tmp_path):
    settings = Settings(
        _env_file=None,
        ai_inner_auth_secret="",
        model_api_key="",
        database_url_override=f"sqlite:///{tmp_path / 'x.db'}",
    )
    problems = settings.startup_problems()
    assert any("AI_INNER_AUTH_SECRET" in p for p in problems)
    assert any("MODEL_API_KEY" in p for p in problems)
    with pytest.raises(RuntimeError, match="启动自检失败"):
        build_container(settings)
    with pytest.raises(Exception):
        Settings(model_context_window=4096)


def test_startup_self_check_allows_local_model_without_key(tmp_path):
    settings = Settings(
        ai_inner_auth_secret="secret",
        model_base_url="http://127.0.0.1:11434/v1",
        model_api_key="",
        database_url_override=f"sqlite:///{tmp_path / 'x.db'}",
    )
    assert settings.startup_problems() == []


def test_startup_database_check_rejects_unreachable_database(tmp_path):
    from app.repositories import db as db_module

    settings = Settings(
        ai_inner_auth_secret="secret",
        model_api_key="k",
        database_url_override=f"sqlite:///{tmp_path / 'missing-dir' / 'x.db'}",
    )
    engine = db_module.init_engine(settings.database_url)
    try:
        with pytest.raises(RuntimeError, match="数据库连接失败"):
            verify_database(settings, engine)
    finally:
        db_module.reset_engine()


def test_health_and_ready_endpoints(settings, tmp_path):
    from app.observability.logging import metrics

    # 计数 + 浮点耗时都要能被 /metrics 正常序列化（回归：路由响应类型不能限定为 int）
    metrics.inc("ai_api_probe_total")
    metrics.observe("ai_api_probe_latency_ms", 3.25)
    app = create_app(settings, start_consumer=False)
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}
        ready = client.get("/readyz").json()
        assert ready["status"] in {"ready", "not_ready"}
        assert ready["configProblems"] == []
        response = client.get("/metrics")
        assert response.status_code == 200
        body = response.json()
        assert body["ai_api_probe_total"] >= 1
        assert body["ai_api_probe_latency_ms_avg_ms"] == 3.25
