"""AI 服务配置（17.2）：缺失或明显非法的关键配置在启动自检时拒绝。"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # 功能开关
    ai_tutoring_enabled: bool = False
    app_env: str = "dev"

    # 服务
    service_name: str = "codeoj-ai-service"
    host: str = "0.0.0.0"
    port: int = 8090

    # Java 内部工具地址与 AI 专属凭据（无默认值）
    java_base_url: str = "http://127.0.0.1:8082/api/question"
    ai_inner_auth_secret: str = ""
    java_tool_timeout_seconds: float = 3.0

    # 数据依赖
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = "codeoj_ai"
    mysql_password: str = ""
    mysql_database: str = "codeoj_ai"
    redis_url: str = "redis://127.0.0.1:6379/0"
    rabbitmq_url: str = "amqp://guest:guest@127.0.0.1:5672/"
    mq_exchange: str = "codeoj.ai.task"
    mq_routing_key: str = "ai.task.dispatch"
    mq_queue: str = "codeoj.ai.task.dispatch"
    mq_dlx: str = "codeoj.ai.task.dlx"
    mq_dlq: str = "codeoj.ai.task.dlq"
    mq_dlq_routing_key: str = "ai.task.quarantine"
    mq_protocol_version: int = 1

    # 模型（OpenAI-compatible）
    model_base_url: str = "https://api.deepseek.com/v1"
    model_api_key: str = ""
    model_name: str = "deepseek-chat"
    model_tokenizer: str = "cl100k_base"
    model_context_window: int = 32768
    model_timeout_seconds: float = 20.0
    model_max_retries: int = 1
    model_retry_backoff_seconds: float = 0.5
    tokenizer_margin_tokens: int = 256

    # Agent 预算与门槛
    prompt_version: str = "tutoring-v1"
    run_budget_seconds: float = 60.0
    execution_deadline_seconds: int = 90
    recovery_deadline_minutes: int = 10
    task_token_budget: int = 120000
    max_input_tokens: int = 24000
    max_output_tokens: int = 2048
    code_limit_bytes: int = 32 * 1024
    max_output_repairs: int = 1
    max_tool_calls: int = 6
    max_main_model_calls: int = 3
    max_retrieval_calls: int = 2

    # 11.4 分块预算
    budget_system_tokens: int = 1500
    budget_question_tokens: int = 3500
    budget_code_tokens: int = 12000
    budget_recent_tokens: int = 3000
    budget_summary_tokens: int = 1000
    budget_retrieval_tokens: int = 3000
    recent_message_window: int = 6
    history_summary_max_chars: int = 4000

    # 可靠性
    max_attempts: int = 3
    max_dispatches: int = 5
    queued_timeout_seconds: int = 30
    max_redeliveries: int = 5
    redelivery_ttl_seconds: int = 3600
    worker_concurrency: int = 2
    user_rate_limit_per_hour: int = 10
    backlog_threshold: int = 1000

    # RAG
    embedding_model: str = "bge-m3"
    embedding_dim: int = 1024
    embedding_base_url: str = "http://127.0.0.1:8081/v1"
    embedding_api_key: str = ""
    embedding_timeout_seconds: float = 3.0
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_api_key: str = ""
    qdrant_alias: str = "knowledge_active"
    retrieval_top_k: int = 8
    retrieval_threshold: float = 0.60
    retrieval_max_per_document: int = 2
    retrieval_max_chunks: int = 4
    chunk_target_tokens: int = 500
    chunk_max_tokens: int = 800
    chunk_overlap_tokens: int = 50

    # 观测与保留
    log_level: str = "INFO"
    cleanup_interval_seconds: int = 3600
    context_snapshot_enabled: bool = False
    snapshot_retention_days: int = 7
    run_retention_days: int = 30
    log_retention_days: int = 14
    trace_retention_days: int = 30

    # 测试/离线模式允许注入 sqlite DSN
    database_url_override: str = ""

    @field_validator("model_context_window")
    @classmethod
    def _context_window_min(cls, value: int) -> int:
        if value < 32768:
            raise ValueError("模型上下文窗口必须 ≥32k")
        return value

    @field_validator("run_budget_seconds", "model_timeout_seconds", "java_tool_timeout_seconds")
    @classmethod
    def _positive_seconds(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("超时配置必须为正数")
        return value

    @property
    def database_url(self) -> str:
        if self.database_url_override:
            return self.database_url_override
        return (
            f"mysql+pymysql://{self.mysql_user}:{self.mysql_password}@{self.mysql_host}:{self.mysql_port}"
            f"/{self.mysql_database}?charset=utf8mb4"
        )

    @staticmethod
    def _is_local_url(url: str) -> bool:
        lowered = (url or "").lower()
        return "://localhost" in lowered or "://127.0.0.1" in lowered or "://[::1]" in lowered

    def startup_problems(self) -> list[str]:
        """返回启动自检问题列表；非空即拒绝启动（17.2、17.4）。"""
        problems: list[str] = []
        if not self.ai_inner_auth_secret.strip():
            problems.append("AI_INNER_AUTH_SECRET 未配置")
        if not self.java_base_url.strip():
            problems.append("JAVA_BASE_URL 未配置")
        if not self.model_base_url.strip():
            problems.append("MODEL_BASE_URL 未配置")
        if not self.model_name.strip():
            problems.append("模型名未配置")
        if not self.model_api_key.strip() and not self._is_local_url(self.model_base_url):
            problems.append("MODEL_API_KEY 未配置（非本地模型地址）")
        if not self.model_tokenizer.strip():
            problems.append("模型 Tokenizer 未配置（必须与模型匹配）")
        if self.model_context_window < 32768:
            problems.append("模型上下文窗口必须 ≥32k")
        if self.max_input_tokens <= 0 or self.max_output_tokens <= 0:
            problems.append("模型输入/输出上限必须为正数")
        if self.max_input_tokens > self.model_context_window - self.max_output_tokens:
            problems.append("单次输入上限与输出上限之和超过模型上下文窗口")
        if not self.embedding_base_url.strip():
            problems.append("EMBEDDING_BASE_URL 未配置")
        if not self.embedding_model.strip():
            problems.append("Embedding 模型未配置")
        if self.embedding_dim <= 0:
            problems.append("Embedding 维度必须为正数")
        if not self.qdrant_url.strip():
            problems.append("QDRANT_URL 未配置")
        if not self.java_tool_timeout_seconds > 0:
            problems.append("JAVA_TOOL_TIMEOUT_SECONDS 必须为正数")
        return problems


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


AuthMode = Literal["enabled", "disabled"]
