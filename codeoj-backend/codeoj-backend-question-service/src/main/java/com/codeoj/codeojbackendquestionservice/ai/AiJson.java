package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.text.Normalizer;
import java.time.LocalDateTime;
import java.time.format.DateTimeFormatter;
import java.time.temporal.ChronoUnit;
import java.util.*;

/** 冻结契约共用的 JSON 规范化、摘要与严格请求解析（9.5 / 7.4）。 */
public final class AiJson {

    private static final ObjectMapper MAPPER = new ObjectMapper();
    private static final DateTimeFormatter ISO = DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'");

    private AiJson() { }

    public static ObjectMapper mapper() { return MAPPER; }

    public static String iso(LocalDateTime utc) {
        if (utc == null) { return null; }
        return utc.truncatedTo(ChronoUnit.MILLIS).format(ISO);
    }

    public static String sha256(String value) {
        try {
            byte[] bytes = MessageDigest.getInstance("SHA-256").digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder result = new StringBuilder(64);
            for (byte b : bytes) { result.append(String.format("%02x", b & 0xff)); }
            return result.toString();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    /** Unicode NFC + 去除首尾空白（与 Python str.strip() 近似对齐）。 */
    public static String normalize(String value) {
        if (value == null) { return null; }
        String nfc = Normalizer.normalize(value, Normalizer.Form.NFC);
        int start = 0, end = nfc.length();
        while (start < end && isTrimmable(nfc.charAt(start))) { start++; }
        while (end > start && isTrimmable(nfc.charAt(end - 1))) { end--; }
        return nfc.substring(start, end);
    }

    private static boolean isTrimmable(char c) {
        return Character.isWhitespace(c) || Character.isSpaceChar(c);
    }

    /** 紧凑 JSON 字符串（UTF-8，非 ASCII 不转义，与 Python json.dumps(ensure_ascii=False, separators=(',',':')) 对齐）。 */
    public static String quote(String value) {
        String s = normalize(value);
        StringBuilder out = new StringBuilder(s.length() + 2).append('"');
        for (int i = 0; i < s.length(); i++) {
            char c = s.charAt(i);
            switch (c) {
                case '"': out.append("\\\""); break;
                case '\\': out.append("\\\\"); break;
                case '\b': out.append("\\b"); break;
                case '\f': out.append("\\f"); break;
                case '\n': out.append("\\n"); break;
                case '\r': out.append("\\r"); break;
                case '\t': out.append("\\t"); break;
                default:
                    if (c < 0x20) { out.append(String.format("\\u%04x", (int) c)); }
                    else { out.append(c); }
            }
        }
        return out.append('"').toString();
    }

    public static String requestHashFirst(String submissionId) {
        return sha256("{\"type\":\"FIRST\",\"submissionId\":" + quote(submissionId) + "}");
    }

    public static String requestHashFollowUp(String sessionId, String intent, String content) {
        return sha256("{\"type\":\"FOLLOW_UP\",\"sessionId\":" + quote(sessionId)
                + ",\"intent\":" + quote(intent) + ",\"content\":" + quote(content) + "}");
    }

    public static String canonicalResultJson(CanonicalResult result) {
        StringBuilder out = new StringBuilder();
        out.append("{\"diagnosis\":").append(quote(result.diagnosis));
        out.append(",\"hintLevel\":").append(result.hintLevel);
        out.append(",\"hint\":").append(quote(result.hint));
        out.append(",\"knowledgePoints\":[");
        for (int i = 0; i < result.knowledgePoints.size(); i++) {
            if (i > 0) { out.append(','); }
            out.append(quote(result.knowledgePoints.get(i)));
        }
        out.append("],\"citations\":[");
        for (int i = 0; i < result.citations.size(); i++) {
            if (i > 0) { out.append(','); }
            CanonicalResult.CanonicalCitation c = result.citations.get(i);
            out.append("{\"documentId\":").append(quote(c.documentId))
                    .append(",\"documentVersion\":").append(c.documentVersion)
                    .append(",\"chunkId\":").append(quote(c.chunkId))
                    .append(",\"title\":").append(quote(c.title)).append('}');
        }
        out.append("],\"followUpQuestion\":").append(quote(result.followUpQuestion));
        out.append(",\"limitations\":").append(quote(result.limitations));
        out.append(",\"retrievalDegraded\":").append(result.retrievalDegraded);
        out.append(",\"templateDegraded\":").append(result.templateDegraded);
        out.append('}');
        return out.toString();
    }

    public static String digest(CanonicalResult result, String historySummary) {
        String history = historySummary == null ? "null" : quote(historySummary);
        String combined = "{\"result\":" + canonicalResultJson(result) + ",\"sessionUpdate\":{\"historySummary\":" + history + "}}";
        return sha256(combined);
    }

    /** 严格解析请求 JSON 对象：拒绝未知字段与缺失必填字段，越界直接 400 PARAMS_ERROR。 */
    public static ObjectNode strictObject(String raw, int maxBytes, Set<String> allowed, Set<String> required) {
        if (raw == null || raw.trim().isEmpty()) { throw AiApiException.params("EMPTY_BODY"); }
        if (raw.getBytes(StandardCharsets.UTF_8).length > maxBytes) { throw AiApiException.params("BODY_TOO_LARGE"); }
        JsonNode node;
        try {
            node = MAPPER.readTree(raw);
        } catch (Exception invalid) {
            throw AiApiException.params("INVALID_JSON");
        }
        if (node == null || !node.isObject()) { throw AiApiException.params("OBJECT_REQUIRED"); }
        ObjectNode object = (ObjectNode) node;
        Iterator<String> names = object.fieldNames();
        while (names.hasNext()) {
            String name = names.next();
            if (!allowed.contains(name)) { throw AiApiException.params("UNKNOWN_FIELD:" + name); }
        }
        for (String name : required) {
            if (!object.has(name) || object.get(name).isNull()) { throw AiApiException.params("MISSING_FIELD:" + name); }
        }
        return object;
    }

    public static String requireText(ObjectNode object, String field, int minLen, int maxLen) {
        JsonNode node = object.get(field);
        if (node == null || !node.isTextual()) { throw AiApiException.params("INVALID_FIELD:" + field); }
        String value = node.asText();
        if (value.length() < minLen || value.length() > maxLen) { throw AiApiException.params("FIELD_LENGTH:" + field); }
        return value;
    }

    public static int requireInt(ObjectNode object, String field, int min, int max) {
        JsonNode node = object.get(field);
        if (node == null || !node.isIntegralNumber() || !node.canConvertToInt()) {
            throw AiApiException.params("INVALID_FIELD:" + field);
        }
        int value = node.asInt();
        if (value < min || value > max) { throw AiApiException.params("FIELD_RANGE:" + field); }
        return value;
    }

    public static long requireLong(ObjectNode object, String field, long min, long max) {
        JsonNode node = object.get(field);
        if (node == null || !node.isIntegralNumber() || !node.canConvertToLong()) {
            throw AiApiException.params("INVALID_FIELD:" + field);
        }
        long value = node.asLong();
        if (value < min || value > max) { throw AiApiException.params("FIELD_RANGE:" + field); }
        return value;
    }

    public static boolean requireBoolean(ObjectNode object, String field) {
        JsonNode node = object.get(field);
        if (node == null || !node.isBoolean()) { throw AiApiException.params("INVALID_FIELD:" + field); }
        return node.asBoolean();
    }
}