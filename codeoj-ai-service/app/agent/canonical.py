"""规范化 JSON 与摘要算法（9.5，与 Java 侧共享测试向量）。"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any

RESULT_FIELDS = (
    "diagnosis",
    "hintLevel",
    "hint",
    "knowledgePoints",
    "citations",
    "followUpQuestion",
    "limitations",
    "retrievalDegraded",
    "templateDegraded",
)
CITATION_FIELDS = ("documentId", "documentVersion", "chunkId", "title")


def normalize_str(value: str) -> str:
    """Unicode NFC + 去除首尾空白。"""
    return unicodedata.normalize("NFC", value).strip()


def _compact_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _normalize_citation(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "documentId": normalize_str(str(raw.get("documentId", ""))),
        "documentVersion": int(raw.get("documentVersion", 0)),
        "chunkId": normalize_str(str(raw.get("chunkId", ""))),
        "title": normalize_str(str(raw.get("title", ""))),
    }


def normalize_result(result: dict[str, Any]) -> dict[str, Any]:
    """按 9.5 白名单与固定顺序重建结果（未知字段丢弃）。"""
    points: list[str] = []
    for item in result.get("knowledgePoints") or []:
        normalized = normalize_str(str(item))
        if normalized not in points:
            points.append(normalized)
    citations = [_normalize_citation(item) for item in (result.get("citations") or [])]
    citations.sort(key=lambda c: (c["documentId"], c["chunkId"]))
    return {
        "diagnosis": normalize_str(str(result.get("diagnosis", ""))),
        "hintLevel": int(result.get("hintLevel", 0)),
        "hint": normalize_str(str(result.get("hint", ""))),
        "knowledgePoints": points,
        "citations": citations,
        "followUpQuestion": normalize_str(str(result.get("followUpQuestion", ""))),
        "limitations": normalize_str(str(result.get("limitations", ""))),
        "retrievalDegraded": bool(result.get("retrievalDegraded", False)),
        "templateDegraded": bool(result.get("templateDegraded", False)),
    }


def canonical_result_json(result: dict[str, Any]) -> str:
    return _compact_dumps(normalize_result(result))


def canonical_combined_json(result: dict[str, Any], history_summary: str | None) -> str:
    summarized = None if history_summary is None else normalize_str(history_summary)
    combined = {
        "result": normalize_result(result),
        "sessionUpdate": {"historySummary": summarized},
    }
    return _compact_dumps(combined)


def canonical_digest(result: dict[str, Any], history_summary: str | None) -> str:
    payload = canonical_combined_json(result, history_summary).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def request_hash_first(submission_id: str) -> str:
    payload = {"type": "FIRST", "submissionId": submission_id}
    return hashlib.sha256(_compact_dumps(payload).encode("utf-8")).hexdigest()


def request_hash_follow_up(session_id: str, intent: str, content: str) -> str:
    payload = {
        "type": "FOLLOW_UP",
        "sessionId": session_id,
        "intent": intent,
        "content": normalize_str(content),
    }
    return hashlib.sha256(_compact_dumps(payload).encode("utf-8")).hexdigest()
