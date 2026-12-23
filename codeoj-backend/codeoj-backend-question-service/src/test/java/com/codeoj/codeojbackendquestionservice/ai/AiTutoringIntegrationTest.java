package com.codeoj.codeojbackendquestionservice.ai;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.core.io.ByteArrayResource;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DataSourceTransactionManager;
import org.springframework.jdbc.datasource.DriverManagerDataSource;
import org.springframework.jdbc.datasource.init.ScriptUtils;
import org.springframework.test.context.ContextConfiguration;
import org.springframework.test.context.junit.jupiter.SpringExtension;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.annotation.EnableTransactionManagement;

import javax.sql.DataSource;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.sql.Connection;
import java.time.LocalDateTime;
import java.time.ZoneOffset;
import java.time.temporal.ChronoUnit;
import java.util.*;

import static org.junit.jupiter.api.Assertions.*;

/** Java 侧 AI 状态机/准入/幂等/提示级别/内部接口在 H2(MySQL 模式) + 真实 Spring 事务下的回归。 */
@ExtendWith(SpringExtension.class)
@ContextConfiguration(classes = AiTutoringIntegrationTest.Config.class)
@Timeout(30)
class AiTutoringIntegrationTest {

    @Configuration
    @EnableTransactionManagement
    static class Config {
        @Bean
        static org.springframework.dao.annotation.PersistenceExceptionTranslationPostProcessor repositoryProxies() {
            return new org.springframework.dao.annotation.PersistenceExceptionTranslationPostProcessor();
        }

        @Bean
        DataSource dataSource() {
            return new DriverManagerDataSource("jdbc:h2:mem:ai-tutoring-tests;MODE=MySQL;DB_CLOSE_DELAY=-1;LOCK_TIMEOUT=5000", "sa", "");
        }

        @Bean
        JdbcTemplate jdbcTemplate(DataSource dataSource) { return new JdbcTemplate(dataSource); }

        @Bean
        PlatformTransactionManager transactionManager(DataSource dataSource) { return new DataSourceTransactionManager(dataSource); }

        @Bean
        AiProperties aiProperties() {
            AiProperties properties = new AiProperties();
            properties.setTutoringEnabled(true);
            return properties;
        }

        @Bean
        AiRepository aiRepository(JdbcTemplate jdbc) { return new AiRepository(jdbc); }

        @Bean
        AiTutoringTransactions aiTutoringTransactions(AiRepository repository, AiProperties properties) {
            return new AiTutoringTransactions(repository, properties, true);
        }

        @Bean
        AiTaskCommands aiTaskCommands(AiRepository repository, AiProperties properties) {
            return new AiTaskCommands(repository, properties);
        }

        @Bean
        AiTutoringService aiTutoringService(AiTutoringTransactions transactions, AiRepository repository) {
            return new AiTutoringService(transactions, repository);
        }

        @Bean
        AiInnerService aiInnerService(AiRepository repository, AiTaskCommands commands) {
            return new AiInnerService(repository, commands);
        }

        @Bean
        AiAdminService aiAdminService(JdbcTemplate jdbc) {
            return new AiAdminService(jdbc);
        }
    }

    public static class H2Clock {
        public static LocalDateTime utcTimestamp(int precision) {
            return LocalDateTime.now(ZoneOffset.UTC).truncatedTo(ChronoUnit.MICROS);
        }
    }

    @Autowired DataSource dataSource;
    @Autowired JdbcTemplate jdbc;
    @Autowired AiProperties properties;
    @Autowired AiRepository repository;
    @Autowired AiTutoringTransactions transactions;
    @Autowired AiTaskCommands commands;
    @Autowired AiTutoringService service;
    @Autowired AiInnerService inner;
    @Autowired AiAdminService admin;

    private static final ObjectMapper MAPPER = AiJson.mapper();
    private static final long USER = 10L;
    private static final long OTHER = 11L;
    private static final long QUESTION = 1001L;

    @BeforeEach
    void reset() throws Exception {
        jdbc.execute("DROP ALL OBJECTS");
        jdbc.execute("CREATE ALIAS UTC_TIMESTAMP FOR '" + H2Clock.class.getName() + ".utcTimestamp'");
        jdbc.execute("CREATE TABLE `user`(id BIGINT PRIMARY KEY,userRole VARCHAR(32),isDelete INT DEFAULT 0)");
        jdbc.execute("CREATE TABLE question(id BIGINT PRIMARY KEY,title VARCHAR(200),content MEDIUMTEXT,tags TEXT,"
                + "judgeConfig TEXT,judgeCase TEXT,answer TEXT,submitNum INT DEFAULT 0,acceptedNum INT DEFAULT 0,isDelete INT DEFAULT 0)");
        jdbc.execute("CREATE TABLE question_submit(id BIGINT PRIMARY KEY,language VARCHAR(128),code MEDIUMTEXT,judgeInfo TEXT,"
                + "status INT,questionId BIGINT,userId BIGINT,createTime DATETIME(6),isDelete INT DEFAULT 0)");
        runMigration("V001__reliable_judging.sql");
        runMigration("V006__ai_tutoring.sql");
        jdbc.update("INSERT INTO question(id,title,content,tags,judgeConfig,judgeCase,answer) VALUES(?,?,?,?,?,?,?)",
                QUESTION, "多组输入求和", "给定多组数据，每组求和。\n## 样例\n输入 1 2 输出 3",
                "[\"模拟\",\"输入处理\"]", "{\"timeLimit\":1000,\"memoryLimit\":262144}",
                "[{\"input\":\"hidden-input-1\",\"output\":\"hidden-output-1\"}]", "SECRET_STANDARD_ANSWER");
        jdbc.update("INSERT INTO judge_spec(specHash,payload) VALUES('spec-1','{}')");
        jdbc.update("INSERT INTO `user`(id,userRole) VALUES(?, 'user'),(?, 'user')", USER, OTHER);
        properties.setTutoringEnabled(true);
        properties.setMaxAttempts(3);
        properties.setMaxDispatches(5);
        properties.setUserRateLimitPerHour(10);
        properties.setBacklogThreshold(1000);
    }

    private void runMigration(String name) throws Exception {
        Path path = Paths.get("..", "mysql-init", "migrations", name);
        String sql = new String(Files.readAllBytes(path), StandardCharsets.UTF_8)
                .replace(" CHARACTER SET ascii COLLATE ascii_bin", "")
                .replace(" DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci", "");
        try (Connection connection = dataSource.getConnection()) {
            ScriptUtils.executeSqlScript(connection, new ByteArrayResource(sql.getBytes(StandardCharsets.UTF_8)));
        }
    }

    private void submit(long id, long userId, long questionId, String code, String verdict, String executionStatus,
                        Long contestId, boolean legacy, Long executionUserId) {
        jdbc.update("INSERT INTO question_submit(id,language,code,judgeInfo,status,questionId,userId,createTime,isDelete)"
                        + " VALUES(?,?,?,?,2,?,?,?,0)", id, "java", code,
                "{\"verdict\":\"" + verdict + "\",\"time\":12,\"memory\":3021,\"message\":\"" + verdict + "\"}",
                questionId, userId, repository.now());
        if (legacy) { return; }
        jdbc.update("INSERT INTO submission_execution(submissionId,userId,requestKey,requestHash,judgeSpecHash,executionStatus,"
                        + "dispatchGeneration,dispatchEventId,activeAttempt,nextRunAt,queuedAt,acceptedAt,recoveryDeadlineAt,"
                        + "maxAttempts,maxDispatches,recoveryPolicyVersion,resultVersion,stateVersion,contestId)"
                        + " VALUES(?,?,?,?,?,?,1,?,0,?,?,?,?,3,10,1,0,0,?)",
                id, executionUserId == null ? userId : executionUserId, "submit-" + id, AiJson.sha256("h" + id), "spec-1",
                executionStatus, UUID.randomUUID().toString(), repository.now(), repository.now(), repository.now(),
                repository.now().plusMinutes(10), contestId);
    }

    private void eligible(long id, long userId, String verdict) {
        submit(id, userId, QUESTION, "public class Main { public static void main(String[] args) {} }", verdict, "COMPLETED", null, false, null);
    }

    private String firstBody(long submissionId, String key) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("submissionId", String.valueOf(submissionId));
        body.put("requestKey", key);
        return json(body);
    }

    private String followBody(String content, String intent, String key, long expectedVersion) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("content", content);
        body.put("intent", intent);
        body.put("requestKey", key);
        body.put("expectedSessionVersion", expectedVersion);
        return json(body);
    }

    private static String zeros() {
        char[] chars = new char[64];
        Arrays.fill(chars, '0');
        return new String(chars);
    }

    private String json(Object value) {
        try { return MAPPER.writeValueAsString(value); }
        catch (Exception invalid) { throw new IllegalStateException(invalid); }
    }

    private Map<String, Object> validResult(int hintLevel, String hintText, String historyIgnored) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("diagnosis", "当前代码只处理了一组输入，需要核对多组输入要求。");
        result.put("hintLevel", hintLevel);
        result.put("hint", hintText);
        result.put("knowledgePoints", Arrays.asList("多组输入"));
        result.put("citations", Collections.emptyList());
        result.put("followUpQuestion", "如果输入包含两组数据，当前代码会执行几次累加？");
        result.put("limitations", "未读取隐藏测试数据，以上判断基于公开题目和本人代码。");
        result.put("retrievalDegraded", false);
        result.put("templateDegraded", false);
        return result;
    }

    private String completeBody(String runId, int runGeneration, long expectedSessionVersion,
                                Map<String, Object> result, String historySummary) {
        try {
            Map<String, Object> raw = new LinkedHashMap<>(result);
            raw.putIfAbsent("followUpQuestion", "");
            raw.putIfAbsent("limitations", "未读取隐藏测试数据。");
            raw.putIfAbsent("knowledgePoints", Arrays.asList("多组输入"));
            raw.putIfAbsent("citations", Collections.emptyList());
            raw.putIfAbsent("retrievalDegraded", false);
            raw.putIfAbsent("templateDegraded", false);
            CanonicalResult canonical = AiResultValidator.validate(MAPPER.valueToTree(raw),
                    ((Number) raw.get("hintLevel")).intValue(), false, false);
            String digest = AiJson.digest(canonical, historySummary);
            Map<String, Object> body = new LinkedHashMap<>();
            body.put("runId", runId);
            body.put("runGeneration", runGeneration);
            body.put("expectedSessionVersion", expectedSessionVersion);
            body.put("result", result);
            Map<String, Object> update = new LinkedHashMap<>();
            update.put("historySummary", historySummary);
            body.put("sessionUpdate", update);
            body.put("resultDigest", digest);
            return json(body);
        } catch (Exception invalid) { throw new IllegalStateException(invalid); }
    }

    private Map<String, Object> claimCurrent(String taskId) {
        AiRecords.Task task = repository.findTask(taskId, false);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("eventId", task.getDispatchEventId());
        body.put("dispatchGeneration", task.getDispatchGeneration());
        body.put("traceId", "trace-" + taskId);
        return inner.claim(taskId, json(body));
    }

    private Map<String, Object> claimEvent(String taskId, String eventId, int generation) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("eventId", eventId);
        body.put("dispatchGeneration", generation);
        body.put("traceId", "trace-" + taskId);
        return inner.claim(taskId, json(body));
    }

    private AiRecords.Session session(String sessionId) {
        return repository.findSession(sessionId, false);
    }

    private AiRecords.Task task(String taskId) {
        return repository.findTask(taskId, false);
    }

    private int count(String table) {
        Integer value = jdbc.queryForObject("SELECT COUNT(*) FROM " + table, Integer.class);
        return value == null ? 0 : value;
    }

    // ---------- tests ----------

    @Test
    void firstTaskCreatesBusinessFactsWithoutHiddenDataAndQueriesWork() throws Exception {
        eligible(5001L, USER, "WA");
        AiTutoringTransactions.Outcome outcome = service.createFirst(USER, firstBody(5001L, "tutor-key-0001"));
        assertEquals(202, outcome.httpStatus);
        assertEquals("QUEUED", outcome.body.get("status"));
        assertEquals(1, ((Number) outcome.body.get("sessionVersion")).intValue());
        assertEquals(1, ((Number) outcome.body.get("allowedHintLevel")).intValue());
        String taskId = (String) outcome.body.get("taskId");
        String sessionId = (String) outcome.body.get("sessionId");
        assertEquals(1, count("ai_tutoring_session"));
        assertEquals(1, count("ai_tutoring_task"));
        assertEquals(1, count("ai_task_outbox"));
        assertEquals(0, count("ai_tutoring_message"));

        String snapshot = session(sessionId).getQuestionSnapshot();
        assertTrue(snapshot.contains("多组输入求和"));
        assertFalse(snapshot.contains("hidden-input-1"));
        assertFalse(snapshot.contains("hidden-output-1"));
        assertFalse(snapshot.contains("SECRET_STANDARD_ANSWER"));
        assertFalse(snapshot.contains("judgeCase"));

        Map<String, Object> queued = service.getTask(USER, taskId);
        assertEquals("QUEUED", queued.get("status"));
        assertEquals("FIRST", queued.get("intent"));
        assertNotNull(queued.get("queuedAt"));
        assertEquals("5001", queued.get("submissionId"));
        assertFalse(queued.containsKey("result"));

        Map<String, Object> sessionView = service.getSession(USER, sessionId, 0, 20);
        assertEquals("多组输入求和", sessionView.get("questionTitle"));
        assertEquals(1, ((Number) sessionView.get("version")).intValue());
        assertEquals(0, ((List<?>) ((Map<?, ?>) sessionView.get("messages")).get("items")).size());

        Map<String, Object> claim = claimCurrent(taskId);
        assertEquals(true, claim.get("claimed"));
        Map<String, Object> tutoring = inner.tutoringContext(json(runBody(taskId, claim)));
        String tutoringJson = json(tutoring);
        assertFalse(tutoringJson.contains("hidden-input-1"));
        assertFalse(tutoringJson.contains("SECRET_STANDARD_ANSWER"));
        assertFalse(tutoringJson.contains("contest"));
        assertEquals("WA", ((Map<?, ?>) tutoring.get("judge")).get("verdict"));
        assertEquals("Wrong Answer", ((Map<?, ?>) tutoring.get("judge")).get("publicMessage"));

        long sessionVersion = session(sessionId).getVersion();
        Map<String, Object> completed = inner.complete(taskId, completeBody((String) claim.get("runId"),
                (Integer) claim.get("runGeneration"), sessionVersion,
                validResult(1, "先确认题目是否包含多组数据，再检查读取输入的位置。", null),
                "已提示检查多组输入。"));
        assertEquals("SUCCEEDED", completed.get("status"));
        String assistantMessageId = (String) completed.get("assistantMessageId");
        assertNotNull(assistantMessageId);

        Map<String, Object> done = service.getTask(USER, taskId);
        assertEquals("SUCCEEDED", done.get("status"));
        assertEquals(assistantMessageId, done.get("assistantMessageId"));
        JsonNode result = (JsonNode) done.get("result");
        assertEquals(1, result.get("hintLevel").asInt());
        assertEquals("已提示检查多组输入。", session(sessionId).getHistorySummary());
        assertNull(session(sessionId).getActiveTaskId());

        Map<String, Object> after = service.getSession(USER, sessionId, 0, 20);
        List<?> items = (List<?>) ((Map<?, ?>) after.get("messages")).get("items");
        assertEquals(1, items.size());
        Map<?, ?> item = (Map<?, ?>) items.get(0);
        assertEquals("ASSISTANT", item.get("role"));
        assertEquals("SUCCEEDED", item.get("taskStatus"));
        assertEquals("FIRST", item.get("intent"));
        assertEquals(1, ((Number) item.get("sequenceNo")).intValue());

        Map<String, Object> list = service.listSessions(USER, 0, 20);
        assertEquals(1, ((Number) list.get("total")).intValue());
        Map<?, ?> first = (Map<?, ?>) ((List<?>) list.get("items")).get(0);
        assertEquals(sessionId, first.get("sessionId"));
        assertEquals("多组输入求和", first.get("questionTitle"));
        assertNotNull(first.get("lastMessageAt"));
    }

    private Map<String, Object> runBody(String taskId, Map<String, Object> claim) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("taskId", taskId);
        body.put("runId", claim.get("runId"));
        body.put("runGeneration", claim.get("runGeneration"));
        return body;
    }

    @Test
    void admissionTableRejectsEveryIneligibleCaseWithoutWrites() {
        eligible(5100L, USER, "WA");
        long baseSessionCount = count("ai_tutoring_session");

        // 不存在 / 他人提交：统一 404 + 同一响应体
        AiApiException missing = assertThrows(AiApiException.class, () -> service.createFirst(USER, firstBody(99999L, "key-missing-1")));
        assertEquals(404, missing.getHttpStatus());
        assertEquals("AI_NOT_FOUND", missing.getErrorCode());
        assertEquals("资源不存在", missing.getMessage());
        submit(5101L, OTHER, QUESTION, "class Main {}", "WA", "COMPLETED", null, false, null);
        AiApiException other = assertThrows(AiApiException.class, () -> service.createFirst(USER, firstBody(5101L, "key-other-01")));
        assertEquals(404, other.getHttpStatus());
        assertEquals(missing.getMessage(), other.getMessage());
        assertEquals(missing.getErrorCode(), other.getErrorCode());

        // 判题记录归属不一致也是 404
        submit(5102L, USER, QUESTION, "class Main {}", "WA", "COMPLETED", null, false, OTHER);
        assertEquals("AI_NOT_FOUND", assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5102L, "key-owner-01"))).getErrorCode());

        // 旧版提交（无 sidecar）
        submit(5103L, USER, QUESTION, "class Main {}", "WA", "COMPLETED", null, true, null);
        assertEligibility(5103L, "key-legacy-1", "LEGACY_SUBMISSION");

        // 赛事提交（即使 NEEDS_ATTENTION 也优先返回 CONTEST_SUBMISSION）
        submit(5104L, USER, 0L, "class Main {}", "WA", "NEEDS_ATTENTION", 88L, false, null);
        assertEligibility(5104L, "key-contest-1", "CONTEST_SUBMISSION");

        // 平台失败
        submit(5105L, USER, QUESTION, "class Main {}", "WA", "NEEDS_ATTENTION", null, false, null);
        assertEligibility(5105L, "key-platform-1", "PLATFORM_FAILED");

        // 未完成：QUEUED / RUNNING / RETRY_WAIT
        String[] unfinished = {"QUEUED", "RUNNING", "RETRY_WAIT"};
        int index = 0;
        for (String state : unfinished) {
            long id = 5106L + index;
            submit(id, USER, QUESTION, "class Main {}", "WA", state, null, false, null);
            assertEligibility(id, "key-unfinished-" + index, "NOT_COMPLETED");
            index++;
        }

        // 题目不存在或已删除
        submit(5110L, USER, QUESTION, "class Main {}", "WA", "COMPLETED", null, false, null);
        jdbc.update("UPDATE question SET isDelete=1 WHERE id=?", QUESTION);
        AiApiException unavailable = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5110L, "key-question-1")));
        assertEquals(409, unavailable.getHttpStatus());
        assertEquals("AI_QUESTION_UNAVAILABLE", unavailable.getErrorCode());
        jdbc.update("UPDATE question SET isDelete=0 WHERE id=?", QUESTION);

        // 代码超过 32 KiB
        char[] big = new char[32 * 1024 + 10];
        Arrays.fill(big, 'a');
        submit(5111L, USER, QUESTION, new String(big), "WA", "COMPLETED", null, false, null);
        AiApiException tooLong = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5111L, "key-code-0001")));
        assertEquals(400, tooLong.getHttpStatus());
        assertEquals("AI_CODE_TOO_LONG", tooLong.getErrorCode());

        // 无任何 AI 业务写入
        assertEquals(baseSessionCount, count("ai_tutoring_session"));
        assertEquals(0, count("ai_tutoring_task"));
        assertEquals(0, count("ai_task_outbox"));
    }

    private void assertEligibility(long submissionId, String key, String expectedReason) {
        AiApiException error = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(submissionId, key)));
        assertEquals(409, error.getHttpStatus());
        assertEquals("AI_SUBMISSION_NOT_ELIGIBLE", error.getErrorCode());
        assertEquals(expectedReason, error.getReason());
    }

    @Test
    void acAndOutputLimitAreAllowedAndAcSessionRejectsMoreHint() {
        eligible(5201L, USER, "AC");
        AiTutoringTransactions.Outcome created = service.createFirst(USER, firstBody(5201L, "key-ac-first"));
        assertEquals(202, created.httpStatus);
        assertEquals("FIRST", task((String) created.body.get("taskId")).getIntent());
        assertEquals(1, ((Number) created.body.get("allowedHintLevel")).intValue());
        String taskId = (String) created.body.get("taskId");
        String sessionId = (String) created.body.get("sessionId");

        Map<String, Object> claim = claimCurrent(taskId);
        inner.complete(taskId, completeBody((String) claim.get("runId"), (Integer) claim.get("runGeneration"),
                session(sessionId).getVersion(), validResult(1, "你的解法正确，时间复杂度为 O(n)。", null), null));
        long version = session(sessionId).getVersion();
        int messagesBefore = count("ai_tutoring_message");
        int tasksBefore = count("ai_tutoring_task");

        AiApiException notAllowed = assertThrows(AiApiException.class,
                () -> service.followUp(USER, sessionId, followBody("能再具体一点吗？", "MORE_HINT", "key-ac-hint-1", version)));
        assertEquals(400, notAllowed.getHttpStatus());
        assertEquals("AI_INTENT_NOT_ALLOWED", notAllowed.getErrorCode());
        assertEquals(messagesBefore, count("ai_tutoring_message"));
        assertEquals(tasksBefore, count("ai_tutoring_task"));
        assertEquals(version, session(sessionId).getVersion());

        AiTutoringTransactions.Outcome explain = service.followUp(USER, sessionId,
                followBody("为什么这里不会死循环？", "EXPLAIN", "key-ac-explain", version));
        assertEquals(202, explain.httpStatus);
        assertEquals(1, ((Number) explain.body.get("allowedHintLevel")).intValue());

        // OUTPUT_LIMIT 属于用户 verdict，可正常创建
        eligible(5202L, USER, "OUTPUT_LIMIT");
        AiTutoringTransactions.Outcome outputLimit = service.createFirst(USER, firstBody(5202L, "key-output-1"));
        assertEquals(202, outputLimit.httpStatus);
    }

    @Test
    void idempotencyTakesPriorityOverActiveTaskVersionRateLimitAndSwitch() {
        eligible(5301L, USER, "WA");
        eligible(5302L, USER, "WA");
        AiTutoringTransactions.Outcome first = service.createFirst(USER, firstBody(5301L, "key-idem-0001"));
        assertEquals(202, first.httpStatus);
        // 活跃 task 期间同 key 同内容重放：200 而非 409
        AiTutoringTransactions.Outcome replay = service.createFirst(USER, firstBody(5301L, "key-idem-0001"));
        assertEquals(200, replay.httpStatus);
        assertEquals(first.body.get("taskId"), replay.body.get("taskId"));
        assertEquals(first.body.get("sessionId"), replay.body.get("sessionId"));
        assertEquals(1, count("ai_tutoring_task"));

        // 同 key 不同内容：409
        AiApiException conflict = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5302L, "key-idem-0001")));
        assertEquals(409, conflict.getHttpStatus());
        assertEquals("AI_REQUEST_KEY_CONFLICT", conflict.getErrorCode());

        // 限流：新 key 被 429，同 key 重放仍 200
        properties.setUserRateLimitPerHour(1);
        AiApiException limited = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5302L, "key-rate-0001")));
        assertEquals(429, limited.getHttpStatus());
        assertEquals("AI_RATE_LIMITED", limited.getErrorCode());
        assertEquals(200, service.createFirst(USER, firstBody(5301L, "key-idem-0001")).httpStatus);
        properties.setUserRateLimitPerHour(10);

        // 功能开关关闭：新任务 503，重放仍 200
        properties.setTutoringEnabled(false);
        AiApiException disabled = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5302L, "key-disabled-1")));
        assertEquals(503, disabled.getHttpStatus());
        assertEquals("AI_DISABLED", disabled.getErrorCode());
        assertEquals(200, service.createFirst(USER, firstBody(5301L, "key-idem-0001")).httpStatus);
        properties.setTutoringEnabled(true);

        // 可靠判题未开启依赖
        AiTutoringTransactions noReliable = new AiTutoringTransactions(repository, properties, false);
        assertEquals("AI_DISABLED", assertThrows(AiApiException.class,
                () -> noReliable.createFirst(USER, 5302L, "key-noreliable")).getErrorCode());

        // 全局积压背压
        properties.setBacklogThreshold(0);
        AiApiException busy = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5302L, "key-busy-0001")));
        assertEquals(429, busy.getHttpStatus());
        assertEquals("AI_BUSY", busy.getErrorCode());
        properties.setBacklogThreshold(1000);
    }

    @Test
    void followUpHintLevelProgressionAndFailedDoesNotAdvance() {
        eligible(5401L, USER, "WA");
        AiTutoringTransactions.Outcome first = service.createFirst(USER, firstBody(5401L, "key-progress-1"));
        String sessionId = (String) first.body.get("sessionId");
        String task1 = (String) first.body.get("taskId");
        Map<String, Object> claim1 = claimCurrent(task1);
        inner.complete(task1, completeBody((String) claim1.get("runId"), (Integer) claim1.get("runGeneration"),
                session(sessionId).getVersion(), validResult(1, "先确认是否有多组输入。", null), null));
        assertEquals(1, session(sessionId).getCurrentHintLevel());

        // EXPLAIN 不升级
        List<String> keys = new ArrayList<>(Arrays.asList("key-progress-2", "key-progress-3", "key-progress-4", "key-progress-5", "key-progress-6"));
        AiTutoringTransactions.Outcome explain = service.followUp(USER, sessionId,
                followBody("为什么累加不对？", "EXPLAIN", keys.get(0), session(sessionId).getVersion()));
        assertEquals(202, explain.httpStatus);
        assertEquals(1, ((Number) explain.body.get("allowedHintLevel")).intValue());
        String explainTask = (String) explain.body.get("taskId");
        Map<String, Object> explainClaim = claimCurrent(explainTask);
        // 可恢复失败 → RETRY_WAIT，不推进、不释放；重派发后成功仍不升级
        Map<String, Object> failBody = new LinkedHashMap<>();
        failBody.put("runId", explainClaim.get("runId"));
        failBody.put("runGeneration", explainClaim.get("runGeneration"));
        failBody.put("errorCode", "AI_MODEL_TIMEOUT");
        Map<String, Object> retry = inner.fail(explainTask, json(failBody));
        assertEquals("RETRY_WAIT", retry.get("status"));
        assertEquals(1, session(sessionId).getCurrentHintLevel());
        assertEquals(explainTask, session(sessionId).getActiveTaskId());
        jdbc.update("UPDATE ai_tutoring_task SET nextRunAt=? WHERE taskId=?", repository.now().minusSeconds(1), explainTask);
        commands.recover(explainTask);
        assertEquals("QUEUED", task(explainTask).getExecutionStatus());
        assertEquals(2, task(explainTask).getDispatchGeneration());
        Map<String, Object> claim2 = claimCurrent(explainTask);
        assertEquals(2, ((Number) claim2.get("runGeneration")).intValue());
        inner.complete(explainTask, completeBody((String) claim2.get("runId"), (Integer) claim2.get("runGeneration"),
                session(sessionId).getVersion(), validResult(1, "解释当前提示：每组数据都要重新初始化 sum。", null), null));
        assertEquals(1, session(sessionId).getCurrentHintLevel());

        // MORE_HINT → L2
        AiTutoringTransactions.Outcome more1 = service.followUp(USER, sessionId,
                followBody("能再具体一点吗？", "MORE_HINT", keys.get(1), session(sessionId).getVersion()));
        assertEquals(2, ((Number) more1.body.get("allowedHintLevel")).intValue());
        String t2 = (String) more1.body.get("taskId");
        // 先验证 FAILED 不推进：用不可恢复错误直接失败
        Map<String, Object> c2 = claimCurrent(t2);
        Map<String, Object> failInvalid = new LinkedHashMap<>();
        failInvalid.put("runId", c2.get("runId"));
        failInvalid.put("runGeneration", c2.get("runGeneration"));
        failInvalid.put("errorCode", "AI_OUTPUT_INVALID");
        assertEquals("FAILED", inner.fail(t2, json(failInvalid)).get("status"));
        assertEquals(1, session(sessionId).getCurrentHintLevel());
        assertNull(session(sessionId).getActiveTaskId());
        // 失败后重试：新 key、同意图 MORE_HINT → 按当前级别重新计算仍为 2
        AiTutoringTransactions.Outcome more1Retry = service.followUp(USER, sessionId,
                followBody("能再具体一点吗？", "MORE_HINT", keys.get(2), session(sessionId).getVersion()));
        assertEquals(2, ((Number) more1Retry.body.get("allowedHintLevel")).intValue());
        String t2b = (String) more1Retry.body.get("taskId");
        Map<String, Object> c2b = claimCurrent(t2b);
        inner.complete(t2b, completeBody((String) c2b.get("runId"), (Integer) c2b.get("runGeneration"),
                session(sessionId).getVersion(), validResult(2, "把累加逻辑放进每组数据处理循环。", null), null));
        assertEquals(2, session(sessionId).getCurrentHintLevel());

        // MORE_HINT → L3
        AiTutoringTransactions.Outcome more2 = service.followUp(USER, sessionId,
                followBody("再具体些", "MORE_HINT", keys.get(3), session(sessionId).getVersion()));
        assertEquals(3, ((Number) more2.body.get("allowedHintLevel")).intValue());
        String t3 = (String) more2.body.get("taskId");
        Map<String, Object> c3 = claimCurrent(t3);
        inner.complete(t3, completeBody((String) c3.get("runId"), (Integer) c3.get("runGeneration"),
                session(sessionId).getVersion(), validResult(3, "循环内先重置 sum，再读取每组数据。", null), null));
        assertEquals(3, session(sessionId).getCurrentHintLevel());

        // L3 封顶后继续 MORE_HINT：仍创建，allowed=3
        AiTutoringTransactions.Outcome more3 = service.followUp(USER, sessionId,
                followBody("还是不会", "MORE_HINT", keys.get(4), session(sessionId).getVersion()));
        assertEquals(202, more3.httpStatus);
        assertEquals(3, ((Number) more3.body.get("allowedHintLevel")).intValue());
    }

    @Test
    void activeTaskVersionConflictAndContinuationRules() {
        eligible(5501L, USER, "WA");
        AiTutoringTransactions.Outcome first = service.createFirst(USER, firstBody(5501L, "key-active-001"));
        String sessionId = (String) first.body.get("sessionId");
        String task1 = (String) first.body.get("taskId");
        // 原 session 有活跃 task，再次 POST /tasks（新 key）→ 409 AI_TASK_ACTIVE
        AiApiException active = assertThrows(AiApiException.class,
                () -> service.createFirst(USER, firstBody(5501L, "key-active-002")));
        assertEquals(409, active.getHttpStatus());
        assertEquals("AI_TASK_ACTIVE", active.getErrorCode());
        assertEquals(task1, active.getReason());

        // 完成第 1 轮
        Map<String, Object> claim = claimCurrent(task1);
        inner.complete(task1, completeBody((String) claim.get("runId"), (Integer) claim.get("runGeneration"),
                session(sessionId).getVersion(), validResult(1, "先检查多组输入。", null), null));
        long version = session(sessionId).getVersion();

        // expectedSessionVersion 冲突
        AiApiException versionConflict = assertThrows(AiApiException.class,
                () -> service.followUp(USER, sessionId, followBody("再解释一下", "EXPLAIN", "key-version-01", version - 1)));
        assertEquals(409, versionConflict.getHttpStatus());
        assertEquals("AI_SESSION_VERSION_CONFLICT", versionConflict.getErrorCode());

        // 正确版本创建追问
        AiTutoringTransactions.Outcome follow = service.followUp(USER, sessionId,
                followBody("再解释一下", "EXPLAIN", "key-version-02", version));
        assertEquals(202, follow.httpStatus);
        long afterVersion = ((Number) follow.body.get("sessionVersion")).longValue();
        assertEquals(version + 1, afterVersion);

        // 同 key 同内容携带旧的 expectedSessionVersion 仍按重放处理（200）
        AiTutoringTransactions.Outcome replayOldVersion = service.followUp(USER, sessionId,
                followBody("再解释一下", "EXPLAIN", "key-version-02", version));
        assertEquals(200, replayOldVersion.httpStatus);
        assertEquals(follow.body.get("taskId"), replayOldVersion.body.get("taskId"));

        // 新的追问请求：版本过期优先于活跃 task
        AiApiException staleVersion = assertThrows(AiApiException.class,
                () -> service.followUp(USER, sessionId, followBody("另一个问题", "EXPLAIN", "key-version-03", version)));
        assertEquals("AI_SESSION_VERSION_CONFLICT", staleVersion.getErrorCode());
        AiApiException activeTask = assertThrows(AiApiException.class,
                () -> service.followUp(USER, sessionId, followBody("另一个问题", "EXPLAIN", "key-version-04", afterVersion)));
        assertEquals("AI_TASK_ACTIVE", activeTask.getErrorCode());

        // 追问失败后重试 POST /tasks（原 session 无活跃 task）：EXPLAIN 续作、无用户消息、不升级
        String followTask = (String) follow.body.get("taskId");
        Map<String, Object> fc = claimCurrent(followTask);
        Map<String, Object> failBody = new LinkedHashMap<>();
        failBody.put("runId", fc.get("runId"));
        failBody.put("runGeneration", fc.get("runGeneration"));
        failBody.put("errorCode", "AI_OUTPUT_INVALID");
        assertEquals("FAILED", inner.fail(followTask, json(failBody)).get("status"));
        assertNull(session(sessionId).getActiveTaskId());

        int userMessagesBefore = jdbc.queryForObject("SELECT COUNT(*) FROM ai_tutoring_message WHERE sessionId=? AND role='USER'",
                Integer.class, sessionId);
        AiTutoringTransactions.Outcome continuation = service.createFirst(USER, firstBody(5501L, "key-continue-01"));
        assertEquals(202, continuation.httpStatus);
        String contTaskId = (String) continuation.body.get("taskId");
        AiRecords.Task contTask = task(contTaskId);
        assertEquals("EXPLAIN", contTask.getIntent());
        assertEquals(1, contTask.getAllowedHintLevel());
        assertEquals(userMessagesBefore, jdbc.queryForObject("SELECT COUNT(*) FROM ai_tutoring_message WHERE sessionId=? AND role='USER'",
                Integer.class, sessionId));
        // 首次失败的空会话续作：无助手消息、无用户消息
        eligible(5502L, USER, "WA");
        AiTutoringTransactions.Outcome firstFail = service.createFirst(USER, firstBody(5502L, "key-firstfail1"));
        String ffSession = (String) firstFail.body.get("sessionId");
        String ffTask = (String) firstFail.body.get("taskId");
        Map<String, Object> ffc = claimCurrent(ffTask);
        Map<String, Object> ffFail = new LinkedHashMap<>();
        ffFail.put("runId", ffc.get("runId"));
        ffFail.put("runGeneration", ffc.get("runGeneration"));
        ffFail.put("errorCode", "AI_OUTPUT_INVALID");
        inner.fail(ffTask, json(ffFail));
        AiTutoringTransactions.Outcome ffContinue = service.createFirst(USER, firstBody(5502L, "key-firstfail2"));
        assertEquals(202, ffContinue.httpStatus);
        assertEquals(ffSession, ffContinue.body.get("sessionId"));
        assertEquals("EXPLAIN", task((String) ffContinue.body.get("taskId")).getIntent());
        assertEquals(0, jdbc.queryForObject("SELECT COUNT(*) FROM ai_tutoring_message WHERE sessionId=?", Integer.class, ffSession));
    }

    @Test
    void claimCompleteFailGuardsReplayAndStaleRun() {
        eligible(5601L, USER, "WA");
        AiTutoringTransactions.Outcome created = service.createFirst(USER, firstBody(5601L, "key-guards-001"));
        String taskId = (String) created.body.get("taskId");
        String sessionId = (String) created.body.get("sessionId");
        AiRecords.Task initial = task(taskId);

        Map<String, Object> wrongEvent = claimEvent(taskId, UUID.randomUUID().toString(), 1);
        assertEquals(false, wrongEvent.get("claimed"));
        assertEquals("STALE_EVENT", wrongEvent.get("reason"));
        Map<String, Object> wrongGen = claimEvent(taskId, initial.getDispatchEventId(), 2);
        assertEquals("STALE_EVENT", wrongGen.get("reason"));
        assertEquals("QUEUED", task(taskId).getExecutionStatus());

        Map<String, Object> claim = claimCurrent(taskId);
        assertEquals(true, claim.get("claimed"));
        assertEquals("ACTIVE_RUN", claimEvent(taskId, initial.getDispatchEventId(), 1).get("reason"));
        assertEquals("RUNNING", task(taskId).getExecutionStatus());
        assertEquals(1, task(taskId).getRunGeneration());
        assertEquals(1, task(taskId).getAttempts());
        assertNotNull(task(taskId).getExecutionDeadlineAt());

        // 上下文接口最小字段白名单
        Map<String, Object> ctx = inner.tutoringContext(json(runBody(taskId, claim)));
        Map<?, ?> taskBlock = (Map<?, ?>) ctx.get("task");
        assertEquals("FIRST", taskBlock.get("intent"));
        assertEquals(1, ((Number) taskBlock.get("allowedHintLevel")).intValue());
        assertEquals(1, ((Number) taskBlock.get("turnNo")).intValue());
        Map<?, ?> question = (Map<?, ?>) ctx.get("question");
        assertEquals("1001", question.get("questionId"));
        assertEquals("多组输入求和", question.get("title"));
        assertTrue(((List<?>) question.get("tags")).contains("模拟"));
        Map<?, ?> submission = (Map<?, ?>) ctx.get("submission");
        assertEquals("5601", submission.get("submissionId"));
        assertEquals("java", submission.get("language"));
        assertTrue(((String) submission.get("code")).contains("public class Main"));
        Map<?, ?> judge = (Map<?, ?>) ctx.get("judge");
        assertEquals("WA", judge.get("verdict"));
        assertEquals(12, ((Number) judge.get("timeMs")).intValue());
        assertEquals(3021, ((Number) judge.get("memoryKb")).intValue());
        Map<String, Object> sessionCtx = inner.sessionContext(json(runBody(taskId, claim)));
        assertNull(sessionCtx.get("currentUserMessage"));
        assertEquals(0, ((List<?>) sessionCtx.get("recentMessages")).size());
        assertEquals(1, ((Number) sessionCtx.get("allowedHintLevel")).intValue());

        String runId = (String) claim.get("runId");
        int runGeneration = (Integer) claim.get("runGeneration");
        long version = session(sessionId).getVersion();

        // 摘要不一致
        String tampered = completeBody(runId, runGeneration, version, validResult(1, "先检查多组输入。", null), null)
                .replaceAll("\"resultDigest\":\"[0-9a-f]{64}\"", "\"resultDigest\":\"" + zeros() + "\"");
        AiApiException digest = assertThrows(AiApiException.class, () -> inner.complete(taskId, tampered));
        assertEquals(400, digest.getHttpStatus());
        assertEquals("AI_DIGEST_MISMATCH", digest.getErrorCode());

        // 级别越权
        AiApiException level = assertThrows(AiApiException.class,
                () -> inner.complete(taskId, completeBody(runId, runGeneration, version, validResult(2, "这是 L2 提示。", null), null)));
        assertEquals(409, level.getHttpStatus());
        assertEquals("AI_HINT_LEVEL_VIOLATION", level.getErrorCode());

        // 内容越权（L1 携带 fenced 代码块）
        AiApiException policy = assertThrows(AiApiException.class, () -> inner.complete(taskId,
                completeBody(runId, runGeneration, version, validResult(1, "看这段：\n```java\nint sum = 0;\n```", null), null)));
        assertEquals(409, policy.getHttpStatus());
        assertEquals("AI_CONTENT_POLICY", policy.getErrorCode());

        // 正确完成
        String goodBody = completeBody(runId, runGeneration, version,
                validResult(1, "先确认题目是否包含多组数据，再检查读取输入的位置。", null), "历史摘要");
        Map<String, Object> completed = inner.complete(taskId, goodBody);
        assertEquals("SUCCEEDED", completed.get("status"));
        assertEquals(false, completed.get("replayed"));
        long versionAfter = ((Number) completed.get("sessionVersion")).longValue();
        assertEquals(version + 1, versionAfter);
        String assistantMessageId = (String) completed.get("assistantMessageId");
        assertEquals(1, count("ai_tutoring_message"));
        assertEquals("历史摘要", session(sessionId).getHistorySummary());
        assertNull(session(sessionId).getActiveTaskId());

        // 幂等重放：同 run 同摘要 → replayed:true 且不重复插入消息/推进版本
        Map<String, Object> replay = inner.complete(taskId, goodBody);
        assertEquals(true, replay.get("replayed"));
        assertEquals(assistantMessageId, replay.get("assistantMessageId"));
        assertEquals(1, count("ai_tutoring_message"));
        assertEquals(versionAfter, session(sessionId).getVersion());

        // 同 run 不同摘要 → 409 AI_RESULT_CONFLICT
        AiApiException conflict = assertThrows(AiApiException.class, () -> inner.complete(taskId,
                completeBody(runId, runGeneration, version, validResult(1, "另一个完全不同的诊断内容。", null), null)));
        assertEquals(409, conflict.getHttpStatus());
        assertEquals("AI_RESULT_CONFLICT", conflict.getErrorCode());

        // 旧 run 迟到写入 → 409 AI_STALE_RUN
        eligible(5602L, USER, "WA");
        AiTutoringTransactions.Outcome second = service.createFirst(USER, firstBody(5602L, "key-guards-002"));
        String t2 = (String) second.body.get("taskId");
        String s2 = (String) second.body.get("sessionId");
        Map<String, Object> c2 = claimCurrent(t2);
        // 过期执行期限
        jdbc.update("UPDATE ai_tutoring_task SET executionDeadlineAt=? WHERE taskId=?", repository.now().minusSeconds(1), t2);
        AiApiException staleCtx = assertThrows(AiApiException.class, () -> inner.tutoringContext(json(runBody(t2, c2))));
        assertEquals(409, staleCtx.getHttpStatus());
        assertEquals("AI_STALE_RUN", staleCtx.getErrorCode());
        AiApiException staleComplete = assertThrows(AiApiException.class, () -> inner.complete(t2,
                completeBody((String) c2.get("runId"), (Integer) c2.get("runGeneration"), session(s2).getVersion(),
                        validResult(1, "先检查输入。", null), null)));
        assertEquals("AI_STALE_RUN", staleComplete.getErrorCode());

        // 恢复扫描重派发后，旧 run 不能覆盖新结果
        commands.recover(t2);
        Map<String, Object> c2b = claimCurrent(t2);
        assertEquals(2, ((Number) c2b.get("runGeneration")).intValue());
        AiApiException lateOldRun = assertThrows(AiApiException.class, () -> inner.complete(t2,
                completeBody((String) c2.get("runId"), (Integer) c2.get("runGeneration"), session(s2).getVersion(),
                        validResult(1, "旧 run 的迟到结果。", null), null)));
        assertEquals("AI_STALE_RUN", lateOldRun.getErrorCode());
        assertEquals("RUNNING", task(t2).getExecutionStatus());
    }

    @Test
    void failRetryAndDispatchBoundaryNeverExceedMaxDispatches() {
        eligible(5701L, USER, "WA");
        AiTutoringTransactions.Outcome created = service.createFirst(USER, firstBody(5701L, "key-boundary-1"));
        String taskId = (String) created.body.get("taskId");
        String sessionId = (String) created.body.get("sessionId");

        // QUEUED 超时重派发：第 1..5 次派发全部产生；第 5 次可执行；过期后不再产生第 6 次
        for (int generation = 1; generation < 5; generation++) {
            jdbc.update("UPDATE ai_tutoring_task SET queuedAt=? WHERE taskId=?", repository.now().minusSeconds(60), taskId);
            commands.recover(taskId);
            AiRecords.Task current = task(taskId);
            assertEquals("QUEUED", current.getExecutionStatus());
            assertEquals(generation + 1, current.getDispatchGeneration());
            assertEquals(generation + 1, jdbc.queryForObject(
                    "SELECT COUNT(*) FROM ai_task_outbox WHERE taskId=?", Integer.class, taskId));
        }
        AiRecords.Task fifth = task(taskId);
        assertEquals(5, fifth.getDispatchGeneration());
        // 旧代次事件失效
        String firstEvent = jdbc.queryForObject("SELECT eventId FROM ai_task_outbox WHERE taskId=? AND dispatchGeneration=1",
                String.class, taskId);
        Map<String, Object> stale = claimEvent(taskId, firstEvent, 1);
        assertEquals(false, stale.get("claimed"));
        assertEquals("STALE_EVENT", stale.get("reason"));
        // 第 5 次派发可正常 claim（claim 不得用 >= 误杀）
        Map<String, Object> claim5 = claimCurrent(taskId);
        assertEquals(true, claim5.get("claimed"));
        assertEquals("RUNNING", task(taskId).getExecutionStatus());
        assertEquals(1, task(taskId).getAttempts());

        // 第 5 次派发执行超时后，重入队谓词不满足 → FAILED 并释放 activeTaskId，不产生第 6 次派发
        jdbc.update("UPDATE ai_tutoring_task SET executionDeadlineAt=? WHERE taskId=?", repository.now().minusSeconds(1), taskId);
        commands.recover(taskId);
        assertEquals("FAILED", task(taskId).getExecutionStatus());
        assertEquals("AI_RECOVERY_BUDGET_EXHAUSTED", task(taskId).getLastError());
        assertEquals(5, task(taskId).getDispatchGeneration());
        assertEquals(5, jdbc.queryForObject("SELECT COUNT(*) FROM ai_task_outbox WHERE taskId=?", Integer.class, taskId));
        assertNull(session(sessionId).getActiveTaskId());
        // 终态后用户仍可继续追问
        AiTutoringTransactions.Outcome next = service.followUp(USER, sessionId,
                followBody("还能继续问吗？", "EXPLAIN", "key-boundary-2", session(sessionId).getVersion()));
        assertEquals(202, next.httpStatus);
        // FAILED 任务查询返回友好文案
        Map<String, Object> failedView = service.getTask(USER, taskId);
        assertEquals("FAILED", failedView.get("status"));
        assertEquals("AI_RECOVERY_BUDGET_EXHAUSTED", failedView.get("errorCode"));
        assertEquals("AI 辅导暂时不可用，请稍后重试", failedView.get("userMessage"));
    }

    @Test
    void failureWritebackReplayAndNonRecoverableTerminal() {
        eligible(5801L, USER, "WA");
        AiTutoringTransactions.Outcome created = service.createFirst(USER, firstBody(5801L, "key-failure-01"));
        String taskId = (String) created.body.get("taskId");
        String sessionId = (String) created.body.get("sessionId");
        Map<String, Object> claim = claimCurrent(taskId);

        // 目录外错误码拒绝
        Map<String, Object> invalidCode = new LinkedHashMap<>();
        invalidCode.put("runId", claim.get("runId"));
        invalidCode.put("runGeneration", claim.get("runGeneration"));
        invalidCode.put("errorCode", "AI_CUSTOM_RETRY");
        assertEquals("PARAMS_ERROR", assertThrows(AiApiException.class,
                () -> inner.fail(taskId, json(invalidCode))).getErrorCode());

        Map<String, Object> failBody = new LinkedHashMap<>();
        failBody.put("runId", claim.get("runId"));
        failBody.put("runGeneration", claim.get("runGeneration"));
        failBody.put("errorCode", "AI_MODEL_TIMEOUT");
        Map<String, Object> failed = inner.fail(taskId, json(failBody));
        assertEquals("RETRY_WAIT", failed.get("status"));
        assertNotNull(failed.get("nextRunAt"));
        assertEquals(false, failed.get("replayed"));
        assertEquals("RETRY_WAIT", task(taskId).getExecutionStatus());
        // 幂等重放
        Map<String, Object> replay = inner.fail(taskId, json(failBody));
        assertEquals(true, replay.get("replayed"));
        assertEquals("RETRY_WAIT", replay.get("status"));
        // 过期 run 的 fail 不会覆盖当前状态
        Map<String, Object> staleFail = new LinkedHashMap<>();
        staleFail.put("runId", UUID.randomUUID().toString());
        staleFail.put("runGeneration", claim.get("runGeneration"));
        staleFail.put("errorCode", "AI_MODEL_TIMEOUT");
        assertEquals("AI_STALE_RUN", assertThrows(AiApiException.class, () -> inner.fail(taskId, json(staleFail))).getErrorCode());

        // 到期后重派发
        jdbc.update("UPDATE ai_tutoring_task SET nextRunAt=? WHERE taskId=?", repository.now().minusSeconds(1), taskId);
        commands.recover(taskId);
        assertEquals("QUEUED", task(taskId).getExecutionStatus());
        assertEquals(2, task(taskId).getDispatchGeneration());
        Map<String, Object> claim2 = claimCurrent(taskId);
        assertEquals(2, ((Number) claim2.get("runGeneration")).intValue());
        assertEquals(2, task(taskId).getAttempts());
        // 不可恢复错误 → FAILED + 释放 activeTaskId + 用户消息保留（无用户消息的 FIRST 无影响）
        Map<String, Object> fatal = new LinkedHashMap<>();
        fatal.put("runId", claim2.get("runId"));
        fatal.put("runGeneration", claim2.get("runGeneration"));
        fatal.put("errorCode", "AI_OUTPUT_INVALID");
        assertEquals("FAILED", inner.fail(taskId, json(fatal)).get("status"));
        assertEquals("FAILED", task(taskId).getExecutionStatus());
        assertNull(session(sessionId).getActiveTaskId());
        // 终态后旧 complete/fail 拒绝
        AiApiException lateComplete = assertThrows(AiApiException.class, () -> inner.complete(taskId,
                completeBody((String) claim2.get("runId"), (Integer) claim2.get("runGeneration"), 1,
                        validResult(1, "迟到结果", null), null)));
        assertEquals("AI_STALE_RUN", lateComplete.getErrorCode());
        // 相同 run 相同 errorCode 对 FAILED 是幂等重放
        Map<String, Object> replayFailed = inner.fail(taskId, json(fatal));
        assertEquals(true, replayFailed.get("replayed"));
        assertEquals("FAILED", replayFailed.get("status"));
    }

    @Test
    void followUpFailedMessageRetainsIntentAndScopeIsolation() {
        eligible(5901L, USER, "WA");
        AiTutoringTransactions.Outcome first = service.createFirst(USER, firstBody(5901L, "key-followfail1"));
        String sessionId = (String) first.body.get("sessionId");
        String task1 = (String) first.body.get("taskId");
        Map<String, Object> c1 = claimCurrent(task1);
        inner.complete(task1, completeBody((String) c1.get("runId"), (Integer) c1.get("runGeneration"),
                session(sessionId).getVersion(), validResult(1, "先检查多组输入。", null), null));
        AiTutoringTransactions.Outcome follow = service.followUp(USER, sessionId,
                followBody("还是不明白为什么累加不对，能再具体一点吗？", "MORE_HINT", "key-followfail2", session(sessionId).getVersion()));
        String followTask = (String) follow.body.get("taskId");
        Map<String, Object> fc = claimCurrent(followTask);
        // session-context 包含当前用户消息，recent 不含当前 task 消息
        Map<String, Object> sessionCtx = inner.sessionContext(json(runBody(followTask, fc)));
        assertEquals("还是不明白为什么累加不对，能再具体一点吗？", sessionCtx.get("currentUserMessage"));
        assertEquals("MORE_HINT", sessionCtx.get("intent"));
        assertEquals(2, ((Number) sessionCtx.get("allowedHintLevel")).intValue());
        List<?> recent = (List<?>) sessionCtx.get("recentMessages");
        assertEquals(1, recent.size());
        assertEquals("ASSISTANT", ((Map<?, ?>) recent.get(0)).get("role"));

        // 失败后 USER 消息保留，带 taskStatus=FAILED 与原始 intent
        Map<String, Object> failBody = new LinkedHashMap<>();
        failBody.put("runId", fc.get("runId"));
        failBody.put("runGeneration", fc.get("runGeneration"));
        failBody.put("errorCode", "AI_OUTPUT_INVALID");
        inner.fail(followTask, json(failBody));
        Map<String, Object> view = service.getSession(USER, sessionId, 0, 20);
        List<?> items = (List<?>) ((Map<?, ?>) view.get("messages")).get("items");
        assertEquals(2, items.size());
        Map<?, ?> userItem = (Map<?, ?>) items.get(1);
        assertEquals("USER", userItem.get("role"));
        assertEquals("FAILED", userItem.get("taskStatus"));
        assertEquals("MORE_HINT", userItem.get("intent"));
        assertEquals("还是不明白为什么累加不对，能再具体一点吗？", userItem.get("content"));
        assertEquals(1, session(sessionId).getCurrentHintLevel());

        // 他人访问：task/session 统一 404，响应体不泄露存在性
        AiApiException otherTask = assertThrows(AiApiException.class, () -> service.getTask(OTHER, task1));
        AiApiException missingTask = assertThrows(AiApiException.class, () -> service.getTask(OTHER, "not-exist"));
        assertEquals(404, otherTask.getHttpStatus());
        assertEquals(otherTask.getErrorCode(), missingTask.getErrorCode());
        assertEquals(otherTask.getMessage(), missingTask.getMessage());
        assertEquals("AI_NOT_FOUND", assertThrows(AiApiException.class,
                () -> service.getSession(OTHER, sessionId, 0, 20)).getErrorCode());
        assertEquals("AI_NOT_FOUND", assertThrows(AiApiException.class,
                () -> service.followUp(OTHER, sessionId, followBody("越权", "EXPLAIN", "key-other-99", 1))).getErrorCode());
        assertEquals(0, ((Number) service.listSessions(OTHER, 0, 20).get("total")).intValue());
    }
    @Test
    void adminDeleteCascadesSessionAndReturnsTaskIds() {
        eligible(6001L, USER, "WA");
        AiTutoringTransactions.Outcome created = service.createFirst(USER, firstBody(6001L, "key-admin-0001"));
        String sessionId = (String) created.body.get("sessionId");
        String taskId = (String) created.body.get("taskId");
        jdbc.update("INSERT INTO ai_tutoring_message(messageId,sessionId,taskId,role,sequenceNo,userContent,resultPayload,createdAt)"
                + " VALUES('msg-admin-1',?,?, 'ASSISTANT',1,NULL,'{}',?)", sessionId, taskId, repository.now());
        jdbc.update("INSERT INTO ai_task_audit(id,taskId,action,reason,beforeVersion,afterVersion,createdAt)"
                + " VALUES('audit-admin-1',?, 'TERMINATE','test',0,1,?)", taskId, repository.now());

        Map<String, Object> deleted = admin.deleteSession(sessionId);
        assertEquals(Collections.singletonList(taskId), deleted.get("taskIds"));
        assertEquals(1, deleted.get("deletedSessions"));
        assertEquals(1, deleted.get("deletedTasks"));
        assertEquals(1, deleted.get("deletedMessages"));
        assertEquals(1, deleted.get("deletedOutbox"));
        assertEquals(2, deleted.get("deletedAudit"));
        assertEquals(0, count("ai_tutoring_session", "sessionId", sessionId));
        assertEquals(0, count("ai_tutoring_task", "taskId", taskId));
        assertEquals(0, count("ai_tutoring_message", "taskId", taskId));
        assertEquals(0, count("ai_task_outbox", "taskId", taskId));
        assertEquals(0, count("ai_task_audit", "taskId", taskId));
        // 幂等：重复删除返回空统计
        assertEquals(0, admin.deleteSession(sessionId).get("deletedSessions"));
    }

    @Test
    void adminDeleteByUserRemovesAllSessionsAndReturnsTaskIds() {
        eligible(6002L, USER, "WA");
        eligible(6003L, USER, "WA");
        AiTutoringTransactions.Outcome first = service.createFirst(USER, firstBody(6002L, "key-admin-user1"));
        AiTutoringTransactions.Outcome second = service.createFirst(USER, firstBody(6003L, "key-admin-user2"));
        Map<String, Object> deleted = admin.deleteUser(USER);
        assertTrue(((List<?>) deleted.get("taskIds")).containsAll(
                Arrays.asList(first.body.get("taskId"), second.body.get("taskId"))));
        assertEquals(2, deleted.get("deletedSessions"));
        assertEquals(0, count("ai_tutoring_session", "userId", USER));
        assertEquals(0, count("ai_tutoring_task", "userId", USER));
    }

    private int count(String table, String column, Object value) {
        Integer count = jdbc.queryForObject(
                "SELECT COUNT(1) FROM " + table + " WHERE " + column + " = ?", Integer.class, value);
        return count == null ? 0 : count;
    }

}