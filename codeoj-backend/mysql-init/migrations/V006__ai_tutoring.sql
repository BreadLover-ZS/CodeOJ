-- Apply after V005. Expand only: AI tutoring tables never alter existing OJ tables.
-- Critical dates are UTC DATETIME(6), explicitly written from UTC time.

CREATE TABLE ai_tutoring_session (
    sessionId CHAR(36) PRIMARY KEY,
    userId BIGINT NOT NULL,
    questionId BIGINT NOT NULL,
    submissionId BIGINT NOT NULL,
    questionSnapshot MEDIUMTEXT NOT NULL,
    snapshotTakenAt DATETIME(6) NOT NULL,
    activeTaskId CHAR(36) NULL,
    currentHintLevel TINYINT NOT NULL DEFAULT 1,
    historySummary VARCHAR(4000) NULL,
    version BIGINT NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'ACTIVE',
    createdAt DATETIME(6) NOT NULL,
    updatedAt DATETIME(6) NOT NULL,
    UNIQUE KEY uk_ai_session_submission (userId, submissionId),
    INDEX ix_ai_session_user (userId, updatedAt),
    CONSTRAINT fk_ai_session_submission FOREIGN KEY (submissionId) REFERENCES question_submit(id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE ai_tutoring_task (
    taskId CHAR(36) PRIMARY KEY,
    sessionId CHAR(36) NOT NULL,
    userId BIGINT NOT NULL,
    submissionId BIGINT NOT NULL,
    requestKey VARCHAR(128) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    requestHash CHAR(64) NOT NULL,
    turnNo INT NOT NULL,
    intent VARCHAR(16) NOT NULL,
    allowedHintLevel TINYINT NOT NULL,
    executionStatus VARCHAR(32) NOT NULL,
    dispatchGeneration INT NOT NULL,
    dispatchEventId CHAR(36) NOT NULL,
    maxDispatches INT NOT NULL DEFAULT 5,
    queuedAt DATETIME(6) NOT NULL,
    activeRunId CHAR(36) NULL,
    runGeneration INT NOT NULL DEFAULT 0,
    attempts INT NOT NULL DEFAULT 0,
    maxAttempts INT NOT NULL DEFAULT 3,
    executionDeadlineAt DATETIME(6) NULL,
    nextRunAt DATETIME(6) NOT NULL,
    recoveryDeadlineAt DATETIME(6) NOT NULL,
    tokenBudget INT NOT NULL DEFAULT 120000,
    resultPayload MEDIUMTEXT NULL,
    resultDigest CHAR(64) NULL,
    lastError VARCHAR(128) NULL,
    stateVersion BIGINT NOT NULL,
    createdAt DATETIME(6) NOT NULL,
    updatedAt DATETIME(6) NOT NULL,
    UNIQUE KEY uk_ai_task_request (userId, requestKey),
    INDEX ix_ai_task_session (sessionId, turnNo),
    INDEX ix_ai_task_running (executionStatus, executionDeadlineAt),
    INDEX ix_ai_task_due (executionStatus, nextRunAt),
    INDEX ix_ai_task_queued (executionStatus, queuedAt),
    CONSTRAINT fk_ai_task_session FOREIGN KEY (sessionId) REFERENCES ai_tutoring_session(sessionId)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE ai_tutoring_message (
    messageId CHAR(36) PRIMARY KEY,
    sessionId CHAR(36) NOT NULL,
    taskId CHAR(36) NOT NULL,
    role VARCHAR(16) NOT NULL,
    sequenceNo BIGINT NOT NULL,
    userContent VARCHAR(2000) NULL,
    resultPayload MEDIUMTEXT NULL,
    createdAt DATETIME(6) NOT NULL,
    UNIQUE KEY uk_ai_message_task_role (taskId, role),
    UNIQUE KEY uk_ai_message_sequence (sessionId, sequenceNo),
    CONSTRAINT fk_ai_message_session FOREIGN KEY (sessionId) REFERENCES ai_tutoring_session(sessionId)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE ai_task_outbox (
    eventId CHAR(36) PRIMARY KEY,
    taskId CHAR(36) NOT NULL,
    dispatchGeneration INT NOT NULL,
    payload VARCHAR(2000) NOT NULL,
    publishState VARCHAR(16) NOT NULL,
    attempts INT NOT NULL DEFAULT 0,
    nextRetryAt DATETIME(6) NOT NULL,
    lastError VARCHAR(128) NULL,
    createdAt DATETIME(6) NOT NULL,
    UNIQUE KEY uk_ai_outbox_dispatch (taskId, dispatchGeneration),
    INDEX ix_ai_outbox_due (publishState, nextRetryAt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE ai_task_audit (
    id CHAR(36) PRIMARY KEY,
    taskId CHAR(36) NOT NULL,
    action VARCHAR(64) NOT NULL,
    reason VARCHAR(512) NOT NULL,
    beforeVersion BIGINT NOT NULL,
    afterVersion BIGINT NOT NULL,
    createdAt DATETIME(6) NOT NULL,
    INDEX ix_ai_audit_task (taskId, createdAt)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;