package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.util.*;

/** Java 提供给 Python 的 9.2 内部接口业务：执行身份校验、最小必要上下文与显式回写。 */
@Service
public class AiInnerService {

    private static final Set<String> CLAIM_FIELDS = new HashSet<>(Arrays.asList("eventId", "dispatchGeneration", "traceId"));
    private static final Set<String> RUN_FIELDS = new HashSet<>(Arrays.asList("taskId", "runId", "runGeneration"));
    private static final Set<String> COMPLETE_FIELDS = new HashSet<>(Arrays.asList(
            "runId", "runGeneration", "expectedSessionVersion", "result", "sessionUpdate", "resultDigest"));
    private static final Set<String> FAIL_FIELDS = new HashSet<>(Arrays.asList("runId", "runGeneration", "errorCode"));
    private static final Set<String> JUDGE_VERDICTS = new HashSet<>(Arrays.asList(
            "AC", "WA", "CE", "RE", "TLE", "MLE", "OUTPUT_LIMIT"));

    private final AiRepository repository;
    private final AiTaskCommands commands;

    public AiInnerService(AiRepository repository, AiTaskCommands commands) {
        this.repository = repository;
        this.commands = commands;
    }

    public Map<String, Object> claim(String taskId, String rawBody) {
        if (taskId == null || taskId.length() > 64 || !taskId.matches("[A-Za-z0-9._:-]+")) {
            throw AiApiException.params("INVALID_TASK_ID");
        }
        ObjectNode body = AiJson.strictObject(rawBody, 4 * 1024, CLAIM_FIELDS, CLAIM_FIELDS);
        String eventId = AiJson.requireText(body, "eventId", 1, 64);
        int dispatchGeneration = AiJson.requireInt(body, "dispatchGeneration", 1, 1000000);
        String traceId = AiJson.requireText(body, "traceId", 1, 64);
        return commands.claim(taskId, eventId, dispatchGeneration, traceId);
    }

    public Map<String, Object> tutoringContext(String rawBody) {
        JsonNode body = AiJson.strictObject(rawBody, 4 * 1024, RUN_FIELDS, RUN_FIELDS);
        String taskId = AiJson.requireText((ObjectNode) body, "taskId", 1, 64);
        String runId = AiJson.requireText((ObjectNode) body, "runId", 1, 64);
        int runGeneration = AiJson.requireInt((ObjectNode) body, "runGeneration", 1, 1000000);
        AiRecords.Task task = requireActiveRun(taskId, runId, runGeneration);
        AiRecords.Session session = repository.findSession(task.getSessionId(), false);
        if (session == null) { throw AiApiException.notFound(); }
        AiRepository.SubmissionRow submission = repository.findSubmission(task.getSubmissionId());
        if (submission == null) {
            throw new AiApiException(409, "AI_STALE_RUN", "提交数据不可用");
        }
        JsonNode snapshot = parse(session.getQuestionSnapshot());

        Map<String, Object> taskBlock = new LinkedHashMap<>();
        taskBlock.put("turnNo", task.getTurnNo());
        taskBlock.put("intent", task.getIntent());
        taskBlock.put("allowedHintLevel", task.getAllowedHintLevel());

        Map<String, Object> questionBlock = new LinkedHashMap<>();
        questionBlock.put("questionId", snapshot == null ? String.valueOf(session.getQuestionId())
                : snapshot.path("questionId").asText(String.valueOf(session.getQuestionId())));
        questionBlock.put("title", snapshot == null ? "" : snapshot.path("title").asText(""));
        questionBlock.put("content", snapshot == null ? "" : snapshot.path("content").asText(""));
        List<String> tags = new ArrayList<>();
        if (snapshot != null && snapshot.path("tags").isArray()) {
            for (JsonNode tag : snapshot.path("tags")) { if (tag.isTextual()) { tags.add(tag.asText()); } }
        }
        questionBlock.put("tags", tags);
        questionBlock.put("timeLimitMs", snapshot == null ? 0 : snapshot.path("timeLimitMs").asLong(0));
        questionBlock.put("memoryLimitKb", snapshot == null ? 0 : snapshot.path("memoryLimitKb").asLong(0));
        questionBlock.put("snapshotTakenAt", AiJson.iso(session.getSnapshotTakenAt()));

        Map<String, Object> submissionBlock = new LinkedHashMap<>();
        submissionBlock.put("submissionId", String.valueOf(submission.id));
        submissionBlock.put("language", submission.language == null ? "java" : submission.language);
        submissionBlock.put("code", submission.code == null ? "" : submission.code);
        submissionBlock.put("submittedAt", AiJson.iso(submission.createTime));

        JsonNode judgeInfo = parse(submission.judgeInfo);
        String verdict = judgeInfo == null ? null : judgeInfo.path("verdict").asText(null);
        if (verdict == null || !JUDGE_VERDICTS.contains(verdict)) { verdict = "RE"; }
        String publicMessage = publicMessage(verdict);
        Map<String, Object> judgeBlock = new LinkedHashMap<>();
        judgeBlock.put("verdict", verdict);
        judgeBlock.put("timeMs", judgeInfo == null || judgeInfo.path("time").isMissingNode()
                || judgeInfo.path("time").isNull() ? null : judgeInfo.path("time").asLong());
        judgeBlock.put("memoryKb", judgeInfo == null || judgeInfo.path("memory").isMissingNode()
                || judgeInfo.path("memory").isNull() ? null : judgeInfo.path("memory").asLong());
        judgeBlock.put("publicMessage", publicMessage);

        Map<String, Object> response = new LinkedHashMap<>();
        response.put("taskId", taskId);
        response.put("task", taskBlock);
        response.put("question", questionBlock);
        response.put("submission", submissionBlock);
        response.put("judge", judgeBlock);
        return response;
    }

    public Map<String, Object> sessionContext(String rawBody) {
        ObjectNode body = AiJson.strictObject(rawBody, 4 * 1024, RUN_FIELDS, RUN_FIELDS);
        String taskId = AiJson.requireText(body, "taskId", 1, 64);
        String runId = AiJson.requireText(body, "runId", 1, 64);
        int runGeneration = AiJson.requireInt(body, "runGeneration", 1, 1000000);
        AiRecords.Task task = requireActiveRun(taskId, runId, runGeneration);
        AiRecords.Session session = repository.findSession(task.getSessionId(), false);
        if (session == null) { throw AiApiException.notFound(); }

        AiRecords.Message userMessage = repository.findMessageByTaskRole(taskId, "USER");
        List<Map<String, Object>> recent = new ArrayList<>();
        for (AiRecords.Message message : repository.recentMessages(session.getSessionId(), taskId, 6)) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("sequenceNo", message.getSequenceNo());
            item.put("role", message.getRole());
            if ("USER".equals(message.getRole())) {
                item.put("content", message.getUserContent());
            } else {
                item.put("result", parse(message.getResultPayload()));
            }
            recent.add(item);
        }
        Map<String, Object> response = new LinkedHashMap<>();
        response.put("sessionId", session.getSessionId());
        response.put("sessionVersion", session.getVersion());
        response.put("currentHintLevel", session.getCurrentHintLevel());
        response.put("allowedHintLevel", task.getAllowedHintLevel());
        response.put("turnNo", task.getTurnNo());
        response.put("intent", task.getIntent());
        response.put("currentUserMessage", userMessage == null ? null : userMessage.getUserContent());
        response.put("historySummary", session.getHistorySummary());
        response.put("recentMessages", recent);
        return response;
    }

    public Map<String, Object> complete(String taskId, String rawBody) {
        if (taskId == null || taskId.length() > 64 || !taskId.matches("[A-Za-z0-9._:-]+")) {
            throw AiApiException.params("INVALID_TASK_ID");
        }
        ObjectNode body = AiJson.strictObject(rawBody, 128 * 1024, COMPLETE_FIELDS, COMPLETE_FIELDS);
        String runId = AiJson.requireText(body, "runId", 1, 64);
        int runGeneration = AiJson.requireInt(body, "runGeneration", 1, 1000000);
        long expectedSessionVersion = AiJson.requireLong(body, "expectedSessionVersion", 1, Long.MAX_VALUE);
        JsonNode result = body.get("result");
        if (result == null || !result.isObject()) { throw AiApiException.params("INVALID_FIELD:result"); }
        JsonNode update = body.get("sessionUpdate");
        if (update == null || !update.isObject()) { throw AiApiException.params("INVALID_FIELD:sessionUpdate"); }
        Iterator<String> updateFields = update.fieldNames();
        while (updateFields.hasNext()) {
            String field = updateFields.next();
            if (!"historySummary".equals(field)) { throw AiApiException.params("UNKNOWN_FIELD:" + field); }
        }
        String historySummary = null;
        if (update.has("historySummary") && !update.get("historySummary").isNull()) {
            if (!update.get("historySummary").isTextual()) { throw AiApiException.params("INVALID_FIELD:historySummary"); }
            historySummary = update.get("historySummary").asText();
            if (historySummary.length() > 4000) { throw AiApiException.params("FIELD_LENGTH:historySummary"); }
        }
        String resultDigest = AiJson.requireText(body, "resultDigest", 64, 64);
        if (!resultDigest.matches("[0-9a-f]{64}")) { throw AiApiException.params("INVALID_FIELD:resultDigest"); }
        return commands.complete(taskId, runId, runGeneration, expectedSessionVersion, result, historySummary, resultDigest);
    }

    public Map<String, Object> fail(String taskId, String rawBody) {
        if (taskId == null || taskId.length() > 64 || !taskId.matches("[A-Za-z0-9._:-]+")) {
            throw AiApiException.params("INVALID_TASK_ID");
        }
        ObjectNode body = AiJson.strictObject(rawBody, 4 * 1024, FAIL_FIELDS, FAIL_FIELDS);
        String runId = AiJson.requireText(body, "runId", 1, 64);
        int runGeneration = AiJson.requireInt(body, "runGeneration", 1, 1000000);
        String errorCode = AiJson.requireText(body, "errorCode", 1, 128);
        if (!errorCode.matches("[A-Z0-9_]{1,128}")) { throw AiApiException.params("INVALID_FIELD:errorCode"); }
        return commands.fail(taskId, runId, runGeneration, errorCode);
    }

    private AiRecords.Task requireActiveRun(String taskId, String runId, int runGeneration) {
        AiRecords.Task task = repository.findTask(taskId, false);
        if (task == null) { throw AiApiException.notFound(); }
        LocalDateTime now = repository.now();
        if (!AiTaskCommands.RUNNING.equals(task.getExecutionStatus())
                || !runId.equals(task.getActiveRunId())
                || runGeneration != task.getRunGeneration()
                || task.getExecutionDeadlineAt() == null
                || !now.isBefore(task.getExecutionDeadlineAt())) {
            throw AiApiException.staleRun();
        }
        return task;
    }

    private static String publicMessage(String verdict) {
        switch (verdict) {
            case "AC": return "Accepted";
            case "WA": return "Wrong Answer";
            case "CE": return "Compile Error";
            case "RE": return "Runtime Error";
            case "TLE": return "Time Limit Exceeded";
            case "MLE": return "Memory Limit Exceeded";
            case "OUTPUT_LIMIT": return "Output Limit Exceeded";
            default: return "Runtime Error";
        }
    }

    private static JsonNode parse(String raw) {
        if (raw == null || raw.isEmpty()) { return null; }
        try { return AiJson.mapper().readTree(raw); }
        catch (Exception ignored) { return null; }
    }
}