"""Java AI 白名单内部工具客户端（9.2、9.7）：仅使用 X-AI-Inner-Secret。"""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.core.errors import StaleRunError, ToolError

CLAIM_FALSE_REASONS = {"STALE_EVENT", "TERMINAL", "ACTIVE_RUN", "NOT_DUE", "BUDGET_EXHAUSTED"}
INTENTS = {"FIRST", "EXPLAIN", "MORE_HINT"}


def _as_int(value: Any) -> int | None:
    """Java 全局把 Long 序列化为字符串（防止 JS 精度丢失），这里兼容数字与纯数字字符串。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    return None


def _strict_claim(body: Any) -> dict[str, Any]:
    if not isinstance(body, dict) or not isinstance(body.get("claimed"), bool):
        raise ToolError("AI_CONTEXT_UNAVAILABLE", "invalid claim response")
    if not body["claimed"]:
        reason = body.get("reason")
        if reason not in CLAIM_FALSE_REASONS:
            raise ToolError("AI_CONTEXT_UNAVAILABLE", f"invalid claim reason: {reason!r}")
        return {"claimed": False, "reason": reason}
    required = {
        "runId": str,
        "runGeneration": int,
        "allowedHintLevel": int,
        "turnNo": int,
        "intent": str,
        "tokenBudget": int,
        "executionDeadlineAt": str,
    }
    for key, expected in required.items():
        value = body.get(key)
        if not isinstance(value, expected) or isinstance(value, bool):
            raise ToolError("AI_CONTEXT_UNAVAILABLE", f"invalid claim field {key}")
    session_version = _as_int(body.get("sessionVersion"))
    if session_version is None:
        raise ToolError("AI_CONTEXT_UNAVAILABLE", "invalid claim field sessionVersion")
    if body["intent"] not in INTENTS:
        raise ToolError("AI_CONTEXT_UNAVAILABLE", "invalid intent")
    if body["allowedHintLevel"] not in (1, 2, 3):
        raise ToolError("AI_CONTEXT_UNAVAILABLE", "invalid allowedHintLevel")
    return {
        "claimed": True,
        "runId": body["runId"],
        "runGeneration": body["runGeneration"],
        "sessionVersion": session_version,
        "allowedHintLevel": body["allowedHintLevel"],
        "turnNo": body["turnNo"],
        "intent": body["intent"],
        "tokenBudget": body["tokenBudget"],
        "executionDeadlineAt": body["executionDeadlineAt"],
        "traceId": str(body.get("traceId") or ""),
    }


class JavaToolClient:
    def __init__(self, base_url: str, secret: str, timeout_seconds: float = 3.0):
        self.base_url = base_url.rstrip("/")
        self.secret = secret
        self.timeout_seconds = timeout_seconds

    def _headers(self) -> dict[str, str]:
        return {"X-AI-Inner-Secret": self.secret, "Content-Type": "application/json"}

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        started = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
                response = await client.post(f"{self.base_url}{path}", json=payload, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise ToolError("AI_TOOL_TIMEOUT", f"timeout after {time.monotonic() - started:.3f}s") from exc
        except httpx.HTTPError as exc:
            raise ToolError("AI_CONTEXT_UNAVAILABLE", f"http error: {type(exc).__name__}") from exc
        try:
            body = response.json()
        except Exception as exc:
            raise ToolError("AI_CONTEXT_UNAVAILABLE", f"non-json response {response.status_code}") from exc
        if response.status_code == 409 and isinstance(body, dict) and body.get("errorCode") == "AI_STALE_RUN":
            raise StaleRunError("AI_STALE_RUN")
        if response.status_code != 200:
            error_code = body.get("errorCode") if isinstance(body, dict) else None
            raise ToolError(
                "AI_CONTEXT_UNAVAILABLE",
                f"java tool {path} status {response.status_code} {error_code}",
                status=response.status_code,
            )
        if not isinstance(body, dict):
            raise ToolError("AI_CONTEXT_UNAVAILABLE", "unexpected response type")
        return body

    async def claim(self, task_id: str, event_id: str, dispatch_generation: int, trace_id: str) -> dict[str, Any]:
        body = await self._post(
            f"/inner/ai-tasks/{task_id}/claim",
            {"eventId": event_id, "dispatchGeneration": dispatch_generation, "traceId": trace_id},
        )
        return _strict_claim(body)

    async def tutoring_context(self, task_id: str, run_id: str, run_generation: int) -> dict[str, Any]:
        body = await self._post(
            "/inner/ai-tools/tutoring-context",
            {"taskId": task_id, "runId": run_id, "runGeneration": run_generation},
        )
        for key in ("taskId", "task", "question", "submission", "judge"):
            if key not in body:
                raise ToolError("AI_CONTEXT_UNAVAILABLE", f"tutoring-context missing {key}")
        return body

    async def session_context(self, task_id: str, run_id: str, run_generation: int) -> dict[str, Any]:
        body = await self._post(
            "/inner/ai-tools/session-context",
            {"taskId": task_id, "runId": run_id, "runGeneration": run_generation},
        )
        for key in ("sessionId", "sessionVersion", "allowedHintLevel", "intent", "recentMessages"):
            if key not in body:
                raise ToolError("AI_CONTEXT_UNAVAILABLE", f"session-context missing {key}")
        return body

    async def complete(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post(f"/inner/ai-runs/{task_id}/complete", payload)

    async def fail(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._post(f"/inner/ai-runs/{task_id}/fail", payload)
