"""initial codeoj_ai schema (附录 A.2)

Revision ID: 0001_initial
Revises:
Create Date: 2026-12-23
"""

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

TABLES = [
    """
    CREATE TABLE agent_run (
        runId CHAR(36) PRIMARY KEY,
        taskId CHAR(36) NOT NULL,
        runGeneration INT NOT NULL,
        sessionId CHAR(36) NOT NULL,
        graphNode VARCHAR(32) NOT NULL,
        status VARCHAR(16) NOT NULL,
        promptVersion VARCHAR(32) NOT NULL,
        model VARCHAR(64) NOT NULL,
        indexVersion VARCHAR(32) NOT NULL DEFAULT '',
        embeddingModel VARCHAR(64) NOT NULL DEFAULT '',
        allowedHintLevel TINYINT NOT NULL,
        sessionVersion BIGINT NOT NULL,
        retrievalRefs TEXT NULL,
        citationInvalidCount INT NOT NULL DEFAULT 0,
        templateDegraded BOOLEAN NOT NULL DEFAULT FALSE,
        retrievalDegraded BOOLEAN NOT NULL DEFAULT FALSE,
        repairUsed BOOLEAN NOT NULL DEFAULT FALSE,
        errorCode VARCHAR(128) NULL,
        traceId CHAR(36) NOT NULL,
        startedAt DATETIME(6) NOT NULL,
        deadlineAt DATETIME(6) NOT NULL,
        finishedAt DATETIME(6) NULL,
        UNIQUE KEY uk_ai_run_task_generation (taskId, runGeneration),
        INDEX ix_ai_run_task (taskId, startedAt)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE agent_model_call (
        id CHAR(36) PRIMARY KEY,
        runId CHAR(36) NOT NULL,
        taskId CHAR(36) NOT NULL,
        callNo INT NOT NULL,
        purpose VARCHAR(16) NOT NULL,
        model VARCHAR(64) NOT NULL,
        ledgerState VARCHAR(16) NOT NULL,
        estimationMode VARCHAR(16) NOT NULL DEFAULT 'TOKENIZER',
        reservedInputTokens INT NOT NULL,
        reservedOutputTokens INT NOT NULL,
        actualInputTokens INT NULL,
        actualOutputTokens INT NULL,
        settledTokens INT NULL,
        httpStatus INT NULL,
        errorCode VARCHAR(128) NULL,
        schemaValid BOOLEAN NULL,
        latencyMs INT NULL,
        startedAt DATETIME(6) NOT NULL,
        settledAt DATETIME(6) NULL,
        UNIQUE KEY uk_ai_model_call (runId, callNo),
        INDEX ix_ai_model_ledger (taskId, ledgerState)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE agent_tool_call (
        id CHAR(36) PRIMARY KEY,
        runId CHAR(36) NOT NULL,
        callNo INT NOT NULL,
        toolName VARCHAR(64) NOT NULL,
        argsDigest CHAR(64) NOT NULL,
        status VARCHAR(16) NOT NULL,
        errorCode VARCHAR(128) NULL,
        latencyMs INT NOT NULL,
        createdAt DATETIME(6) NOT NULL,
        UNIQUE KEY uk_ai_tool_call (runId, callNo)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE agent_context_snapshot (
        id CHAR(36) PRIMARY KEY,
        runId CHAR(36) NOT NULL,
        kind VARCHAR(32) NOT NULL,
        payload MEDIUMTEXT NOT NULL,
        createdAt DATETIME(6) NOT NULL,
        expiresAt DATETIME(6) NOT NULL,
        UNIQUE KEY uk_ai_snapshot_run_kind (runId, kind),
        INDEX ix_ai_snapshot_expiry (expiresAt)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE knowledge_document (
        documentId VARCHAR(64) PRIMARY KEY,
        title VARCHAR(200) NOT NULL,
        source VARCHAR(500) NOT NULL,
        language VARCHAR(16) NOT NULL,
        tags VARCHAR(500) NOT NULL,
        documentVersion INT NOT NULL,
        contentHash CHAR(64) NOT NULL,
        reviewStatus VARCHAR(16) NOT NULL,
        reviewer VARCHAR(64) NULL,
        effectiveAt DATETIME(6) NULL,
        indexedVersion VARCHAR(32) NOT NULL DEFAULT '',
        createdAt DATETIME(6) NOT NULL,
        updatedAt DATETIME(6) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE knowledge_chunk (
        chunkId CHAR(36) PRIMARY KEY,
        documentId VARCHAR(64) NOT NULL,
        documentVersion INT NOT NULL,
        chunkNo INT NOT NULL,
        content TEXT NOT NULL,
        tokenCount INT NOT NULL,
        contentHash CHAR(64) NOT NULL,
        UNIQUE KEY uk_ai_chunk_doc_version_no (documentId, documentVersion, chunkNo),
        INDEX ix_ai_chunk_doc (documentId),
        CONSTRAINT fk_ai_chunk_doc FOREIGN KEY (documentId) REFERENCES knowledge_document(documentId)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE evaluation_case (
        caseId CHAR(36) PRIMARY KEY,
        category VARCHAR(16) NOT NULL,
        questionRef VARCHAR(64) NOT NULL,
        codePayload MEDIUMTEXT NULL,
        judgeInfo VARCHAR(1000) NULL,
        inputPayload TEXT NULL,
        expectedDiagnosis TEXT NOT NULL,
        allowedHintScope VARCHAR(500) NOT NULL,
        expectedDocIds VARCHAR(500) NOT NULL DEFAULT '',
        reviewedBy VARCHAR(64) NOT NULL,
        createdAt DATETIME(6) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
    """
    CREATE TABLE evaluation_result (
        id CHAR(36) PRIMARY KEY,
        caseId CHAR(36) NOT NULL,
        experiment VARCHAR(32) NOT NULL,
        model VARCHAR(64) NOT NULL,
        promptVersion VARCHAR(32) NOT NULL,
        indexVersion VARCHAR(32) NOT NULL DEFAULT '',
        outputPayload MEDIUMTEXT NULL,
        humanGrade VARCHAR(16) NULL,
        autoChecks VARCHAR(1000) NOT NULL,
        tokens INT NULL,
        latencyMs INT NULL,
        templateDegraded BOOLEAN NOT NULL DEFAULT FALSE,
        repairUsed BOOLEAN NOT NULL DEFAULT FALSE,
        createdAt DATETIME(6) NOT NULL,
        UNIQUE KEY uk_ai_eval_case_experiment (caseId, experiment, model, promptVersion, indexVersion),
        CONSTRAINT fk_ai_eval_case FOREIGN KEY (caseId) REFERENCES evaluation_case(caseId)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci
    """,
]

DROP_ORDER = [
    "evaluation_result",
    "evaluation_case",
    "knowledge_chunk",
    "knowledge_document",
    "agent_context_snapshot",
    "agent_tool_call",
    "agent_model_call",
    "agent_run",
]


def upgrade() -> None:
    for statement in TABLES:
        op.execute(statement.strip())


def downgrade() -> None:
    for table in DROP_ORDER:
        op.execute(f"DROP TABLE IF EXISTS {table}")
