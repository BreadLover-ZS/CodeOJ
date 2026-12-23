"""9.6 错误码目录与领域异常。"""

from __future__ import annotations

RECOVERABLE_ERROR_CODES = frozenset(
    {
        "AI_MODEL_TIMEOUT",
        "AI_MODEL_UNAVAILABLE",
        "AI_MODEL_RATE_LIMITED",
        "AI_TOOL_TIMEOUT",
        "AI_CONTEXT_UNAVAILABLE",
        "AI_DEPENDENCY_UNAVAILABLE",
        "AI_INTERNAL_ERROR",
    }
)
NON_RECOVERABLE_ERROR_CODES = frozenset(
    {"AI_OUTPUT_INVALID", "AI_BUDGET_EXHAUSTED", "AI_CONTEXT_OVERFLOW"}
)
ALL_ERROR_CODES = RECOVERABLE_ERROR_CODES | NON_RECOVERABLE_ERROR_CODES

MODEL_RETRYABLE_CODES = frozenset({"AI_MODEL_TIMEOUT", "AI_MODEL_UNAVAILABLE", "AI_MODEL_RATE_LIMITED"})


def is_recoverable(code: str) -> bool:
    return code in RECOVERABLE_ERROR_CODES


class PlatformError(Exception):
    """携带 9.6 平台错误码的受控异常。"""

    def __init__(self, code: str, message: str = ""):
        if code not in ALL_ERROR_CODES:
            raise ValueError(f"unknown platform error code: {code}")
        super().__init__(message or code)
        self.code = code
        self.message = message or code


class StaleRunError(Exception):
    """Java 返回 409 AI_STALE_RUN：执行身份已失效，应 ACK 丢弃。"""


class ToolError(Exception):
    """Java 工具调用失败（超时/非法响应/5xx）。"""

    def __init__(self, code: str, message: str = "", status: int | None = None):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.status = status


class ModelError(Exception):
    """sent=False 仅表示可证明请求未发出（连接被拒/DNS 失败），允许 ABORTED 释放预留。"""

    def __init__(self, code: str, message: str = "", retryable: bool = True, sent: bool = True):
        super().__init__(message or code)
        self.code = code
        self.message = message or code
        self.retryable = retryable
        self.sent = sent


class MessageDecodeError(Exception):
    """MQ 消息格式非法或协议版本不支持 → Reject 进 DLQ。"""


class BudgetExhausted(Exception):
    pass


class ResultValidationError(Exception):
    def __init__(self, violations: list[str], message: str = ""):
        super().__init__(message or ",".join(violations))
        self.violations = violations
