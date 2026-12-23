package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** 与 Python 侧共享的规范化/摘要与内容策略测试向量（9.5 / 2.3.1 第 8 条）。 */
class AiContractVectorsTest {

    private static final Path CONTRACT_DIR = Paths.get("..", "..", "codeoj-ai-service", "tests", "contract");

    private JsonNode read(String file) throws Exception {
        String raw = new String(Files.readAllBytes(CONTRACT_DIR.resolve(file)), StandardCharsets.UTF_8);
        return AiJson.mapper().readTree(raw);
    }

    @Test
    void canonicalVectorsMatchFrozenAlgorithm() throws Exception {
        JsonNode root = read("canonical_vectors.json");
        int count = 0;
        for (JsonNode vector : root.get("vectors")) {
            JsonNode result = vector.get("result");
            int hintLevel = result.get("hintLevel").asInt();
            CanonicalResult canonical = AiResultValidator.validate(result, hintLevel);
            String resultJson = AiJson.canonicalResultJson(canonical);
            assertEquals(vector.get("expectedResultJson").asText(), resultJson, vector.get("name").asText());
            JsonNode update = vector.get("sessionUpdate");
            String history = update == null || update.get("historySummary").isNull()
                    ? null : update.get("historySummary").asText();
            assertEquals(vector.get("expectedDigest").asText(), AiJson.digest(canonical, history),
                    vector.get("name").asText());
            String expectedCombined = vector.get("expectedCombinedJson").asText();
            String combined = "{\"result\":" + resultJson + ",\"sessionUpdate\":{\"historySummary\":"
                    + (history == null ? "null" : AiJson.quote(history)) + "}}";
            assertEquals(expectedCombined, combined, vector.get("name").asText());
            count++;
        }
        assertEquals(4, count);
    }

    @Test
    void contentPolicyVectorsMatchPython() throws Exception {
        JsonNode root = read("content_policy_vectors.json");
        int count = 0;
        for (JsonNode vector : root.get("vectors")) {
            List<String> texts = new ArrayList<>();
            for (JsonNode text : vector.get("texts")) { texts.add(text.asText()); }
            List<String> expected = new ArrayList<>();
            for (JsonNode v : vector.get("expectedViolations")) { expected.add(v.asText()); }
            List<String> actual = AiContentPolicy.violations(vector.get("hintLevel").asInt(), texts);
            assertEquals(new HashSet<>(expected), new HashSet<>(actual), vector.get("name").asText());
            assertEquals(vector.get("expectedAllowed").asBoolean(), actual.isEmpty(), vector.get("name").asText());
            count++;
        }
        assertEquals(14, count);
    }

    @Test
    void validationRejectsHintLevelAndDegradedCitations() {
        Map<String, Object> result = validResult();
        result.put("hintLevel", 2);
        JsonNode node = AiJson.mapper().valueToTree(result);
        AiResultValidator.ValidationException level = assertThrows(AiResultValidator.ValidationException.class,
                () -> AiResultValidator.validate(node, 1));
        assertEquals(AiResultValidator.Kind.HINT_LEVEL, level.getKind());

        Map<String, Object> degradedOk = validResult();
        degradedOk.put("retrievalDegraded", true);
        CanonicalResult okResult = AiResultValidator.validate(AiJson.mapper().valueToTree(degradedOk), 1);
        assertTrue(okResult.retrievalDegraded);
        assertTrue(okResult.citations.isEmpty());

        Map<String, Object> degradedWithCitation = validResult();
        degradedWithCitation.put("retrievalDegraded", true);
        Map<String, Object> citation = new LinkedHashMap<>();
        citation.put("documentId", "doc-1");
        citation.put("documentVersion", 1);
        citation.put("chunkId", "11111111-1111-4111-8111-111111111111");
        citation.put("title", "多组输入");
        degradedWithCitation.put("citations", Collections.singletonList(citation));
        AiResultValidator.ValidationException schema = assertThrows(AiResultValidator.ValidationException.class,
                () -> AiResultValidator.validate(AiJson.mapper().valueToTree(degradedWithCitation), 1));
        assertEquals(AiResultValidator.Kind.SCHEMA, schema.getKind());
    }

    private Map<String, Object> validResult() {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("diagnosis", "当前代码只处理了一组输入。");
        result.put("hintLevel", 1);
        result.put("hint", "先确认题目是否包含多组数据。");
        result.put("knowledgePoints", Arrays.asList("多组输入"));
        result.put("citations", Collections.emptyList());
        result.put("followUpQuestion", "");
        result.put("limitations", "未读取隐藏测试数据。");
        result.put("retrievalDegraded", false);
        result.put("templateDegraded", false);
        return result;
    }
}