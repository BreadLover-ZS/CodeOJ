package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.RowMapper;
import org.springframework.stereotype.Repository;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Map;

/** AI 业务表数据访问（不包含任何模型/网络调用）。 */
@Repository
public class AiRepository {

    private final JdbcTemplate jdbc;

    public AiRepository(JdbcTemplate jdbc) { this.jdbc = jdbc; }

    public JdbcTemplate jdbc() { return jdbc; }

    /** 在取得行锁之后读取数据库 UTC 时间。 */
    public LocalDateTime now() {
        return jdbc.queryForObject("SELECT UTC_TIMESTAMP(6)", (rs, row) -> rs.getObject(1, LocalDateTime.class));
    }

    private final RowMapper<AiRecords.Session> sessionMapper = (rs, row) -> {
        AiRecords.Session s = new AiRecords.Session();
        s.setSessionId(rs.getString("sessionId"));
        s.setUserId(rs.getLong("userId"));
        s.setQuestionId(rs.getLong("questionId"));
        s.setSubmissionId(rs.getLong("submissionId"));
        s.setQuestionSnapshot(rs.getString("questionSnapshot"));
        s.setSnapshotTakenAt(rs.getObject("snapshotTakenAt", LocalDateTime.class));
        s.setActiveTaskId(rs.getString("activeTaskId"));
        s.setCurrentHintLevel(rs.getInt("currentHintLevel"));
        s.setHistorySummary(rs.getString("historySummary"));
        s.setVersion(rs.getLong("version"));
        s.setStatus(rs.getString("status"));
        s.setCreatedAt(rs.getObject("createdAt", LocalDateTime.class));
        s.setUpdatedAt(rs.getObject("updatedAt", LocalDateTime.class));
        return s;
    };

    private final RowMapper<AiRecords.Task> taskMapper = (rs, row) -> {
        AiRecords.Task t = new AiRecords.Task();
        t.setTaskId(rs.getString("taskId"));
        t.setSessionId(rs.getString("sessionId"));
        t.setUserId(rs.getLong("userId"));
        t.setSubmissionId(rs.getLong("submissionId"));
        t.setRequestKey(rs.getString("requestKey"));
        t.setRequestHash(rs.getString("requestHash"));
        t.setTurnNo(rs.getInt("turnNo"));
        t.setIntent(rs.getString("intent"));
        t.setAllowedHintLevel(rs.getInt("allowedHintLevel"));
        t.setExecutionStatus(rs.getString("executionStatus"));
        t.setDispatchGeneration(rs.getInt("dispatchGeneration"));
        t.setDispatchEventId(rs.getString("dispatchEventId"));
        t.setMaxDispatches(rs.getInt("maxDispatches"));
        t.setQueuedAt(rs.getObject("queuedAt", LocalDateTime.class));
        t.setActiveRunId(rs.getString("activeRunId"));
        t.setRunGeneration(rs.getInt("runGeneration"));
        t.setAttempts(rs.getInt("attempts"));
        t.setMaxAttempts(rs.getInt("maxAttempts"));
        t.setExecutionDeadlineAt(rs.getObject("executionDeadlineAt", LocalDateTime.class));
        t.setNextRunAt(rs.getObject("nextRunAt", LocalDateTime.class));
        t.setRecoveryDeadlineAt(rs.getObject("recoveryDeadlineAt", LocalDateTime.class));
        t.setTokenBudget(rs.getInt("tokenBudget"));
        t.setResultPayload(rs.getString("resultPayload"));
        t.setResultDigest(rs.getString("resultDigest"));
        t.setLastError(rs.getString("lastError"));
        t.setStateVersion(rs.getLong("stateVersion"));
        t.setCreatedAt(rs.getObject("createdAt", LocalDateTime.class));
        t.setUpdatedAt(rs.getObject("updatedAt", LocalDateTime.class));
        return t;
    };

    private final RowMapper<AiRecords.Message> messageMapper = (rs, row) -> {
        AiRecords.Message m = new AiRecords.Message();
        m.setMessageId(rs.getString("messageId"));
        m.setSessionId(rs.getString("sessionId"));
        m.setTaskId(rs.getString("taskId"));
        m.setRole(rs.getString("role"));
        m.setSequenceNo(rs.getLong("sequenceNo"));
        m.setUserContent(rs.getString("userContent"));
        m.setResultPayload(rs.getString("resultPayload"));
        m.setCreatedAt(rs.getObject("createdAt", LocalDateTime.class));
        return m;
    };

    // ---------- session ----------

    public AiRecords.Session findSession(String sessionId, boolean lock) {
        List<AiRecords.Session> rows = jdbc.query("SELECT * FROM ai_tutoring_session WHERE sessionId=?"
                + (lock ? " FOR UPDATE" : ""), sessionMapper, sessionId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public AiRecords.Session findSessionBySubmission(long userId, long submissionId, boolean lock) {
        List<AiRecords.Session> rows = jdbc.query("SELECT * FROM ai_tutoring_session WHERE userId=? AND submissionId=?"
                + (lock ? " FOR UPDATE" : ""), sessionMapper, userId, submissionId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public void insertSession(AiRecords.Session s) {
        jdbc.update("INSERT INTO ai_tutoring_session(sessionId,userId,questionId,submissionId,questionSnapshot,snapshotTakenAt,"
                        + "activeTaskId,currentHintLevel,historySummary,version,status,createdAt,updatedAt)"
                        + " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                s.getSessionId(), s.getUserId(), s.getQuestionId(), s.getSubmissionId(), s.getQuestionSnapshot(),
                s.getSnapshotTakenAt(), s.getActiveTaskId(), s.getCurrentHintLevel(), s.getHistorySummary(),
                s.getVersion(), s.getStatus(), s.getCreatedAt(), s.getUpdatedAt());
    }

    public void updateSession(AiRecords.Session s) {
        int changed = jdbc.update("UPDATE ai_tutoring_session SET activeTaskId=?,currentHintLevel=?,historySummary=?,"
                        + "version=?,status=?,updatedAt=? WHERE sessionId=? AND version=?",
                s.getActiveTaskId(), s.getCurrentHintLevel(), s.getHistorySummary(), s.getVersion(), s.getStatus(),
                s.getUpdatedAt(), s.getSessionId(), s.getVersion() - 1);
        if (changed != 1) { throw new IllegalStateException("AI_SESSION_VERSION_CONFLICT_DB"); }
    }

    public long countSessions(long userId) {
        return jdbc.queryForObject("SELECT COUNT(*) FROM ai_tutoring_session WHERE userId=?", Long.class, userId);
    }

    public List<AiRecords.Session> listSessions(long userId, int offset, int limit) {
        return jdbc.query("SELECT * FROM ai_tutoring_session WHERE userId=? ORDER BY updatedAt DESC, sessionId ASC LIMIT ? OFFSET ?",
                sessionMapper, userId, limit, offset);
    }

    // ---------- task ----------

    public AiRecords.Task findTask(String taskId, boolean lock) {
        List<AiRecords.Task> rows = jdbc.query("SELECT * FROM ai_tutoring_task WHERE taskId=?"
                + (lock ? " FOR UPDATE" : ""), taskMapper, taskId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public AiRecords.Task findTaskByRequest(long userId, String requestKey) {
        List<AiRecords.Task> rows = jdbc.query("SELECT * FROM ai_tutoring_task WHERE userId=? AND requestKey=?",
                taskMapper, userId, requestKey);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public void insertTask(AiRecords.Task t) {
        jdbc.update("INSERT INTO ai_tutoring_task(taskId,sessionId,userId,submissionId,requestKey,requestHash,turnNo,intent,"
                        + "allowedHintLevel,executionStatus,dispatchGeneration,dispatchEventId,maxDispatches,queuedAt,activeRunId,"
                        + "runGeneration,attempts,maxAttempts,executionDeadlineAt,nextRunAt,recoveryDeadlineAt,tokenBudget,"
                        + "resultPayload,resultDigest,lastError,stateVersion,createdAt,updatedAt)"
                        + " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                t.getTaskId(), t.getSessionId(), t.getUserId(), t.getSubmissionId(), t.getRequestKey(), t.getRequestHash(),
                t.getTurnNo(), t.getIntent(), t.getAllowedHintLevel(), t.getExecutionStatus(), t.getDispatchGeneration(),
                t.getDispatchEventId(), t.getMaxDispatches(), t.getQueuedAt(), t.getActiveRunId(), t.getRunGeneration(),
                t.getAttempts(), t.getMaxAttempts(), t.getExecutionDeadlineAt(), t.getNextRunAt(), t.getRecoveryDeadlineAt(),
                t.getTokenBudget(), t.getResultPayload(), t.getResultDigest(), t.getLastError(), t.getStateVersion(),
                t.getCreatedAt(), t.getUpdatedAt());
    }

    public void saveTask(AiRecords.Task t) {
        int changed = jdbc.update("UPDATE ai_tutoring_task SET allowedHintLevel=?,executionStatus=?,dispatchGeneration=?,"
                        + "dispatchEventId=?,maxDispatches=?,queuedAt=?,activeRunId=?,runGeneration=?,attempts=?,maxAttempts=?,"
                        + "executionDeadlineAt=?,nextRunAt=?,recoveryDeadlineAt=?,tokenBudget=?,resultPayload=?,resultDigest=?,"
                        + "lastError=?,stateVersion=stateVersion+1,updatedAt=? WHERE taskId=? AND stateVersion=?",
                t.getAllowedHintLevel(), t.getExecutionStatus(), t.getDispatchGeneration(), t.getDispatchEventId(),
                t.getMaxDispatches(), t.getQueuedAt(), t.getActiveRunId(), t.getRunGeneration(), t.getAttempts(),
                t.getMaxAttempts(), t.getExecutionDeadlineAt(), t.getNextRunAt(), t.getRecoveryDeadlineAt(),
                t.getTokenBudget(), t.getResultPayload(), t.getResultDigest(), t.getLastError(), t.getUpdatedAt(),
                t.getTaskId(), t.getStateVersion());
        if (changed != 1) { throw new IllegalStateException("AI_TASK_STATE_VERSION_CONFLICT"); }
        t.setStateVersion(t.getStateVersion() + 1);
    }

    public int maxTurnNo(String sessionId) {
        Integer max = jdbc.queryForObject("SELECT COALESCE(MAX(turnNo),0) FROM ai_tutoring_task WHERE sessionId=?",
                Integer.class, sessionId);
        return max == null ? 0 : max;
    }

    public long countUserTasksSince(long userId, LocalDateTime since) {
        Long count = jdbc.queryForObject("SELECT COUNT(*) FROM ai_tutoring_task WHERE userId=? AND createdAt>=?",
                Long.class, userId, since);
        return count == null ? 0 : count;
    }

    public long countQueuedTasks() {
        Long count = jdbc.queryForObject("SELECT COUNT(*) FROM ai_tutoring_task WHERE executionStatus='QUEUED'", Long.class);
        return count == null ? 0 : count;
    }

    public List<String> recoverableTaskIds(LocalDateTime now, LocalDateTime queuedBefore) {
        return jdbc.queryForList("SELECT taskId FROM ai_tutoring_task WHERE executionStatus='RUNNING' AND executionDeadlineAt<=?"
                + " OR executionStatus='QUEUED' AND queuedAt<=?"
                + " OR executionStatus='RETRY_WAIT' AND nextRunAt<=?"
                + " ORDER BY updatedAt LIMIT 50", String.class, now, queuedBefore, now);
    }

    public AiRecords.Task latestTask(String sessionId) {
        List<AiRecords.Task> rows = jdbc.query("SELECT * FROM ai_tutoring_task WHERE sessionId=? ORDER BY turnNo DESC LIMIT 1",
                taskMapper, sessionId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    // ---------- message ----------

    public void insertMessage(AiRecords.Message m) {
        jdbc.update("INSERT INTO ai_tutoring_message(messageId,sessionId,taskId,role,sequenceNo,userContent,resultPayload,createdAt)"
                        + " VALUES (?,?,?,?,?,?,?,?)",
                m.getMessageId(), m.getSessionId(), m.getTaskId(), m.getRole(), m.getSequenceNo(),
                m.getUserContent(), m.getResultPayload(), m.getCreatedAt());
    }

    public long nextSequenceNo(String sessionId) {
        Long max = jdbc.queryForObject("SELECT COALESCE(MAX(sequenceNo),0) FROM ai_tutoring_message WHERE sessionId=?",
                Long.class, sessionId);
        return (max == null ? 0 : max) + 1;
    }

    public List<MessageView> listMessagesWithTask(String sessionId, long afterSequenceNo, int limit) {
        return jdbc.query("SELECT m.sequenceNo,m.role,m.taskId,m.userContent,m.resultPayload,m.createdAt,"
                        + "t.executionStatus AS taskStatus,t.intent AS intent"
                        + " FROM ai_tutoring_message m JOIN ai_tutoring_task t ON t.taskId=m.taskId"
                        + " WHERE m.sessionId=? AND m.sequenceNo>? ORDER BY m.sequenceNo ASC LIMIT ?",
                (rs, row) -> {
                    MessageView v = new MessageView();
                    v.sequenceNo = rs.getLong("sequenceNo");
                    v.role = rs.getString("role");
                    v.taskId = rs.getString("taskId");
                    v.userContent = rs.getString("userContent");
                    v.resultPayload = rs.getString("resultPayload");
                    v.createdAt = rs.getObject("createdAt", LocalDateTime.class);
                    v.taskStatus = rs.getString("taskStatus");
                    v.intent = rs.getString("intent");
                    return v;
                }, sessionId, afterSequenceNo, limit);
    }

    public AiRecords.Message findMessageByTaskRole(String taskId, String role) {
        List<AiRecords.Message> rows = jdbc.query("SELECT * FROM ai_tutoring_message WHERE taskId=? AND role=?",
                messageMapper, taskId, role);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public List<AiRecords.Message> recentMessages(String sessionId, String excludeTaskId, int limit) {
        return jdbc.query("SELECT * FROM (SELECT * FROM ai_tutoring_message WHERE sessionId=? AND taskId<>?"
                        + " ORDER BY sequenceNo DESC LIMIT ?) x ORDER BY sequenceNo ASC",
                messageMapper, sessionId, excludeTaskId, limit);
    }

    public LocalDateTime lastMessageAt(String sessionId) {
        return jdbc.queryForObject("SELECT MAX(createdAt) FROM ai_tutoring_message WHERE sessionId=?",
                (rs, row) -> rs.getObject(1, LocalDateTime.class), sessionId);
    }

    // ---------- outbox ----------

    public void insertOutbox(String eventId, String taskId, int dispatchGeneration, String payload, LocalDateTime now) {
        jdbc.update("INSERT INTO ai_task_outbox(eventId,taskId,dispatchGeneration,payload,publishState,attempts,nextRetryAt,createdAt)"
                        + " VALUES (?,?,?,?,'PENDING',0,?,?)",
                eventId, taskId, dispatchGeneration, payload, now, now);
    }

    public static class OutboxRow {
        public String eventId;
        public String taskId;
        public int dispatchGeneration;
        public String payload;
        public int attempts;
        public LocalDateTime nextRetryAt;
    }

    public List<OutboxRow> dueOutbox(LocalDateTime now, int limit) {
        return jdbc.query("SELECT eventId,taskId,dispatchGeneration,payload,attempts,nextRetryAt FROM ai_task_outbox"
                        + " WHERE publishState='PENDING' AND nextRetryAt<=? ORDER BY nextRetryAt LIMIT ?",
                (rs, row) -> {
                    OutboxRow r = new OutboxRow();
                    r.eventId = rs.getString("eventId");
                    r.taskId = rs.getString("taskId");
                    r.dispatchGeneration = rs.getInt("dispatchGeneration");
                    r.payload = rs.getString("payload");
                    r.attempts = rs.getInt("attempts");
                    r.nextRetryAt = rs.getObject("nextRetryAt", LocalDateTime.class);
                    return r;
                }, now, limit);
    }

    public boolean claimOutbox(String eventId, LocalDateTime now, LocalDateTime leaseUntil) {
        return jdbc.update("UPDATE ai_task_outbox SET nextRetryAt=? WHERE eventId=? AND publishState='PENDING' AND nextRetryAt<=?",
                leaseUntil, eventId, now) == 1;
    }

    public void markOutboxSent(String eventId) {
        jdbc.update("UPDATE ai_task_outbox SET publishState='SENT',lastError=NULL WHERE eventId=?", eventId);
    }

    public void markOutboxRetry(String eventId, LocalDateTime nextRetryAt, String error) {
        jdbc.update("UPDATE ai_task_outbox SET attempts=attempts+1,nextRetryAt=?,lastError=? WHERE eventId=? AND publishState='PENDING'",
                nextRetryAt, truncate(error, 128), eventId);
    }

    public void markOutboxDead(String eventId, String error) {
        jdbc.update("UPDATE ai_task_outbox SET publishState='DEAD',lastError=? WHERE eventId=?", truncate(error, 128), eventId);
    }

    public Integer outboxAttempts(String eventId) {
        List<Integer> rows = jdbc.queryForList("SELECT attempts FROM ai_task_outbox WHERE eventId=?", Integer.class, eventId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    // ---------- audit ----------

    public void audit(String taskId, String action, String reason, long beforeVersion, long afterVersion, LocalDateTime now) {
        jdbc.update("INSERT INTO ai_task_audit(id,taskId,action,reason,beforeVersion,afterVersion,createdAt) VALUES (?,?,?,?,?,?,?)",
                java.util.UUID.randomUUID().toString(), taskId, action, truncate(reason, 512), beforeVersion, afterVersion, now);
    }

    // ---------- OJ 只读数据 ----------

    public static class SubmissionRow {
        public long id;
        public long questionId;
        public long userId;
        public String language;
        public String code;
        public String judgeInfo;
        public LocalDateTime createTime;
    }

    public static class ExecutionRow {
        public long submissionId;
        public long userId;
        public Long contestId;
        public String executionStatus;
    }

    public static class QuestionRow {
        public long id;
        public String title;
        public String content;
        public String tags;
        public String judgeConfig;
        public int isDelete;
    }

    public static class MessageView {
        public long sequenceNo;
        public String role;
        public String taskId;
        public String userContent;
        public String resultPayload;
        public LocalDateTime createdAt;
        public String taskStatus;
        public String intent;
    }

    /** 本人未删除的提交，返回 null 表示不存在/已删除/属于他人。 */
    public SubmissionRow findOwnedSubmission(long userId, long submissionId) {
        List<SubmissionRow> rows = jdbc.query("SELECT id,questionId,userId,language,code,judgeInfo,createTime FROM question_submit"
                        + " WHERE id=? AND userId=? AND isDelete=0",
                (rs, row) -> {
                    SubmissionRow r = new SubmissionRow();
                    r.id = rs.getLong("id");
                    r.questionId = rs.getLong("questionId");
                    r.userId = rs.getLong("userId");
                    r.language = rs.getString("language");
                    r.code = rs.getString("code");
                    r.judgeInfo = rs.getString("judgeInfo");
                    r.createTime = rs.getObject("createTime", LocalDateTime.class);
                    return r;
                }, submissionId, userId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public SubmissionRow findSubmission(long submissionId) {
        List<SubmissionRow> rows = jdbc.query("SELECT id,questionId,userId,language,code,judgeInfo,createTime FROM question_submit"
                        + " WHERE id=? AND isDelete=0",
                (rs, row) -> {
                    SubmissionRow r = new SubmissionRow();
                    r.id = rs.getLong("id");
                    r.questionId = rs.getLong("questionId");
                    r.userId = rs.getLong("userId");
                    r.language = rs.getString("language");
                    r.code = rs.getString("code");
                    r.judgeInfo = rs.getString("judgeInfo");
                    r.createTime = rs.getObject("createTime", LocalDateTime.class);
                    return r;
                }, submissionId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public ExecutionRow findExecution(long submissionId) {
        List<ExecutionRow> rows = jdbc.query("SELECT submissionId,userId,contestId,executionStatus FROM submission_execution WHERE submissionId=?",
                (rs, row) -> {
                    ExecutionRow r = new ExecutionRow();
                    r.submissionId = rs.getLong("submissionId");
                    r.userId = rs.getLong("userId");
                    long contest = rs.getLong("contestId");
                    r.contestId = rs.wasNull() ? null : contest;
                    r.executionStatus = rs.getString("executionStatus");
                    return r;
                }, submissionId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    public QuestionRow findQuestion(long questionId) {
        List<QuestionRow> rows = jdbc.query("SELECT id,title,content,tags,judgeConfig,isDelete FROM question WHERE id=?",
                (rs, row) -> {
                    QuestionRow r = new QuestionRow();
                    r.id = rs.getLong("id");
                    r.title = rs.getString("title");
                    r.content = rs.getString("content");
                    r.tags = rs.getString("tags");
                    r.judgeConfig = rs.getString("judgeConfig");
                    r.isDelete = rs.getInt("isDelete");
                    return r;
                }, questionId);
        return rows.isEmpty() ? null : rows.get(0);
    }

    private static String truncate(String value, int max) {
        if (value == null) { return null; }
        return value.length() <= max ? value : value.substring(0, max);
    }
}