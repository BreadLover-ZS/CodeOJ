package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 17.3 管理删除流程（Java 侧）：按 userId/sessionId 级联删除 AI 业务数据，返回待清理的 taskId 列表。
 *
 * <p>调用方随后执行 {@code python -m app.observability.cleanup --task-id <id>} 清理 Python 侧
 * agent_run/tool/model/context_snapshot。管理接口位于 /inner/admin/ai-tutoring/**，
 * 由既有 /inner/** 共享密钥鉴权保护，不在 AI 专属白名单内。
 */
@Service
public class AiAdminService {

    private final JdbcTemplate jdbc;

    public AiAdminService(JdbcTemplate jdbc) {
        this.jdbc = jdbc;
    }

    @Transactional
    public Map<String, Object> deleteSession(String sessionId) {
        if (sessionId == null || sessionId.trim().isEmpty()) {
            throw AiApiException.params("INVALID_SESSION_ID");
        }
        List<String> sessionIds = Collections.singletonList(sessionId);
        List<String> taskIds = jdbc.queryForList(
                "SELECT taskId FROM ai_tutoring_task WHERE sessionId = ?", String.class, sessionId);
        return deleteScoped(sessionIds, taskIds);
    }

    @Transactional
    public Map<String, Object> deleteUser(long userId) {
        if (userId <= 0) {
            throw AiApiException.params("INVALID_USER_ID");
        }
        List<String> sessionIds = jdbc.queryForList(
                "SELECT sessionId FROM ai_tutoring_session WHERE userId = ?", String.class, userId);
        List<String> taskIds = jdbc.queryForList(
                "SELECT taskId FROM ai_tutoring_task WHERE userId = ?", String.class, userId);
        return deleteScoped(sessionIds, taskIds);
    }

    private Map<String, Object> deleteScoped(List<String> sessionIds, List<String> taskIds) {
        int messages = inClauseDelete("ai_tutoring_message", "sessionId", sessionIds);
        int outbox = inClauseDelete("ai_task_outbox", "taskId", taskIds);
        int audits = inClauseDelete("ai_task_audit", "taskId", taskIds);
        int tasks = inClauseDelete("ai_tutoring_task", "taskId", taskIds);
        int sessions = inClauseDelete("ai_tutoring_session", "sessionId", sessionIds);
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("deletedSessions", sessions);
        body.put("deletedTasks", tasks);
        body.put("deletedMessages", messages);
        body.put("deletedOutbox", outbox);
        body.put("deletedAudit", audits);
        body.put("taskIds", new ArrayList<>(taskIds));
        return body;
    }

    private int inClauseDelete(String table, String column, List<String> values) {
        if (values == null || values.isEmpty()) {
            return 0;
        }
        String placeholders = String.join(",", Collections.nCopies(values.size(), "?"));
        return jdbc.update("DELETE FROM " + table + " WHERE " + column + " IN (" + placeholders + ")",
                values.toArray());
    }
}