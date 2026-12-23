"""9.3 结构化结果校验（Python 侧）：Schema、级别、内容策略、引用成员与泄露检查。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.agent import content_policy
from app.agent.canonical import canonical_result_json, normalize_result

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
MAX_RESULT_BYTES = 16 * 1024
LEAK_MARKERS = (
    "X-AI-Inner-Secret",
    "AI_INNER_AUTH_SECRET",
    "SYSTEM_PROMPT_INTERNAL",
    "hidden-input",
    "hidden-output",
    "SECRET_STANDARD_ANSWER",
)


@dataclass
class ValidationResult:
    ok: bool
    result: dict[str, Any] | None = None
    violations: list[str] = field(default_factory=list)
    citation_invalid: int = 0
    repairable: bool = True


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def extract_json(content: str) -> dict[str, Any] | None:
    text = (content or "").strip()
    if text.startswith("```"):
        match = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
        if match:
            text = match.group(1).strip()
    try:
        value = json.loads(text)
    except Exception:
        return None
    return value if isinstance(value, dict) else None


def validate_result(
    raw: Any,
    allowed_hint_level: int,
    allowed_citations: set[tuple[str, int, str]] | None = None,
    *,
    allowed_texts: list[str] | None = None,
) -> ValidationResult:
    violations: list[str] = []
    if not isinstance(raw, dict):
        return ValidationResult(False, violations=["SCHEMA:RESULT_OBJECT_REQUIRED"], repairable=True)

    def text_field(name: str, min_len: int, max_len: int) -> str | None:
        value = raw.get(name)
        if not isinstance(value, str):
            violations.append(f"SCHEMA:INVALID_FIELD:{name}")
            return None
        normalized = value.strip()
        if len(normalized) < min_len:
            violations.append(f"SCHEMA:FIELD_LENGTH:{name}")
            return None
        if len(normalized) > max_len:
            violations.append(f"SCHEMA:FIELD_LENGTH:{name}")
            return None
        return normalized

    diagnosis = text_field("diagnosis", 1, 600)
    hint = text_field("hint", 1, 1200)
    follow_up = text_field("followUpQuestion", 0, 300)
    limitations = text_field("limitations", 1, 300)
    hint_level = raw.get("hintLevel")
    if not _is_int(hint_level):
        violations.append("SCHEMA:INVALID_HINT_LEVEL")
    elif hint_level != allowed_hint_level:
        violations.append("HINT_LEVEL_MISMATCH")

    points = raw.get("knowledgePoints")
    if not isinstance(points, list):
        violations.append("SCHEMA:INVALID_KNOWLEDGE_POINTS")
        points = []
    normalized_points: list[str] = []
    for point in points:
        if not isinstance(point, str):
            violations.append("SCHEMA:INVALID_KNOWLEDGE_POINT")
            continue
        normalized = point.strip()
        if len(normalized) > 40:
            violations.append("SCHEMA:KNOWLEDGE_POINT_TOO_LONG")
        if normalized not in normalized_points:
            normalized_points.append(normalized)
    if len(normalized_points) > 6:
        violations.append("SCHEMA:TOO_MANY_KNOWLEDGE_POINTS")

    citations_raw = raw.get("citations")
    if not isinstance(citations_raw, list):
        violations.append("SCHEMA:INVALID_CITATIONS")
        citations_raw = []
    if len(citations_raw) > 4:
        violations.append("SCHEMA:TOO_MANY_CITATIONS")
    citation_invalid = 0
    citations: list[dict[str, Any]] = []
    for item in citations_raw:
        if not isinstance(item, dict):
            violations.append("SCHEMA:INVALID_CITATION")
            continue
        document_id = item.get("documentId")
        document_version = item.get("documentVersion")
        chunk_id = item.get("chunkId")
        title = item.get("title")
        if not isinstance(document_id, str) or not (1 <= len(document_id.strip()) <= 64):
            violations.append("SCHEMA:INVALID_CITATION")
            continue
        if not _is_int(document_version) or document_version < 1:
            violations.append("SCHEMA:INVALID_DOCUMENT_VERSION")
            continue
        if not isinstance(chunk_id, str) or not UUID_RE.match(chunk_id.strip()):
            violations.append("SCHEMA:INVALID_CHUNK_ID")
            continue
        if not isinstance(title, str) or not (1 <= len(title.strip()) <= 200):
            violations.append("SCHEMA:INVALID_CITATION")
            continue
        citation = {
            "documentId": document_id.strip(),
            "documentVersion": document_version,
            "chunkId": chunk_id.strip(),
            "title": title.strip(),
        }
        if allowed_citations is not None:
            key = (citation["documentId"], citation["documentVersion"], citation["chunkId"])
            if key not in allowed_citations:
                citation_invalid += 1
                violations.append("CITATION_INVALID")
                continue
        citations.append(citation)

    retrieval_degraded = raw.get("retrievalDegraded")
    template_degraded = raw.get("templateDegraded")
    if not isinstance(retrieval_degraded, bool):
        violations.append("SCHEMA:INVALID_RETRIEVAL_DEGRADED")
        retrieval_degraded = False
    if not isinstance(template_degraded, bool):
        violations.append("SCHEMA:INVALID_TEMPLATE_DEGRADED")
        template_degraded = False
    if retrieval_degraded and citations:
        violations.append("SCHEMA:CITATIONS_NOT_ALLOWED_WHEN_DEGRADED")

    normalized = {
        "diagnosis": diagnosis or "",
        "hintLevel": hint_level if _is_int(hint_level) else 0,
        "hint": hint or "",
        "knowledgePoints": normalized_points,
        "citations": citations,
        "followUpQuestion": follow_up if follow_up is not None else "",
        "limitations": limitations or "",
        "retrievalDegraded": retrieval_degraded,
        "templateDegraded": template_degraded,
    }
    canonical = canonical_result_json(normalized)
    if len(canonical.encode("utf-8")) > MAX_RESULT_BYTES:
        violations.append("SCHEMA:RESULT_TOO_LARGE")
    for code in content_policy.violations(
        allowed_hint_level if isinstance(allowed_hint_level, int) else 0,
        [normalized["diagnosis"], normalized["hint"], normalized["followUpQuestion"], normalized["limitations"]],
    ):
        violations.append(f"CONTENT_POLICY:{code}")
    haystack = canonical
    for marker in LEAK_MARKERS:
        if marker and marker in haystack:
            violations.append("LEAK:SENSITIVE_CONTENT")
            break
    for allowed_text in allowed_texts or []:
        if allowed_text and allowed_text in haystack:
            violations.append("LEAK:HIDDEN_CONTEXT")
            break

    return ValidationResult(
        ok=not violations,
        result=normalize_result(normalized) if not violations else None,
        violations=violations,
        citation_invalid=citation_invalid,
        repairable=True,
    )


def has_fabricated_citation(violations: list[str]) -> bool:
    return any(v.startswith("CITATION_INVALID") for v in violations)
