package com.codeoj.codeojbackendquestionservice.ai;

import com.codeoj.codeojbackendcommon.exception.BusinessException;
import lombok.extern.slf4j.Slf4j;
import org.springframework.core.Ordered;
import org.springframework.core.annotation.Order;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

import java.util.LinkedHashMap;
import java.util.Map;

/** AI 错误包络（9.0）：{"errorCode","message","reason"?}，不透出内部堆栈。 */
final class AiErrorBodies {
    private AiErrorBodies() { }

    static Map<String, Object> of(String errorCode, String message, String reason) {
        Map<String, Object> body = new LinkedHashMap<>();
        body.put("errorCode", errorCode);
        body.put("message", message);
        if (reason != null && !reason.isEmpty()) { body.put("reason", reason); }
        return body;
    }
}

@Slf4j
@RestControllerAdvice(assignableTypes = AiTutoringController.class)
@Order(Ordered.HIGHEST_PRECEDENCE)
class AiTutoringAdvice {
    @ExceptionHandler(AiApiException.class)
    public ResponseEntity<Map<String, Object>> api(AiApiException error) {
        return ResponseEntity.status(error.getHttpStatus())
                .body(AiErrorBodies.of(error.getErrorCode(), error.getMessage(), error.getReason()));
    }

    @ExceptionHandler(BusinessException.class)
    public ResponseEntity<Map<String, Object>> business(BusinessException error) {
        if (error.getCode() == 40100) {
            return ResponseEntity.status(401).body(AiErrorBodies.of("NOT_LOGIN", "未登录", null));
        }
        if (error.getCode() == 40000) {
            return ResponseEntity.status(400).body(AiErrorBodies.of("PARAMS_ERROR", "请求参数错误", null));
        }
        if (error.getCode() == 40101 || error.getCode() == 40300) {
            return ResponseEntity.status(403).body(AiErrorBodies.of("AI_UNAVAILABLE", "无权限", null));
        }
        return ResponseEntity.status(503).body(AiErrorBodies.of("AI_UNAVAILABLE", "AI 辅导服务暂时不可用，请稍后重试", null));
    }

    @ExceptionHandler(RuntimeException.class)
    public ResponseEntity<Map<String, Object>> unavailable(RuntimeException error) {
        log.error("AI tutoring facade unavailable: {}", error.getClass().getName());
        return ResponseEntity.status(503).body(AiErrorBodies.of("AI_UNAVAILABLE", "AI 辅导服务暂时不可用，请稍后重试", null));
    }
}

@Slf4j
@RestControllerAdvice(assignableTypes = {AiInnerController.class, AiAdminController.class})
@Order(Ordered.HIGHEST_PRECEDENCE)
class AiInnerAdvice {
    @ExceptionHandler(AiApiException.class)
    public ResponseEntity<Map<String, Object>> api(AiApiException error) {
        return ResponseEntity.status(error.getHttpStatus())
                .body(AiErrorBodies.of(error.getErrorCode(), error.getMessage(), error.getReason()));
    }

    @ExceptionHandler(BusinessException.class)
    public ResponseEntity<Map<String, Object>> business(BusinessException error) {
        return ResponseEntity.status(400).body(AiErrorBodies.of("PARAMS_ERROR", "请求参数错误", null));
    }

    @ExceptionHandler(RuntimeException.class)
    public ResponseEntity<Map<String, Object>> unavailable(RuntimeException error) {
        log.error("AI inner interface unavailable: {}", error.getClass().getName());
        return ResponseEntity.status(503).body(AiErrorBodies.of("AI_DEPENDENCY_UNAVAILABLE", "依赖暂时不可用", null));
    }
}