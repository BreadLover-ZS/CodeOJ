package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.web.bind.annotation.*;

import java.util.Map;

/** 17.3 管理删除入口：/inner/admin/** 走既有共享密钥鉴权，不走 AI 专属白名单。 */
@RestController
@RequestMapping("/inner/admin/ai-tutoring")
public class AiAdminController {

    private final AiAdminService service;

    public AiAdminController(AiAdminService service) {
        this.service = service;
    }

    @PostMapping("/sessions/{sessionId}/delete")
    public Map<String, Object> deleteSession(@PathVariable String sessionId) {
        return service.deleteSession(sessionId);
    }

    @PostMapping("/users/{userId}/delete")
    public Map<String, Object> deleteUser(@PathVariable long userId) {
        return service.deleteUser(userId);
    }
}