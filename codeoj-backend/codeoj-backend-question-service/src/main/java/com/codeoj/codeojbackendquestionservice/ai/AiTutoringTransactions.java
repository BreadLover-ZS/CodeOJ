package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ArrayNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.nio.charset.StandardCharsets;
import java.time.LocalDateTime;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.UUID;

/** AI 门面写事务：准入、幂等、会话/任务/消息/Outbox 同事务落库（7.1/7.2/7.3）。 */
@Service
public class AiTutoringTransactions {

    private final AiRepository repository;
    private final AiProperties properties;
    private final boolean reliableJudgeEnabled;
    private final AiAvailabilityProbe availabilityProbe;

    public AiTutoringTransactions(AiRepository repository, AiProperties properties, boolean reliableJudgeEnabled) {
        this(repository, properties, reliableJudgeEnabled, null);
    }

    @Autowired
    public AiTutoringTransactions(AiRepository repository, AiProperties properties,
                                  @Value("${codeoj.reliable-judge.enabled:false}") boolean reliableJudgeEnabled,
                                  AiAvailabilityProbe availabilityProbe) {
        this.repository = repository;
        this.properties = properties;
        this.reliableJudgeEnabled = reliableJudgeEnabled;
        this.availabilityProbe = availabilityProbe;
    }

    public static class Outcome {
        public int httpStatus;
        public Map<String, Object> body;
    }

    private Outcome outcome(int status, Map<String, Object> body) {
        Outcome o = new Outcome();
        o.httpStatus = status;
        o.body = body;
        return o;
    }

    private Map<String, Object> taskSummary(AiRecords.Task task, AiRecords.Session session) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("taskId", task.getTaskId());
        body.put("sessionId", task.getSessionId());
        body.put("status", task.getExecutionStatus());
        body.put("sessionVersion", session.getVersion());
        body.put("allowedHintLevel", task.getAllowedHintLevel());
        return body;
    }

    private void requireEnabled() {
        if (!properties.isTutoringEnabled() || !reliableJudgeEnabled) {
            throw AiApiException.disabled();
        }
    }

    private void requireServiceAvailable() {
        if (availabilityProbe != null && !availabilityProbe.isAvailable()) {
            throw AiApiException.unavailable();
        }
    }

    private void checkRateAndBacklog(long userId, LocalDateTime now) {
        if (repository.countUserTasksSince(userId, now.minusHours(1)) >= properties.getUserRateLimitPerHour()) {
            throw new AiApiException(429, "AI_RATE_LIMITED", "请求过于频繁，请稍后重试");
        }
        if (repository.countQueuedTasks() > properties.getBacklogThreshold()) {
            throw new AiApiException(429, "AI_BUSY", "当前辅导请求较多，请稍后重试");
        }
    }

    @Transactional(rollbackFor = Exception.class)
    public Outcome createFirst(long userId, long submissionId, String requestKey) {
        String submissionIdText = String.valueOf(submissionId);
        String requestHash = AiJson.requestHashFirst(submissionIdText);
        // 幂等查询优先于一切业务检查（7.2 / 7.4）
        AiRecords.Task prior = repository.findTaskByRequest(userId, requestKey);
        if (prior != null) {
            if (!requestHash.equals(prior.getRequestHash())) {
                throw new AiApiException(409, "AI_REQUEST_KEY_CONFLICT", "请求标识冲突");
            }
            AiRecords.Session priorSession = repository.findSession(prior.getSessionId(), false);
            return outcome(200, taskSummary(prior, priorSession));
        }
        requireEnabled();
        requireServiceAvailable();

        AiRecords.Session session = repository.findSessionBySubmission(userId, submissionId, true);
        LocalDateTime now = repository.now();
        if (session == null) {
            AiRepository.SubmissionRow submission = repository.findOwnedSubmission(userId, submissionId);
            if (submission == null) { throw AiApiException.notFound(); }
            AiRepository.ExecutionRow execution = repository.findExecution(submissionId);
            if (execution == null) {
                throw new AiApiException(409, "AI_SUBMISSION_NOT_ELIGIBLE", "当前提交暂不支持 AI 辅导", "LEGACY_SUBMISSION");
            }
            if (execution.userId != userId) { throw AiApiException.notFound(); }
            if (execution.contestId != null) {
                throw new AiApiException(409, "AI_SUBMISSION_NOT_ELIGIBLE", "赛事提交暂不支持 AI 辅导", "CONTEST_SUBMISSION");
            }
            if ("NEEDS_ATTENTION".equals(execution.executionStatus)) {
                throw new AiApiException(409, "AI_SUBMISSION_NOT_ELIGIBLE", "平台判题异常，暂不支持 AI 辅导", "PLATFORM_FAILED");
            }
            if (!"COMPLETED".equals(execution.executionStatus)) {
                throw new AiApiException(409, "AI_SUBMISSION_NOT_ELIGIBLE", "判题尚未完成，请稍后再试", "NOT_COMPLETED");
            }
            if (submission.questionId <= 0) {
                throw new AiApiException(409, "AI_QUESTION_UNAVAILABLE", "题目不存在或暂不可用");
            }
            AiRepository.QuestionRow question = repository.findQuestion(submission.questionId);
            if (question == null || question.isDelete != 0) {
                throw new AiApiException(409, "AI_QUESTION_UNAVAILABLE", "题目不存在或暂不可用");
            }
            if (submission.code == null || submission.code.getBytes(StandardCharsets.UTF_8).length > properties.getCodeMaxBytes()) {
                throw new AiApiException(400, "AI_CODE_TOO_LONG", "代码过长，暂不支持辅导，请精简后重试");
            }
            String snapshot = buildSnapshot(question);
            if (snapshot.getBytes(StandardCharsets.UTF_8).length > properties.getSnapshotMaxBytes()) {
                throw new AiApiException(409, "AI_QUESTION_UNAVAILABLE", "题目内容过长，暂不可用");
            }
            checkRateAndBacklog(userId, now);

            String sessionId = UUID.randomUUID().toString();
            String taskId = UUID.randomUUID().toString();
            String eventId = UUID.randomUUID().toString();
            AiRecords.Session newSession = new AiRecords.Session();
            newSession.setSessionId(sessionId);
            newSession.setUserId(userId);
            newSession.setQuestionId(question.id);
            newSession.setSubmissionId(submissionId);
            newSession.setQuestionSnapshot(snapshot);
            newSession.setSnapshotTakenAt(now);
            newSession.setActiveTaskId(taskId);
            newSession.setCurrentHintLevel(1);
            newSession.setHistorySummary(null);
            newSession.setVersion(1);
            newSession.setStatus("ACTIVE");
            newSession.setCreatedAt(now);
            newSession.setUpdatedAt(now);
            repository.insertSession(newSession);

            AiRecords.Task task = newTask(taskId, sessionId, userId, submissionId, requestKey, requestHash,
                    1, "FIRST", 1, eventId, now);
            repository.insertTask(task);
            repository.insertOutbox(eventId, taskId, 1, AiTaskCommands.dispatchPayload(taskId, eventId, 1, now), now);
            repository.audit(taskId, "CREATE", "FIRST", 0, 0, now);
            return outcome(202, taskSummary(task, newSession));
        }

        // 原 session 续作（首次失败后的重试，7.5）：无用户消息、EXPLAIN、不升级
        if (session.getActiveTaskId() != null) {
            throw new AiApiException(409, "AI_TASK_ACTIVE", "当前有正在进行的辅导任务，请等待完成", session.getActiveTaskId());
        }
        checkRateAndBacklog(userId, now);
        String taskId = UUID.randomUUID().toString();
        String eventId = UUID.randomUUID().toString();
        int turnNo = repository.maxTurnNo(session.getSessionId()) + 1;
        int allowed = Math.max(1, Math.min(3, session.getCurrentHintLevel()));
        AiRecords.Task task = newTask(taskId, session.getSessionId(), userId, submissionId, requestKey, requestHash,
                turnNo, "EXPLAIN", allowed, eventId, now);
        session.setActiveTaskId(taskId);
        session.setVersion(session.getVersion() + 1);
        session.setUpdatedAt(now);
        repository.updateSession(session);
        repository.insertTask(task);
        repository.insertOutbox(eventId, taskId, 1, AiTaskCommands.dispatchPayload(taskId, eventId, 1, now), now);
        repository.audit(taskId, "CREATE", "CONTINUATION", session.getVersion() - 1, session.getVersion(), now);
        return outcome(202, taskSummary(task, session));
    }

    @Transactional(rollbackFor = Exception.class)
    public Outcome followUp(long userId, String sessionId, String content, String intent,
                            String requestKey, long expectedSessionVersion) {
        String requestHash = AiJson.requestHashFollowUp(sessionId, intent, content);
        AiRecords.Task prior = repository.findTaskByRequest(userId, requestKey);
        if (prior != null) {
            if (!requestHash.equals(prior.getRequestHash())) {
                throw new AiApiException(409, "AI_REQUEST_KEY_CONFLICT", "请求标识冲突");
            }
            AiRecords.Session priorSession = repository.findSession(prior.getSessionId(), false);
            return outcome(200, taskSummary(prior, priorSession));
        }
        requireEnabled();
        requireServiceAvailable();
        AiRecords.Session session = repository.findSession(sessionId, true);
        if (session == null || session.getUserId() != userId) { throw AiApiException.notFound(); }
        if (session.getVersion() != expectedSessionVersion) {
            throw new AiApiException(409, "AI_SESSION_VERSION_CONFLICT", "会话已更新，请刷新后重试");
        }
        if (session.getActiveTaskId() != null) {
            throw new AiApiException(409, "AI_TASK_ACTIVE", "当前有正在进行的辅导任务，请等待完成", session.getActiveTaskId());
        }
        boolean acSession = isAcSubmission(session.getSubmissionId());
        if (acSession && "MORE_HINT".equals(intent)) {
            throw new AiApiException(400, "AI_INTENT_NOT_ALLOWED", "当前会话不支持请求更具体提示");
        }
        int allowed;
        if (acSession) {
            allowed = 1;
        } else if ("MORE_HINT".equals(intent)) {
            allowed = Math.min(3, session.getCurrentHintLevel() + 1);
        } else {
            allowed = session.getCurrentHintLevel();
        }
        LocalDateTime now = repository.now();
        checkRateAndBacklog(userId, now);

        String taskId = UUID.randomUUID().toString();
        String eventId = UUID.randomUUID().toString();
        int turnNo = repository.maxTurnNo(sessionId) + 1;
        AiRecords.Message userMessage = new AiRecords.Message();
        userMessage.setMessageId(UUID.randomUUID().toString());
        userMessage.setSessionId(sessionId);
        userMessage.setTaskId(taskId);
        userMessage.setRole("USER");
        userMessage.setSequenceNo(repository.nextSequenceNo(sessionId));
        userMessage.setUserContent(content);
        userMessage.setCreatedAt(now);
        repository.insertMessage(userMessage);

        AiRecords.Task task = newTask(taskId, sessionId, userId, session.getSubmissionId(), requestKey, requestHash,
                turnNo, intent, allowed, eventId, now);
        session.setActiveTaskId(taskId);
        session.setVersion(session.getVersion() + 1);
        session.setUpdatedAt(now);
        repository.updateSession(session);
        repository.insertTask(task);
        repository.insertOutbox(eventId, taskId, 1, AiTaskCommands.dispatchPayload(taskId, eventId, 1, now), now);
        repository.audit(taskId, "CREATE", "FOLLOW_UP:" + intent, session.getVersion() - 1, session.getVersion(), now);
        return outcome(202, taskSummary(task, session));
    }

    private AiRecords.Task newTask(String taskId, String sessionId, long userId, long submissionId,
                                   String requestKey, String requestHash, int turnNo, String intent,
                                   int allowedHintLevel, String eventId, LocalDateTime now) {
        AiRecords.Task task = new AiRecords.Task();
        task.setTaskId(taskId);
        task.setSessionId(sessionId);
        task.setUserId(userId);
        task.setSubmissionId(submissionId);
        task.setRequestKey(requestKey);
        task.setRequestHash(requestHash);
        task.setTurnNo(turnNo);
        task.setIntent(intent);
        task.setAllowedHintLevel(allowedHintLevel);
        task.setExecutionStatus(AiTaskCommands.QUEUED);
        task.setDispatchGeneration(1);
        task.setDispatchEventId(eventId);
        task.setMaxDispatches(properties.getMaxDispatches());
        task.setQueuedAt(now);
        task.setActiveRunId(null);
        task.setRunGeneration(0);
        task.setAttempts(0);
        task.setMaxAttempts(properties.getMaxAttempts());
        task.setExecutionDeadlineAt(null);
        task.setNextRunAt(now);
        task.setRecoveryDeadlineAt(now.plusSeconds(properties.getRecoveryDeadlineSeconds()));
        task.setTokenBudget(properties.getTokenBudget());
        task.setStateVersion(0);
        task.setCreatedAt(now);
        task.setUpdatedAt(now);
        return task;
    }

    private boolean isAcSubmission(long submissionId) {
        AiRepository.SubmissionRow submission = repository.findSubmission(submissionId);
        if (submission == null || submission.judgeInfo == null) { return false; }
        try {
            JsonNode judge = AiJson.mapper().readTree(submission.judgeInfo);
            JsonNode verdict = judge == null ? null : judge.get("verdict");
            return verdict != null && verdict.isTextual() && "AC".equals(verdict.asText());
        } catch (Exception ignored) {
            return false;
        }
    }

    private String buildSnapshot(AiRepository.QuestionRow question) {
        ObjectNode snapshot = AiJson.mapper().createObjectNode();
        snapshot.put("questionId", String.valueOf(question.id));
        snapshot.put("title", question.title == null ? "" : question.title);
        snapshot.put("content", question.content == null ? "" : question.content);
        ArrayNode tags = snapshot.putArray("tags");
        try {
            if (question.tags != null) {
                JsonNode parsed = AiJson.mapper().readTree(question.tags);
                if (parsed != null && parsed.isArray()) {
                    for (JsonNode tag : parsed) { if (tag.isTextual()) { tags.add(tag.asText()); } }
                }
            }
        } catch (Exception ignored) { /* 保持空标签 */ }
        long timeLimit = 0;
        long memoryLimit = 0;
        try {
            if (question.judgeConfig != null) {
                JsonNode config = AiJson.mapper().readTree(question.judgeConfig);
                if (config != null) {
                    timeLimit = config.path("timeLimit").asLong(0);
                    memoryLimit = config.path("memoryLimit").asLong(0);
                }
            }
        } catch (Exception ignored) { /* 保持 0 */ }
        snapshot.put("timeLimitMs", timeLimit);
        snapshot.put("memoryLimitKb", memoryLimit);
        return snapshot.toString();
    }
}