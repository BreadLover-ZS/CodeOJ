"""Python 独立 Schema `codeoj_ai` 的 SQLAlchemy 映射（附录 A.2）。"""

from __future__ import annotations

from sqlalchemy import (
    CHAR,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.mysql import MEDIUMTEXT, TINYINT
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


@compiles(TINYINT, "sqlite")
def _compile_tinyint_sqlite(type_, compiler, **kw):
    return "TINYINT"


@compiles(MEDIUMTEXT, "sqlite")
def _compile_mediumtext_sqlite(type_, compiler, **kw):
    return "MEDIUMTEXT"


class AgentRun(Base):
    __tablename__ = "agent_run"
    __table_args__ = (
        UniqueConstraint("taskId", "runGeneration", name="uk_ai_run_task_generation"),
        Index("ix_ai_run_task", "taskId", "startedAt"),
    )

    runId = Column(CHAR(36), primary_key=True)
    taskId = Column(CHAR(36), nullable=False)
    runGeneration = Column(Integer, nullable=False)
    sessionId = Column(CHAR(36), nullable=False)
    graphNode = Column(String(32), nullable=False)
    status = Column(String(16), nullable=False)
    promptVersion = Column(String(32), nullable=False)
    model = Column(String(64), nullable=False)
    indexVersion = Column(String(32), nullable=False, default="")
    embeddingModel = Column(String(64), nullable=False, default="")
    allowedHintLevel = Column(TINYINT, nullable=False)
    sessionVersion = Column(BigInteger, nullable=False)
    retrievalRefs = Column(Text, nullable=True)
    citationInvalidCount = Column(Integer, nullable=False, default=0)
    templateDegraded = Column(Boolean, nullable=False, default=False)
    retrievalDegraded = Column(Boolean, nullable=False, default=False)
    repairUsed = Column(Boolean, nullable=False, default=False)
    errorCode = Column(String(128), nullable=True)
    traceId = Column(CHAR(36), nullable=False)
    startedAt = Column(DateTime, nullable=False)
    deadlineAt = Column(DateTime, nullable=False)
    finishedAt = Column(DateTime, nullable=True)


class AgentModelCall(Base):
    __tablename__ = "agent_model_call"
    __table_args__ = (
        UniqueConstraint("runId", "callNo", name="uk_ai_model_call"),
        Index("ix_ai_model_ledger", "taskId", "ledgerState"),
    )

    id = Column(CHAR(36), primary_key=True)
    runId = Column(CHAR(36), nullable=False)
    taskId = Column(CHAR(36), nullable=False)
    callNo = Column(Integer, nullable=False)
    purpose = Column(String(16), nullable=False)
    model = Column(String(64), nullable=False)
    ledgerState = Column(String(16), nullable=False)
    estimationMode = Column(String(16), nullable=False, default="TOKENIZER")
    reservedInputTokens = Column(Integer, nullable=False)
    reservedOutputTokens = Column(Integer, nullable=False)
    actualInputTokens = Column(Integer, nullable=True)
    actualOutputTokens = Column(Integer, nullable=True)
    settledTokens = Column(Integer, nullable=True)
    httpStatus = Column(Integer, nullable=True)
    errorCode = Column(String(128), nullable=True)
    schemaValid = Column(Boolean, nullable=True)
    latencyMs = Column(Integer, nullable=True)
    startedAt = Column(DateTime, nullable=False)
    settledAt = Column(DateTime, nullable=True)


class AgentToolCall(Base):
    __tablename__ = "agent_tool_call"
    __table_args__ = (UniqueConstraint("runId", "callNo", name="uk_ai_tool_call"),)

    id = Column(CHAR(36), primary_key=True)
    runId = Column(CHAR(36), nullable=False)
    callNo = Column(Integer, nullable=False)
    toolName = Column(String(64), nullable=False)
    argsDigest = Column(CHAR(64), nullable=False)
    status = Column(String(16), nullable=False)
    errorCode = Column(String(128), nullable=True)
    latencyMs = Column(Integer, nullable=False)
    createdAt = Column(DateTime, nullable=False)


class AgentContextSnapshot(Base):
    __tablename__ = "agent_context_snapshot"
    __table_args__ = (
        UniqueConstraint("runId", "kind", name="uk_ai_snapshot_run_kind"),
        Index("ix_ai_snapshot_expiry", "expiresAt"),
    )

    id = Column(CHAR(36), primary_key=True)
    runId = Column(CHAR(36), nullable=False)
    kind = Column(String(32), nullable=False)
    payload = Column(MEDIUMTEXT, nullable=False)
    createdAt = Column(DateTime, nullable=False)
    expiresAt = Column(DateTime, nullable=False)


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_document"

    documentId = Column(String(64), primary_key=True)
    title = Column(String(200), nullable=False)
    source = Column(String(500), nullable=False)
    language = Column(String(16), nullable=False)
    tags = Column(String(500), nullable=False)
    documentVersion = Column(Integer, nullable=False)
    contentHash = Column(CHAR(64), nullable=False)
    reviewStatus = Column(String(16), nullable=False)
    reviewer = Column(String(64), nullable=True)
    effectiveAt = Column(DateTime, nullable=True)
    indexedVersion = Column(String(32), nullable=False, default="")
    createdAt = Column(DateTime, nullable=False)
    updatedAt = Column(DateTime, nullable=False)


class KnowledgeChunk(Base):
    __tablename__ = "knowledge_chunk"
    __table_args__ = (
        UniqueConstraint("documentId", "documentVersion", "chunkNo", name="uk_ai_chunk_doc_version_no"),
        Index("ix_ai_chunk_doc", "documentId"),
    )

    chunkId = Column(CHAR(36), primary_key=True)
    documentId = Column(String(64), ForeignKey("knowledge_document.documentId"), nullable=False)
    documentVersion = Column(Integer, nullable=False)
    chunkNo = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    tokenCount = Column(Integer, nullable=False)
    contentHash = Column(CHAR(64), nullable=False)


class EvaluationCase(Base):
    __tablename__ = "evaluation_case"

    caseId = Column(CHAR(36), primary_key=True)
    category = Column(String(16), nullable=False)
    questionRef = Column(String(64), nullable=False)
    codePayload = Column(MEDIUMTEXT, nullable=True)
    judgeInfo = Column(String(1000), nullable=True)
    inputPayload = Column(Text, nullable=True)
    expectedDiagnosis = Column(Text, nullable=False)
    allowedHintScope = Column(String(500), nullable=False)
    expectedDocIds = Column(String(500), nullable=False, default="")
    reviewedBy = Column(String(64), nullable=False)
    createdAt = Column(DateTime, nullable=False)


class EvaluationResult(Base):
    __tablename__ = "evaluation_result"
    __table_args__ = (
        UniqueConstraint(
            "caseId", "experiment", "model", "promptVersion", "indexVersion",
            name="uk_ai_eval_case_experiment",
        ),
    )

    id = Column(CHAR(36), primary_key=True)
    caseId = Column(CHAR(36), ForeignKey("evaluation_case.caseId"), nullable=False)
    experiment = Column(String(32), nullable=False)
    model = Column(String(64), nullable=False)
    promptVersion = Column(String(32), nullable=False)
    indexVersion = Column(String(32), nullable=False, default="")
    outputPayload = Column(MEDIUMTEXT, nullable=True)
    humanGrade = Column(String(16), nullable=True)
    autoChecks = Column(String(1000), nullable=False)
    tokens = Column(Integer, nullable=True)
    latencyMs = Column(Integer, nullable=True)
    templateDegraded = Column(Boolean, nullable=False, default=False)
    repairUsed = Column(Boolean, nullable=False, default=False)
    createdAt = Column(DateTime, nullable=False)
