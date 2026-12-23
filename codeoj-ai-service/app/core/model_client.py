"""OpenAI-compatible 模型客户端，隔离供应商返回结构（6）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.core.errors import ModelError


@dataclass
class ModelResponse:
    content: str
    model: str
    input_tokens: int | None
    output_tokens: int | None
    usage_present: bool
    http_status: int | None = None


class ModelClient(Protocol):
    model_name: str

    async def complete(
        self, messages: list[dict[str, str]], *, max_tokens: int, timeout: float, purpose: str
    ) -> ModelResponse:  # pragma: no cover - protocol
        ...


class OpenAIChatClient:
    """单次 HTTP 尝试；网络/限流重试由 Agent 图在独立预算预留下编排（8.6）。"""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        max_retries: int = 0,
        backoff_seconds: float = 0.5,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model_name = model_name
        # 保留字段兼容配置；实际重试必须由调用方在每次尝试前重新预留预算。
        self.max_retries = max(0, max_retries)
        self.backoff_seconds = backoff_seconds

    async def _post(self, payload: dict[str, Any], timeout: float) -> httpx.Response:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                return await client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ModelError("AI_MODEL_UNAVAILABLE", f"connect failed: {exc}", retryable=True, sent=False) from exc
        except httpx.TimeoutException as exc:
            raise ModelError("AI_MODEL_TIMEOUT", f"timeout: {exc}", retryable=True, sent=True) from exc
        except httpx.HTTPError as exc:
            raise ModelError("AI_MODEL_UNAVAILABLE", f"http error: {exc}", retryable=True, sent=True) from exc

    async def complete(
        self, messages: list[dict[str, str]], *, max_tokens: int, timeout: float, purpose: str
    ) -> ModelResponse:
        payload = {
            "model": self.model_name,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        response = await self._post(payload, timeout)
        if response.status_code == 429:
            raise ModelError("AI_MODEL_RATE_LIMITED", "rate limited", retryable=True, sent=True)
        if response.status_code >= 500:
            raise ModelError(
                "AI_MODEL_UNAVAILABLE", f"status {response.status_code}", retryable=True, sent=True
            )
        if response.status_code >= 400:
            raise ModelError(
                "AI_MODEL_UNAVAILABLE", f"status {response.status_code}", retryable=False, sent=True
            )
        try:
            body = response.json()
            content = body["choices"][0]["message"]["content"]
        except Exception as exc:
            raise ModelError(
                "AI_MODEL_UNAVAILABLE", "malformed provider response", retryable=False, sent=True
            ) from exc
        usage = body.get("usage") or {}
        input_tokens = usage.get("prompt_tokens")
        output_tokens = usage.get("completion_tokens")
        usage_present = isinstance(input_tokens, int) and isinstance(output_tokens, int)
        return ModelResponse(
            content=content if isinstance(content, str) else "",
            model=str(body.get("model") or self.model_name),
            input_tokens=input_tokens if usage_present else None,
            output_tokens=output_tokens if usage_present else None,
            usage_present=usage_present,
            http_status=response.status_code,
        )
