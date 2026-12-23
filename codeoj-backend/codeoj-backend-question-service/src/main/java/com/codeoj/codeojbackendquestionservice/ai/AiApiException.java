package com.codeoj.codeojbackendquestionservice.ai;

/**
 * AI 门面/内部接口错误。响应体统一为 {"errorCode":"AI_XXX","message":"...","reason":"可选"}。
 */
public class AiApiException extends RuntimeException {
    private final int httpStatus;
    private final String errorCode;
    private final String reason;

    public AiApiException(int httpStatus, String errorCode, String message) {
        this(httpStatus, errorCode, message, null);
    }

    public AiApiException(int httpStatus, String errorCode, String message, String reason) {
        super(message);
        this.httpStatus = httpStatus;
        this.errorCode = errorCode;
        this.reason = reason;
    }

    public int getHttpStatus() { return httpStatus; }
    public String getErrorCode() { return errorCode; }
    public String getReason() { return reason; }

    public static AiApiException params(String reason) {
        return new AiApiException(400, "PARAMS_ERROR", "请求参数错误", reason);
    }

    public static AiApiException notFound() {
        return new AiApiException(404, "AI_NOT_FOUND", "资源不存在");
    }

    public static AiApiException notLogin() {
        return new AiApiException(401, "NOT_LOGIN", "未登录");
    }

    public static AiApiException disabled() {
        return new AiApiException(503, "AI_DISABLED", "AI 辅导功能暂未开放");
    }

    public static AiApiException unavailable() {
        return new AiApiException(503, "AI_UNAVAILABLE", "AI 辅导服务暂时不可用，请稍后重试");
    }

    public static AiApiException staleRun() {
        return new AiApiException(409, "AI_STALE_RUN", "执行身份已失效");
    }
}