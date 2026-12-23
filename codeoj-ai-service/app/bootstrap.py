"""服务装配：从 Settings 构建依赖（模型、Java 客户端、账本、检索器、Runner）。"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine

from app.agent.runner import DbRecorder, TutoringRunner
from app.core.config import Settings, get_settings
from app.core.model_client import OpenAIChatClient
from app.core.tokens import TokenCounter
from app.rag.embedder import OpenAIEmbeddingClient
from app.rag.retriever import KnowledgeRetriever
from app.rag.vector_store import QdrantVectorStore
from app.repositories import db as db_module
from app.repositories.ledger import LedgerRepository
from app.tools.java_client import JavaToolClient

REQUIRED_SCHEMA_TABLES = {
    "agent_run",
    "agent_model_call",
    "agent_tool_call",
    "agent_context_snapshot",
    "knowledge_document",
    "knowledge_chunk",
    "evaluation_case",
    "evaluation_result",
}


def verify_database(settings: Settings, engine: Engine) -> None:
    """17.4 启动自检：数据库必须可连接；MySQL 还要求 Alembic 已迁移到 head。"""
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        raise RuntimeError("AI 服务启动自检失败：数据库连接失败") from exc
    if engine.dialect.name != "mysql":
        return
    try:
        with engine.connect() as conn:
            tables = set(inspect(conn).get_table_names())
            missing = sorted(REQUIRED_SCHEMA_TABLES - tables)
            if missing:
                raise RuntimeError(
                    "AI 服务启动自检失败：codeoj_ai 缺少数据表（请先执行 Alembic 迁移）: "
                    + ", ".join(missing)
                )
            version = conn.execute(text("SELECT version_num FROM alembic_version LIMIT 1")).scalar()
            if version != "0001_initial":
                raise RuntimeError(
                    f"AI 服务启动自检失败：Alembic 版本不匹配（期望 0001_initial，实际 {version}）"
                )
    except RuntimeError:
        raise
    except Exception as exc:
        raise RuntimeError("AI 服务启动自检失败：无法确认 Alembic 迁移状态") from exc


async def verify_broker_dependencies(settings: Settings) -> None:
    """17.4 启用消费者时启动自检 Redis/Qdrant（RabbitMQ 由消费者连接失败直接阻断启动）。"""
    import redis.asyncio as aioredis

    client = aioredis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3)
    try:
        await client.ping()
    except Exception as exc:
        raise RuntimeError("AI 服务启动自检失败：Redis 不可用") from exc
    finally:
        await client.aclose()

    from qdrant_client import QdrantClient

    qdrant = QdrantClient(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key or None,
        timeout=3.0,
        check_compatibility=False,
    )
    try:
        qdrant.get_collections()
    except Exception as exc:
        raise RuntimeError("AI 服务启动自检失败：Qdrant 不可用") from exc
    finally:
        qdrant.close()


@dataclass
class AppContainer:
    settings: Settings
    engine: Engine
    counter: TokenCounter
    runner: TutoringRunner


def build_container(settings: Settings | None = None) -> AppContainer:
    settings = settings or get_settings()
    problems = settings.startup_problems()
    if problems:
        raise RuntimeError("AI 服务启动自检失败：" + "；".join(problems))
    counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
    engine = db_module.init_engine(settings.database_url)
    ledger = LedgerRepository(engine)
    java = JavaToolClient(
        settings.java_base_url, settings.ai_inner_auth_secret, settings.java_tool_timeout_seconds
    )
    model = OpenAIChatClient(
        base_url=settings.model_base_url,
        api_key=settings.model_api_key,
        model_name=settings.model_name,
        max_retries=settings.model_max_retries,
        backoff_seconds=settings.model_retry_backoff_seconds,
    )
    store = QdrantVectorStore(settings.qdrant_url, settings.qdrant_api_key)
    embedder = OpenAIEmbeddingClient(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        dimension=settings.embedding_dim,
        timeout=settings.embedding_timeout_seconds,
    )
    retriever = KnowledgeRetriever(
        embedder=embedder,
        store=store,
        alias=settings.qdrant_alias,
        counter=counter,
        top_k=settings.retrieval_top_k,
        threshold=settings.retrieval_threshold,
        max_per_document=settings.retrieval_max_per_document,
        max_chunks=settings.retrieval_max_chunks,
        max_context_tokens=settings.budget_retrieval_tokens,
        timeout_seconds=settings.java_tool_timeout_seconds,
    )
    recorder = DbRecorder(engine, settings)
    runner = TutoringRunner(
        settings=settings,
        java=java,
        model=model,
        counter=counter,
        ledger=ledger,
        retriever=retriever,
        recorder=recorder,
        engine=engine,
    )
    return AppContainer(settings=settings, engine=engine, counter=counter, runner=runner)
