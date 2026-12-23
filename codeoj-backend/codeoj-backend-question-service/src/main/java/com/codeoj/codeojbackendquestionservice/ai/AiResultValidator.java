package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;

import java.nio.charset.StandardCharsets;
import java.util.*;
import java.util.regex.Pattern;

/** 9.3 结果 Schema、级别与引用结构校验，并产出 9.5 规范化结果。 */
public final class AiResultValidator {

    public enum Kind { SCHEMA, HINT_LEVEL, CONTENT_POLICY }

    public static class ValidationException extends RuntimeException {
        private final Kind kind;
        public ValidationException(Kind kind, String message) { super(message); this.kind = kind; }
        public Kind getKind() { return kind; }
    }

    private static final Pattern UUID_PATTERN = Pattern.compile(
            "^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$");
    private static final int MAX_RESULT_BYTES = 16 * 1024;

    private AiResultValidator() { }

    public static CanonicalResult validate(JsonNode node, int allowedHintLevel) {
        return validate(node, allowedHintLevel, true, true);
    }

    /** 受控重载：仅测试/契约向量在构造非法输出请求体时跳过级别或内容策略拦截。 */
    static CanonicalResult validate(JsonNode node, int allowedHintLevel, boolean enforceLevel, boolean enforcePolicy) {
        if (node == null || !node.isObject()) { throw schema("RESULT_OBJECT_REQUIRED"); }
        CanonicalResult result = new CanonicalResult();

        result.diagnosis = requiredString(node, "diagnosis", 1, 600);
        JsonNode hintLevel = node.get("hintLevel");
        if (hintLevel == null || !hintLevel.isInt()) { throw schema("INVALID_HINT_LEVEL"); }
        result.hintLevel = hintLevel.asInt();
        if (enforceLevel && result.hintLevel != allowedHintLevel) {
            throw new ValidationException(Kind.HINT_LEVEL, "HINT_LEVEL_MISMATCH");
        }
        result.hint = requiredString(node, "hint", 1, 1200);

        JsonNode points = node.get("knowledgePoints");
        if (points == null || !points.isArray()) { throw schema("INVALID_KNOWLEDGE_POINTS"); }
        Set<String> seen = new LinkedHashSet<>();
        for (JsonNode point : points) {
            if (!point.isTextual()) { throw schema("INVALID_KNOWLEDGE_POINT"); }
            String normalized = AiJson.normalize(point.asText());
            if (normalized.length() > 40) { throw schema("KNOWLEDGE_POINT_TOO_LONG"); }
            seen.add(normalized);
        }
        if (seen.size() > 6) { throw schema("TOO_MANY_KNOWLEDGE_POINTS"); }
        result.knowledgePoints = new ArrayList<>(seen);

        JsonNode citations = node.get("citations");
        if (citations == null || !citations.isArray()) { throw schema("INVALID_CITATIONS"); }
        if (citations.size() > 4) { throw schema("TOO_MANY_CITATIONS"); }
        for (JsonNode citation : citations) {
            if (!citation.isObject()) { throw schema("INVALID_CITATION"); }
            CanonicalResult.CanonicalCitation c = new CanonicalResult.CanonicalCitation();
            c.documentId = requiredString(citation, "documentId", 1, 64);
            JsonNode version = citation.get("documentVersion");
            if (version == null || !version.isInt() || version.asInt() < 1) {
                throw schema("INVALID_DOCUMENT_VERSION");
            }
            c.documentVersion = version.asInt();
            JsonNode chunk = citation.get("chunkId");
            if (chunk == null || !chunk.isTextual()) { throw schema("INVALID_CHUNK_ID"); }
            String chunkId = AiJson.normalize(chunk.asText());
            if (!UUID_PATTERN.matcher(chunkId).matches()) { throw schema("INVALID_CHUNK_ID"); }
            c.chunkId = chunkId;
            c.title = requiredString(citation, "title", 1, 200);
            result.citations.add(c);
        }
        result.followUpQuestion = requiredStringAllowEmpty(node, "followUpQuestion", 300);
        result.limitations = requiredString(node, "limitations", 1, 300);

        JsonNode retrievalDegraded = node.get("retrievalDegraded");
        if (retrievalDegraded == null || !retrievalDegraded.isBoolean()) { throw schema("INVALID_RETRIEVAL_DEGRADED"); }
        result.retrievalDegraded = retrievalDegraded.asBoolean();
        JsonNode templateDegraded = node.get("templateDegraded");
        if (templateDegraded == null || !templateDegraded.isBoolean()) { throw schema("INVALID_TEMPLATE_DEGRADED"); }
        result.templateDegraded = templateDegraded.asBoolean();
        if (result.retrievalDegraded && !result.citations.isEmpty()) {
            throw schema("CITATIONS_NOT_ALLOWED_WHEN_DEGRADED");
        }
        result.citations.sort(Comparator.comparing((CanonicalResult.CanonicalCitation c) -> c.documentId)
                .thenComparing(c -> c.chunkId));

        String canonical = AiJson.canonicalResultJson(result);
        if (canonical.getBytes(StandardCharsets.UTF_8).length > MAX_RESULT_BYTES) {
            throw schema("RESULT_TOO_LARGE");
        }
        if (enforcePolicy) {
            List<String> violations = AiContentPolicy.violations(allowedHintLevel,
                    Arrays.asList(result.diagnosis, result.hint, result.followUpQuestion, result.limitations));
            if (!violations.isEmpty()) {
                throw new ValidationException(Kind.CONTENT_POLICY, String.join(",", violations));
            }
        }
        return result;
    }

    private static String requiredString(JsonNode node, String field, int min, int max) {
        String value = requiredStringAllowEmpty(node, field, max);
        if (value.length() < min) { throw schema("FIELD_LENGTH:" + field); }
        return value;
    }

    private static String requiredStringAllowEmpty(JsonNode node, String field, int max) {
        JsonNode value = node.get(field);
        if (value == null || !value.isTextual()) { throw schema("INVALID_FIELD:" + field); }
        String normalized = AiJson.normalize(value.asText());
        if (normalized.length() > max) { throw schema("FIELD_LENGTH:" + field); }
        return normalized;
    }

    private static ValidationException schema(String reason) {
        return new ValidationException(Kind.SCHEMA, reason);
    }
}