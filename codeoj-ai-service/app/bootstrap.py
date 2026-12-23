"""服务装配：从 Settings 构建依赖（模型、Java 客户端、账本、检索器、Runner）。"""

from __future__ import annotations

from dataclasses import dataclass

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
