package com.codeoj.codeojbackendquestionservice.ai;

/** FAILED 任务对用户展示的固定友好文案（9.6，不透传内部细节）。 */
public final class AiErrorMessages {
    private AiErrorMessages() { }

    public static String userMessage(String errorCode) {
        if (errorCode == null) { return "AI 辅导暂时不可用，请稍后重试"; }
        switch (errorCode) {
            case "AI_OUTPUT_INVALID":
                return "AI 辅导结果生成异常，请稍后重试";
            case "AI_BUDGET_EXHAUSTED":
                return "本次辅导计算额度已用尽，请稍后重试";
            case "AI_CONTEXT_OVERFLOW":
                return "提交代码或上下文过长，暂无法完成本次辅导";
            default:
                return "AI 辅导暂时不可用，请稍后重试";
        }
    }
}