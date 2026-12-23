package com.codeoj.codeojbackendquestionservice.ai;

import org.springframework.web.bind.annotation.*;

import java.util.Map;

/** Java 提供给 Python 的 AI 内部接口（9.2），鉴权由 InnerApiAuthFilter 按 /inner/ai- 分流完成。 */
@RestController
public class AiInnerController {

    private final AiInnerService service;

    public AiInnerController(AiInnerService service) {
        this.service = service;
    }

    @PostMapping("/inner/ai-tasks/{taskId}/claim")
    public Map<String, Object> claim(@PathVariable String taskId, @RequestBody(required = false) String raw) {
        return service.claim(taskId, raw);
    }

    @PostMapping("/inner/ai-tools/tutoring-context")
    public Map<String, Object> tutoringContext(@RequestBody(required = false) String raw) {
        return service.tutoringContext(raw);
    }

    @PostMapping("/inner/ai-tools/session-context")
    public Map<String, Object> sessionContext(@RequestBody(required = false) String raw) {
        return service.sessionContext(raw);
    }

    @PostMapping("/inner/ai-runs/{taskId}/complete")
    public Map<String, Object> complete(@PathVariable String taskId, @RequestBody(required = false) String raw) {
        return service.complete(taskId, raw);
    }

    @PostMapping("/inner/ai-runs/{taskId}/fail")
    public Map<String, Object> fail(@PathVariable String taskId, @RequestBody(required = false) String raw) {
        return service.fail(taskId, raw);
    }
}