package com.codeoj.codeojbackendquestionservice.ai;

import lombok.Data;

import java.time.LocalDateTime;

/** Java 侧 AI 业务数据（权威表 ai_tutoring_session / ai_tutoring_task）。 */
public final class AiRecords {
    private AiRecords() { }

    @Data
    public static class Session {
        private String sessionId;
        private long userId;
        private long questionId;
        private long submissionId;
        private String questionSnapshot;
        private LocalDateTime snapshotTakenAt;
        private String activeTaskId;
        private int currentHintLevel;
        private String historySummary;
        private long version;
        private String status;
        private LocalDateTime createdAt;
        private LocalDateTime updatedAt;
    }

    @Data
    public static class Task {
        private String taskId;
        private String sessionId;
        private long userId;
        private long submissionId;
        private String requestKey;
        private String requestHash;
        private int turnNo;
        private String intent;
        private int allowedHintLevel;
        private String executionStatus;
        private int dispatchGeneration;
        private String dispatchEventId;
        private int maxDispatches;
        private LocalDateTime queuedAt;
        private String activeRunId;
        private int runGeneration;
        private int attempts;
        private int maxAttempts;
        private LocalDateTime executionDeadlineAt;
        private LocalDateTime nextRunAt;
        private LocalDateTime recoveryDeadlineAt;
        private int tokenBudget;
        private String resultPayload;
        private String resultDigest;
        private String lastError;
        private long stateVersion;
        private LocalDateTime createdAt;
        private LocalDateTime updatedAt;
    }

    @Data
    public static class Message {
        private String messageId;
        private String sessionId;
        private String taskId;
        private String role;
        private long sequenceNo;
        private String userContent;
        private String resultPayload;
        private LocalDateTime createdAt;
    }
}