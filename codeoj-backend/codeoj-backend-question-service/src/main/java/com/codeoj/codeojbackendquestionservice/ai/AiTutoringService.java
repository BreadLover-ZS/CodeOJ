package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;

import java.time.LocalDateTime;
import java.util.*;

/** 面向前端（9.1）的 AI 辅导业务门面：参数白名单、幂等重试、归属校验与资源查询。 */
@Service
public class AiTutoringService {

    private static final Set<String> FIRST_FIELDS = new HashSet<>(Arrays.asList("submissionId", "requestKey"));
    private static final Set<String> FOLLOW_FIELDS = new HashSet<>(Arrays.asList(
            "content", "intent", "requestKey", "expectedSessionVersion"));
    private static final String REQUEST_KEY_PATTERN = "[A-Za-z0-9._:-]{8,128}";
    private static final String SUBMISSION_PATTERN = "[1-9][0-9]{0,18}";

    private final AiTutoringTransactions transactions;
    private final AiRepository repository;

    public AiTutoringService(AiTutoringTransactions transactions, AiRepository repository) {
        this.transactions = transactions;
        this.repository = repository;
    }

    public AiTutoringTransactions.Outcome createFirst(long userId, String rawBody) {
        ObjectNode body = AiJson.strictObject(rawBody, 8 * 1024, FIRST_FIELDS, FIRST_FIELDS);
        String submissionIdText = AiJson.requireText(body, "submissionId", 1, 19);
        if (!submissionIdText.matches(SUBMISSION_PATTERN)) { throw AiApiException.params("INVALID_SUBMISSION_ID"); }
        long submissionId;
        try { submissionId = Long.parseLong(submissionIdText); }
        catch (NumberFormatException invalid) { throw AiApiException.params("INVALID_SUBMISSION_ID"); }
        String requestKey = AiJson.requireText(body, "requestKey", 8, 128);
        if (!requestKey.matches(REQUEST_KEY_PATTERN)) { throw AiApiException.params("INVALID_REQUEST_KEY"); }
        return retry(() -> transactions.createFirst(userId, submissionId, requestKey));
    }

    public AiTutoringTransactions.Outcome followUp(long userId, String sessionId, String rawBody) {
        ObjectNode body = AiJson.strictObject(rawBody, 16 * 1024, FOLLOW_FIELDS,
                new HashSet<>(Arrays.asList("content", "requestKey", "expectedSessionVersion")));
        String content = AiJson.requireText(body, "content", 1, 2000);
        String requestKey = AiJson.requireText(body, "requestKey", 8, 128);
        if (!requestKey.matches(REQUEST_KEY_PATTERN)) { throw AiApiException.params("INVALID_REQUEST_KEY"); }
        long expectedSessionVersion = AiJson.requireLong(body, "expectedSessionVersion", 1, Long.MAX_VALUE);
        String intent = "EXPLAIN";
        if (body.has("intent") && !body.get("intent").isNull()) {
            JsonNode node = body.get("intent");
            if (!node.isTextual()) { throw AiApiException.params("INVALID_FIELD:intent"); }
            intent = node.asText();
        }
        if (!"EXPLAIN".equals(intent) && !"MORE_HINT".equals(intent)) {
            throw AiApiException.params("INVALID_FIELD:intent");
        }
        final String finalIntent = intent;
        return retry(() -> transactions.followUp(userId, sessionId, content, finalIntent, requestKey, expectedSessionVersion));
    }

    private AiTutoringTransactions.Outcome retry(java.util.function.Supplier<AiTutoringTransactions.Outcome> action) {
        for (int attempt = 0; attempt < 3; attempt++) {
            try {
                return action.get();
            } catch (DuplicateKeyException duplicate) {
                if (attempt == 2) { throw duplicate; }
            }
        }
        throw new IllegalStateException("UNREACHABLE");
    }

    public Map<String, Object> getTask(long userId, String taskId) {
        AiRecords.Task task = repository.findTask(taskId, false);
        if (task == null || task.getUserId() != userId) { throw AiApiException.notFound(); }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("taskId", task.getTaskId());
        body.put("sessionId", task.getSessionId());
        body.put("submissionId", String.valueOf(task.getSubmissionId()));
        body.put("turnNo", task.getTurnNo());
        body.put("intent", task.getIntent());
        body.put("status", task.getExecutionStatus());
        body.put("allowedHintLevel", task.getAllowedHintLevel());
        if (AiTaskCommands.QUEUED.equals(task.getExecutionStatus())) {
            body.put("queuedAt", AiJson.iso(task.getQueuedAt()));
        } else if (AiTaskCommands.SUCCEEDED.equals(task.getExecutionStatus())) {
            body.put("result", parseJson(task.getResultPayload()));
            AiRecords.Message assistant = repository.findMessageByTaskRole(taskId, "ASSISTANT");
            body.put("assistantMessageId", assistant == null ? null : assistant.getMessageId());
        } else if (AiTaskCommands.FAILED.equals(task.getExecutionStatus())) {
            body.put("errorCode", task.getLastError());
            body.put("userMessage", AiErrorMessages.userMessage(task.getLastError()));
        }
        body.put("createdAt", AiJson.iso(task.getCreatedAt()));
        body.put("updatedAt", AiJson.iso(task.getUpdatedAt()));
        return body;
    }

    public Map<String, Object> getSession(long userId, String sessionId, long afterSequenceNo, int limit) {
        if (afterSequenceNo < 0 || limit < 1 || limit > 50) { throw AiApiException.params("INVALID_PAGINATION"); }
        AiRecords.Session session = repository.findSession(sessionId, false);
        if (session == null || session.getUserId() != userId) { throw AiApiException.notFound(); }
        List<AiRepository.MessageView> rows = repository.listMessagesWithTask(sessionId, afterSequenceNo, limit + 1);
        boolean hasMore = rows.size() > limit;
        if (hasMore) { rows = rows.subList(0, limit); }
        List<Map<String, Object>> items = new ArrayList<>();
        long nextAfter = afterSequenceNo;
        for (AiRepository.MessageView row : rows) {
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("sequenceNo", row.sequenceNo);
            item.put("role", row.role);
            item.put("taskId", row.taskId);
            item.put("taskStatus", row.taskStatus);
            item.put("intent", row.intent);
            if ("USER".equals(row.role)) {
                item.put("content", row.userContent);
            } else {
                item.put("result", parseJson(row.resultPayload));
            }
            item.put("createdAt", AiJson.iso(row.createdAt));
            items.add(item);
            nextAfter = row.sequenceNo;
        }
        JsonNode snapshot = parseJson(session.getQuestionSnapshot());
        Map<String, Object> messages = new LinkedHashMap<>();
        messages.put("items", items);
        messages.put("nextAfterSequenceNo", nextAfter);
        messages.put("hasMore", hasMore);

        Map<String, Object> body = new LinkedHashMap<>();
        body.put("sessionId", session.getSessionId());
        body.put("questionId", snapshot == null ? String.valueOf(session.getQuestionId()) : snapshot.path("questionId").asText(String.valueOf(session.getQuestionId())));
        body.put("questionTitle", snapshot == null ? "" : snapshot.path("title").asText(""));
        body.put("submissionId", String.valueOf(session.getSubmissionId()));
        body.put("currentHintLevel", session.getCurrentHintLevel());
        body.put("activeTaskId", session.getActiveTaskId());
        body.put("version", session.getVersion());
        body.put("createdAt", AiJson.iso(session.getCreatedAt()));
        body.put("messages", messages);
        return body;
    }

    public Map<String, Object> listSessions(long userId, int page, int size) {
        if (page < 0 || page > 10000 || size < 1 || size > 50) { throw AiApiException.params("INVALID_PAGINATION"); }
        long total = repository.countSessions(userId);
        int offset = page * size;
        List<Map<String, Object>> items = new ArrayList<>();
        for (AiRecords.Session session : repository.listSessions(userId, offset, size)) {
            JsonNode snapshot = parseJson(session.getQuestionSnapshot());
            Map<String, Object> item = new LinkedHashMap<>();
            item.put("sessionId", session.getSessionId());
            item.put("questionId", snapshot == null ? String.valueOf(session.getQuestionId()) : snapshot.path("questionId").asText(String.valueOf(session.getQuestionId())));
            item.put("questionTitle", snapshot == null ? "" : snapshot.path("title").asText(""));
            item.put("submissionId", String.valueOf(session.getSubmissionId()));
            item.put("currentHintLevel", session.getCurrentHintLevel());
            item.put("activeTaskId", session.getActiveTaskId());
            item.put("lastMessageAt", AiJson.iso(repository.lastMessageAt(session.getSessionId())));
            item.put("updatedAt", AiJson.iso(session.getUpdatedAt()));
            items.add(item);
        }
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("items", items);
        body.put("total", total);
        body.put("hasMore", offset + items.size() < total);
        return body;
    }

    private static JsonNode parseJson(String raw) {
        if (raw == null) { return null; }
        try { return AiJson.mapper().readTree(raw); }
        catch (Exception invalid) { return null; }
    }
}