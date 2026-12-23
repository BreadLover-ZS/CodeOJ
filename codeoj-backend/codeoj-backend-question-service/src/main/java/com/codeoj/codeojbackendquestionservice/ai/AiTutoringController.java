package com.codeoj.codeojbackendquestionservice.ai;

import com.codeoj.codeojbackendmodel.model.entity.User;
import com.codeoj.codeojbackendserviceclient.service.UserFeignClient;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import javax.servlet.http.HttpServletRequest;
import java.util.Map;

/** 面向前端的 AI 辅导接口（9.1），响应体即资源 JSON。 */
@RestController
@RequestMapping("/ai/tutoring")
public class AiTutoringController {

    private final AiTutoringService service;
    private final UserFeignClient users;

    public AiTutoringController(AiTutoringService service, UserFeignClient users) {
        this.service = service;
        this.users = users;
    }

    @PostMapping("/tasks")
    public ResponseEntity<Map<String, Object>> create(@RequestBody(required = false) String raw, HttpServletRequest request) {
        User user = users.getLoginUser(request);
        AiTutoringTransactions.Outcome outcome = service.createFirst(user.getId(), raw);
        return ResponseEntity.status(outcome.httpStatus).body(outcome.body);
    }

    @PostMapping("/sessions/{sessionId}/messages")
    public ResponseEntity<Map<String, Object>> followUp(@PathVariable String sessionId,
                                                        @RequestBody(required = false) String raw,
                                                        HttpServletRequest request) {
        User user = users.getLoginUser(request);
        AiTutoringTransactions.Outcome outcome = service.followUp(user.getId(), sessionId, raw);
        return ResponseEntity.status(outcome.httpStatus).body(outcome.body);
    }

    @GetMapping("/tasks/{taskId}")
    public Map<String, Object> getTask(@PathVariable String taskId, HttpServletRequest request) {
        User user = users.getLoginUser(request);
        return service.getTask(user.getId(), taskId);
    }

    @GetMapping("/sessions/{sessionId}")
    public Map<String, Object> getSession(@PathVariable String sessionId,
                                          @RequestParam(name = "afterSequenceNo", defaultValue = "0") long afterSequenceNo,
                                          @RequestParam(name = "limit", defaultValue = "20") int limit,
                                          HttpServletRequest request) {
        User user = users.getLoginUser(request);
        return service.getSession(user.getId(), sessionId, afterSequenceNo, limit);
    }

    @GetMapping("/sessions")
    public Map<String, Object> listSessions(@RequestParam(name = "page", defaultValue = "0") int page,
                                            @RequestParam(name = "size", defaultValue = "20") int size,
                                            HttpServletRequest request) {
        User user = users.getLoginUser(request);
        return service.listSessions(user.getId(), page, size);
    }
}