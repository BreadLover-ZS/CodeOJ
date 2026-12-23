"""12.2/12.3 语义小节切分：目标 500 Token、上限 800、重叠 50，chunkId 稳定 UUID。"""

from __future__ import annotations

import hashlib
import re
import uuid
from dataclasses import dataclass

from app.core.tokens import TokenCounter

CHUNK_NAMESPACE = uuid.UUID("6f0d2d1e-3c1a-5c2e-9a11-0c0de0e10001")


@dataclass
class Chunk:
    chunk_id: str
    chunk_no: int
    content: str
    token_count: int
    content_hash: str


def _split_sections(text: str) -> list[str]:
    parts = re.split(r"(?m)^(?=##\s)", text.strip())
    sections = [part.strip() for part in parts if part.strip()]
    return sections or [text.strip()]


def _split_long(section: str, counter: TokenCounter, max_tokens: int, overlap: int) -> list[str]:
    if counter.count(section) <= max_tokens:
        return [section]
    lines = [line for line in section.splitlines() if line.strip()]
    pieces: list[str] = []
    current: list[str] = []
    for line in lines:
        candidate = "\n".join(current + [line])
        if current and counter.count(candidate) > max_tokens:
            pieces.append("\n".join(current))
            if overlap > 0:
                tail: list[str] = []
                tokens = 0
                for old in reversed(current):
                    old_tokens = counter.count(old)
                    if tokens + old_tokens > overlap:
                        break
                    tail.insert(0, old)
                    tokens += old_tokens
                current = tail
            else:
                current = []
        current.append(line)
    if current:
        pieces.append("\n".join(current))
    return pieces


def chunk_document(
    document_id: str,
    document_version: int,
    text: str,
    counter: TokenCounter,
    *,
    max_tokens: int = 800,
    overlap_tokens: int = 50,
) -> list[Chunk]:
    chunks: list[Chunk] = []
    chunk_no = 0
    for section in _split_sections(text):
        for piece in _split_long(section, counter, max_tokens, overlap_tokens):
            content = piece.strip()
            if not content:
                continue
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
            chunk_id = str(uuid.uuid5(CHUNK_NAMESPACE, f"{document_id}:{document_version}:{chunk_no}:{digest}"))
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    chunk_no=chunk_no,
                    content=content,
                    token_count=counter.count(content),
                    content_hash=digest,
                )
            )
            chunk_no += 1
    return chunks
