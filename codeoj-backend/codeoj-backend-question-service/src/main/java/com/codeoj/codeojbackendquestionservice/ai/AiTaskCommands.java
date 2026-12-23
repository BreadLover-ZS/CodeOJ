package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;
import java.util.*;

/**
 * AI 任务权威状态迁移（8.2）。所有方法在本地事务内完成，事务内不调用模型、MQ 或 HTTP；
 * 统一按 session → task 顺序加锁。
 */
@Service
public class AiTaskCommands {

    public static final String QUEUED = "QUEUED";
    public static final String RUNNING = "RUNNING";
    public static final String RETRY_WAIT = "RETRY_WAIT";
    public static final String SUCCEEDED = "SUCCEEDED";
    public static final String FAILED = "FAILED";

    public static final Set<String> RECOVERABLE_ERRORS = new LinkedHashSet<>(Arrays.asList(
            "AI_MODEL_TIMEOUT", "AI_MODEL_UNAVAILABLE", "AI_MODEL_RATE_LIMITED", "AI_TOOL_TIMEOUT",
            "AI_CONTEXT_UNAVAILABLE", "AI_DEPENDENCY_UNAVAILABLE", "AI_INTERNAL_ERROR"));

    public static final Set<String> PLATFORM_ERROR_CODES = Collections.unmodifiableSet(new LinkedHashSet<>(Arrays.asList(
            "AI_MODEL_TIMEOUT", "AI_MODEL_UNAVAILABLE", "AI_MODEL_RATE_LIMITED", "AI_TOOL_TIMEOUT",
            "AI_CONTEXT_UNAVAILABLE", "AI_DEPENDENCY_UNAVAILABLE", "AI_INTERNAL_ERROR",
            "AI_OUTPUT_INVALID", "AI_BUDGET_EXHAUSTED", "AI_CONTEXT_OVERFLOW")));

    private final AiRepository repository;
    private final AiProperties properties;

    public AiTaskCommands(AiRepository repository, AiProperties properties) {
        this.repository = repository;
        this.properties = properties;
    }

    public static boolean isTerminal(String status) {
        return SUCCEEDED.equals(status) || FAILED.equals(status);
    }

    public static String dispatchPayload(String taskId, String eventId, int generation, LocalDateTime now) {
        Map<String, Object> payload = new LinkedHashMap<>();
        payload.put("protocolVersion", 1);
        payload.put("eventType", "AI_TASK_DISPATCH");
        payload.put("taskId", taskId);
        payload.put("eventId", eventId);
        payload.put("dispatchGeneration", generation);
        payload.put("traceId", eventId);
        payload.put("publishedAt", AiJson.iso(now));
        try {
            return AiJson.mapper().writeValueAsString(payload);
        } catch (Exception impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    @Transactional(rollbackFor = Exception.class)
    public Map<String, Object> claim(String taskId, String eventId, int dispatchGeneration, String traceId) {
        AiRecords.Task peek = repository.findTask(taskId, false);
        if (peek == null) { throw AiApiException.notFound(); }
        AiRecords.Session session = repository.findSession(peek.getSessionId(), true);
        AiRecords.Task task = repository.findTask(taskId, true);
        if (session == null || task == null) { throw AiApiException.notFound(); }
        if (isTerminal(task.getExecutionStatus())) { return claimedFalse("TERMINAL"); }
        if (!eventId.equals(task.getDispatchEventId()) || dispatchGeneration != task.getDispatchGeneration()) {
            return claimedFalse("STALE_EVENT");
        }
        LocalDateTime now = repository.now();
        if (RETRY_WAIT.equals(task.getExecutionStatus())) { return claimedFalse("NOT_DUE"); }
        if (RUNNING.equals(task.getExecutionStatus())) { return claimedFalse("ACTIVE_RUN"); }
        if (!QUEUED.equals(task.getExecutionStatus())) { return claimedFalse("STALE_EVENT"); }
        if (now.isBefore(task.getNextRunAt())) { return claimedFalse("NOT_DUE"); }
        if (task.getAttempts() >= task.getMaxAttempts()
                || !now.isBefore(task.getRecoveryDeadlineAt())
                || task.getDispatchGeneration() > task.getMaxDispatches()) {
            terminate(task, session, now, "AI_RECOVERY_BUDGET_EXHAUSTED", "RECOVERY_BUDGET_EXHAUSTED");
            return claimedFalse("BUDGET_EXHAUSTED");
        }
        String runId = UUID.randomUUID().toString();
        task.setRunGeneration(task.getRunGeneration() + 1);
        task.setAttempts(task.getAttempts() + 1);
        task.setActiveRunId(runId);
        LocalDateTime deadline = now.plusSeconds(properties.getRunBudgetSeconds() + properties.getWritebackGraceSeconds());
        task.setExecutionDeadlineAt(deadline.isBefore(task.getRecoveryDeadlineAt()) ? deadline : task.getRecoveryDeadlineAt());
        task.setExecutionStatus(RUNNING);
        task.setUpdatedAt(now);
        repository.saveTask(task);
        repository.audit(taskId, "DISPATCH", "claim runGeneration=" + task.getRunGeneration(), task.getStateVersion() - 1,
                task.getStateVersion(), now);

        Map<String, Object> response = new LinkedHashMap<>();
        response.put("claimed", true);
        response.put("runId", runId);
        response.put("runGeneration", task.getRunGeneration());
        response.put("sessionVersion", session.getVersion());
        response.put("allowedHintLevel", task.getAllowedHintLevel());
        response.put("turnNo", task.getTurnNo());
        response.put("intent", task.getIntent());
        response.put("tokenBudget", task.getTokenBudget());
        response.put("executionDeadlineAt", AiJson.iso(task.getExecutionDeadlineAt()));
        response.put("traceId", traceId == null || traceId.isEmpty() ? task.getDispatchEventId() : traceId);
        return response;
    }

    private Map<String, Object> claimedFalse(String reason) {
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("claimed", false);
        response.put("reason", reason);
        return response;
    }

    @Transactional(rollbackFor = Exception.class, noRollbackFor = AiApiException.class)
    public Map<String, Object> complete(String taskId, String runId, int runGeneration, long expectedSessionVersion,
                                        JsonNode resultNode, String historySummary, String resultDigest) {
        AiRecords.Task peek = repository.findTask(taskId, false);
        if (peek == null) { throw AiApiException.notFound(); }
        AiRecords.Session session = repository.findSession(peek.getSessionId(), true);
        AiRecords.Task task = repository.findTask(taskId, true);
        if (session == null || task == null) { throw AiApiException.notFound(); }
        LocalDateTime now = repository.now();

        // 终态幂等重放必须先于执行身份校验：同一 run 同一摘要返回原成功结果
        if (SUCCEEDED.equals(task.getExecutionStatus())) {
            if (runId.equals(task.getActiveRunId()) && runGeneration == task.getRunGeneration()) {
                if (resultDigest.equals(task.getResultDigest())) {
                    AiRecords.Message assistant = repository.findMessageByTaskRole(taskId, "ASSISTANT");
                    Map<String, Object> replayed = new LinkedHashMap<>();
                    replayed.put("status", SUCCEEDED);
                    replayed.put("sessionVersion", session.getVersion());
                    replayed.put("assistantMessageId", assistant == null ? null : assistant.getMessageId());
                    replayed.put("replayed", true);
                    return replayed;
                }
                repository.audit(taskId, "REJECT_RESULT_CONFLICT", "DIFFERENT_DIGEST", task.getStateVersion(),
                        task.getStateVersion(), now);
                throw new AiApiException(409, "AI_RESULT_CONFLICT", "已完成任务收到不同结果");
            }
            throw AiApiException.staleRun();
        }
        if (!RUNNING.equals(task.getExecutionStatus())
                || !runId.equals(task.getActiveRunId())
                || runGeneration != task.getRunGeneration()
                || expectedSessionVersion != session.getVersion()
                || task.getExecutionDeadlineAt() == null
                || !now.isBefore(task.getExecutionDeadlineAt())) {
            repository.audit(taskId, "REJECT_STALE_RESULT", "STALE_OR_EXPIRED_RUN", task.getStateVersion(),
                    task.getStateVersion(), now);
            throw AiApiException.staleRun();
        }

        CanonicalResult canonical;
        try {
            canonical = AiResultValidator.validate(resultNode, task.getAllowedHintLevel());
        } catch (AiResultValidator.ValidationException invalid) {
            repository.audit(taskId, "REJECT_RESULT_INVALID", invalid.getMessage(), task.getStateVersion(),
                    task.getStateVersion(), now);
            if (invalid.getKind() == AiResultValidator.Kind.HINT_LEVEL) {
                throw new AiApiException(409, "AI_HINT_LEVEL_VIOLATION", "提示级别不符合任务允许级别", invalid.getMessage());
            }
            if (invalid.getKind() == AiResultValidator.Kind.CONTENT_POLICY) {
                throw new AiApiException(409, "AI_CONTENT_POLICY", "内容不符合提示策略", invalid.getMessage());
            }
            throw new AiApiException(400, "AI_RESULT_INVALID", "结果结构不合法", invalid.getMessage());
        }
        String normalizedHistory = historySummary == null ? null : AiJson.normalize(historySummary);
        if (normalizedHistory != null && normalizedHistory.length() > 4000) {
            throw new AiApiException(400, "AI_RESULT_INVALID", "历史摘要过长", "HISTORY_SUMMARY_TOO_LONG");
        }
        String recomputed = AiJson.digest(canonical, normalizedHistory);
        if (!recomputed.equals(resultDigest)) {
            repository.audit(taskId, "REJECT_DIGEST_MISMATCH", "DIGEST_MISMATCH", task.getStateVersion(),
                    task.getStateVersion(), now);
            throw new AiApiException(400, "AI_DIGEST_MISMATCH", "结果摘要不一致");
        }

        String canonicalResultJson = AiJson.canonicalResultJson(canonical);
        task.setResultPayload(canonicalResultJson);
        task.setResultDigest(recomputed);
        task.setExecutionStatus(SUCCEEDED);
        task.setLastError(null);
        task.setUpdatedAt(now);
        repository.saveTask(task);

        AiRecords.Message assistant = new AiRecords.Message();
        assistant.setMessageId(UUID.randomUUID().toString());
        assistant.setSessionId(session.getSessionId());
        assistant.setTaskId(taskId);
        assistant.setRole("ASSISTANT");
        assistant.setSequenceNo(repository.nextSequenceNo(session.getSessionId()));
        assistant.setResultPayload(canonicalResultJson);
        assistant.setCreatedAt(now);
        repository.insertMessage(assistant);

        if (normalizedHistory != null) {
            session.setHistorySummary(normalizedHistory);
        }
        if (canonical.hintLevel > session.getCurrentHintLevel()) {
            session.setCurrentHintLevel(Math.min(3, canonical.hintLevel));
        }
        session.setActiveTaskId(null);
        session.setVersion(session.getVersion() + 1);
        session.setUpdatedAt(now);
        repository.updateSession(session);
        repository.audit(taskId, "TERMINAL", "SUCCEEDED", task.getStateVersion() - 1, task.getStateVersion(), now);

        Map<String, Object> response = new LinkedHashMap<>();
        response.put("status", SUCCEEDED);
        response.put("sessionVersion", session.getVersion());
        response.put("assistantMessageId", assistant.getMessageId());
        response.put("replayed", false);
        return response;
    }

    @Transactional(rollbackFor = Exception.class, noRollbackFor = AiApiException.class)
    public Map<String, Object> fail(String taskId, String runId, int runGeneration, String errorCode) {
        if (errorCode == null || !PLATFORM_ERROR_CODES.contains(errorCode)) {
            throw AiApiException.params("INVALID_ERROR_CODE");
        }
        AiRecords.Task peek = repository.findTask(taskId, false);
        if (peek == null) { throw AiApiException.notFound(); }
        AiRecords.Session session = repository.findSession(peek.getSessionId(), true);
        AiRecords.Task task = repository.findTask(taskId, true);
        if (session == null || task == null) { throw AiApiException.notFound(); }
        LocalDateTime now = repository.now();

        if ((RETRY_WAIT.equals(task.getExecutionStatus()) || FAILED.equals(task.getExecutionStatus()))
                && runId.equals(task.getActiveRunId()) && runGeneration == task.getRunGeneration()
                && errorCode.equals(task.getLastError())) {
            Map<String, Object> replayed = new LinkedHashMap<>();
            replayed.put("status", task.getExecutionStatus());
            if (RETRY_WAIT.equals(task.getExecutionStatus())) {
                replayed.put("nextRunAt", AiJson.iso(task.getNextRunAt()));
            }
            replayed.put("replayed", true);
            return replayed;
        }
        if (!RUNNING.equals(task.getExecutionStatus()) || !runId.equals(task.getActiveRunId())
                || runGeneration != task.getRunGeneration()) {
            repository.audit(taskId, "REJECT_STALE_RESULT", "STALE_FAIL_WRITEBACK", task.getStateVersion(),
                    task.getStateVersion(), now);
            throw AiApiException.staleRun();
        }
        task.setLastError(errorCode);
        boolean recoverable = RECOVERABLE_ERRORS.contains(errorCode);
        boolean budgetSufficient = task.getAttempts() < task.getMaxAttempts()
                && task.getDispatchGeneration() < task.getMaxDispatches()
                && now.isBefore(task.getRecoveryDeadlineAt());
        if (recoverable && budgetSufficient) {
            task.setExecutionStatus(RETRY_WAIT);
            long backoff = Math.min(properties.getRetryMaxSeconds(),
                    properties.getRetryBaseSeconds() * (1L << Math.min(10, Math.max(0, task.getAttempts() - 1))));
            task.setNextRunAt(now.plusSeconds(backoff));
            task.setExecutionDeadlineAt(null);
            task.setUpdatedAt(now);
            repository.saveTask(task);
            repository.audit(taskId, "RETRY_WAIT", errorCode, task.getStateVersion() - 1, task.getStateVersion(), now);
            Map<String, Object> response = new LinkedHashMap<>();
            response.put("status", RETRY_WAIT);
            response.put("nextRunAt", AiJson.iso(task.getNextRunAt()));
            response.put("replayed", false);
            return response;
        }
        task.setExecutionDeadlineAt(null);
        task.setUpdatedAt(now);
        terminate(task, session, now, errorCode, "FAILED");
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("status", FAILED);
        response.put("replayed", false);
        return response;
    }

    @Transactional(rollbackFor = Exception.class)
    public void recover(String taskId) {
        AiRecords.Task peek = repository.findTask(taskId, false);
        if (peek == null) { return; }
        AiRecords.Session session = repository.findSession(peek.getSessionId(), true);
        AiRecords.Task task = repository.findTask(taskId, true);
        if (session == null || task == null || isTerminal(task.getExecutionStatus())) { return; }
        LocalDateTime now = repository.now();
        boolean due = false;
        if (RUNNING.equals(task.getExecutionStatus())) {
            due = task.getExecutionDeadlineAt() != null && !now.isBefore(task.getExecutionDeadlineAt());
            if (due) {
                task.setActiveRunId(null);
                task.setExecutionDeadlineAt(null);
            }
        } else if (QUEUED.equals(task.getExecutionStatus())) {
            due = !now.isBefore(task.getQueuedAt().plusSeconds(properties.getQueuedTimeoutSeconds()));
        } else if (RETRY_WAIT.equals(task.getExecutionStatus())) {
            due = !now.isBefore(task.getNextRunAt());
        }
        if (!due) { return; }
        boolean budgetSufficient = task.getAttempts() < task.getMaxAttempts()
                && task.getDispatchGeneration() < task.getMaxDispatches()
                && now.isBefore(task.getRecoveryDeadlineAt());
        if (!budgetSufficient) {
            task.setUpdatedAt(now);
            terminate(task, session, now, "AI_RECOVERY_BUDGET_EXHAUSTED", "RECOVERY_BUDGET_EXHAUSTED");
            return;
        }
        requeue(task, now);
        repository.audit(taskId, "RECOVER", "REQUEUE generation=" + task.getDispatchGeneration(),
                task.getStateVersion() - 1, task.getStateVersion(), now);
    }

    private void requeue(AiRecords.Task task, LocalDateTime now) {
        task.setExecutionStatus(QUEUED);
        task.setDispatchGeneration(task.getDispatchGeneration() + 1);
        task.setDispatchEventId(UUID.randomUUID().toString());
        task.setActiveRunId(null);
        task.setExecutionDeadlineAt(null);
        task.setQueuedAt(now);
        task.setNextRunAt(now);
        task.setUpdatedAt(now);
        repository.saveTask(task);
        repository.insertOutbox(task.getDispatchEventId(), task.getTaskId(), task.getDispatchGeneration(),
                dispatchPayload(task.getTaskId(), task.getDispatchEventId(), task.getDispatchGeneration(), now), now);
    }

    private void terminate(AiRecords.Task task, AiRecords.Session session, LocalDateTime now, String errorCode, String reason) {
        task.setExecutionStatus(FAILED);
        task.setLastError(errorCode);
        // 保留 activeRunId/runGeneration 以支持相同 run 的 fail 幂等重放；终态不再接受新的执行身份
        task.setExecutionDeadlineAt(null);
        task.setUpdatedAt(now);
        repository.saveTask(task);
        session.setActiveTaskId(null);
        session.setVersion(session.getVersion() + 1);
        session.setUpdatedAt(now);
        repository.updateSession(session);
        repository.audit(task.getTaskId(), "TERMINAL", reason + ":" + errorCode,
                task.getStateVersion() - 1, task.getStateVersion(), now);
    }
}