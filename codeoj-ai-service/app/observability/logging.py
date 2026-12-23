"""观测：JSON 结构化脱敏日志与轻量指标计数。"""

from __future__ import annotations

import json
import logging
import re
from collections import Counter
from typing import Any

SENSITIVE_PATTERNS = [
    re.compile(r"X-AI-Inner-Secret[^\n]*", re.IGNORECASE),
    re.compile(r"AI_INNER_AUTH_SECRET[^\n]*", re.IGNORECASE),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]+"),
    re.compile(r"sk-[A-Za-z0-9]{8,}"),
]


def redact(text: str) -> str:
    result = text or ""
    for pattern in SENSITIVE_PATTERNS:
        result = pattern.sub("[REDACTED]", result)
    return result


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
        }
        for key in ("taskId", "runId", "traceId", "eventId", "node", "justification"):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        return json.dumps(payload, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    root = logging.getLogger("codeoj.ai")
    root.setLevel(level.upper())
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    root.handlers = [handler]
    root.propagate = False


class Metrics:
    """进程内指标：计数器 + 毫秒级计时摘要，/metrics 以 JSON 暴露（14.3）。"""

    def __init__(self) -> None:
        self.counters: Counter[str] = Counter()
        self.timings: dict[str, dict[str, float]] = {}

    def inc(self, name: str, value: int = 1) -> None:
        self.counters[name] += value

    def observe(self, name: str, value_ms: float) -> None:
        entry = self.timings.setdefault(name, {"count": 0.0, "sum_ms": 0.0, "max_ms": 0.0})
        v = float(value_ms)
        entry["count"] += 1
        entry["sum_ms"] += v
        if v > entry["max_ms"]:
            entry["max_ms"] = v

    def reset(self) -> None:
        self.counters.clear()
        self.timings.clear()

    def snapshot(self) -> dict[str, int | float]:
        out: dict[str, int | float] = dict(self.counters)
        for name, entry in self.timings.items():
            out[f"{name}_count"] = int(entry["count"])
            out[f"{name}_sum_ms"] = round(entry["sum_ms"], 3)
            out[f"{name}_avg_ms"] = round(entry["sum_ms"] / entry["count"], 3) if entry["count"] else 0.0
            out[f"{name}_max_ms"] = round(entry["max_ms"], 3)
        return out


metrics = Metrics()
