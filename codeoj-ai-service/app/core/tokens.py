"""Token 计数（11.4、8.6）：预算预留必须使用可证明上界，禁止 bytes/3。"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class InputEstimate:
    tokens: int
    mode: str  # TOKENIZER / BYTE_BOUND


class TokenCounter:
    """模型 Tokenizer 计数；DeepSeek V4 使用官方离线词表，其余编码使用 tiktoken。"""

    def __init__(self, encoding_name: str, margin_tokens: int = 256):
        if not encoding_name:
            raise ValueError("model_tokenizer 未配置")

        self._deepseek_tokenizer = None
        self._encoding = None
        if encoding_name == "deepseek_v4":
            from tokenizers import Tokenizer

            resource = Path(__file__).with_name("tokenizers") / "deepseek_v4.json"
            try:
                self._deepseek_tokenizer = Tokenizer.from_file(str(resource))
            except Exception as exc:
                raise ValueError(f"无法加载 Tokenizer {encoding_name}: {exc}") from exc
            self._name = encoding_name
        else:
            import tiktoken

            try:
                self._encoding = tiktoken.get_encoding(encoding_name)
            except Exception as exc:  # pragma: no cover - 依赖本地缓存
                raise ValueError(f"无法加载 Tokenizer {encoding_name}: {exc}") from exc
            self._name = self._encoding.name
        self.margin_tokens = margin_tokens

    @property
    def name(self) -> str:
        return self._name

    def count(self, text: str) -> int:
        if self._deepseek_tokenizer is not None:
            return len(self._deepseek_tokenizer.encode(text or "", add_special_tokens=False).ids)
        return len(self._encoding.encode(text or "", disallowed_special=()))

    def count_messages(self, payload: Any) -> int:
        """对完整渲染后的请求载荷（messages/tools 序列化 + chat template 余量）计数。"""
        rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        return self.count(rendered) + self.margin_tokens

    def estimate_reservation_input(self, payload: Any) -> InputEstimate:
        """8.6 可证明上界：首选 Tokenizer 精确计数；不可用时 UTF-8 字节数（每 Token ≥1 字节）。"""
        rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        try:
            return InputEstimate(self.count(rendered) + self.margin_tokens, "TOKENIZER")
        except Exception:  # pragma: no cover - 应急兜底
            return InputEstimate(len(rendered.encode("utf-8")) + self.margin_tokens, "BYTE_BOUND")
