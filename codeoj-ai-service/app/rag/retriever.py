"""12.3 检索参数与判定：TopK 8、阈值 0.60、同文档 ≤2、上下文 ≤4 片段且 ≤3000 Token。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from app.core.tokens import TokenCounter
from app.rag.embedder import EmbeddingClient
from app.rag.vector_store import VectorStore


@dataclass
class RetrievedChunk:
    chunk_id: str
    document_id: str
    document_version: int
    title: str
    content: str
    score: float
    language: str
    index_version: str

    def citation(self) -> dict[str, Any]:
        return {
            "documentId": self.document_id,
            "documentVersion": self.document_version,
            "chunkId": self.chunk_id,
            "title": self.title,
        }

    def ref(self) -> dict[str, Any]:
        return {
            "documentId": self.document_id,
            "documentVersion": self.document_version,
            "chunkId": self.chunk_id,
            "score": round(self.score, 4),
        }


@dataclass
class SearchResult:
    chunks: list[RetrievedChunk] = field(default_factory=list)
    degraded: bool = False
    reason: str | None = None


class KnowledgeRetriever:
    def __init__(
        self,
        *,
        embedder: EmbeddingClient,
        store: VectorStore,
        alias: str,
        counter: TokenCounter,
        top_k: int = 8,
        threshold: float = 0.60,
        max_per_document: int = 2,
        max_chunks: int = 4,
        max_context_tokens: int = 3000,
        timeout_seconds: float = 3.0,
    ):
        self.embedder = embedder
        self.store = store
        self.alias = alias
        self.counter = counter
        self.top_k = top_k
        self.threshold = threshold
        self.max_per_document = max_per_document
        self.max_chunks = max_chunks
        self.max_context_tokens = max_context_tokens
        self.timeout_seconds = timeout_seconds

    async def search(self, query: str, language: str = "java", index_version: str | None = None) -> SearchResult:
        query = (query or "").strip()[:200]
        if not query:
            return SearchResult(degraded=True, reason="EMPTY_QUERY")
        try:
            return await asyncio.wait_for(
                self._search(query, language, index_version), timeout=self.timeout_seconds
            )
        except Exception as exc:  # 超时/向量库不可用 → 降级为无引用回答
            return SearchResult(degraded=True, reason=type(exc).__name__)

    @staticmethod
    def _version_from_collection(collection: str | None) -> str | None:
        prefix = "knowledge_"
        if collection and collection.startswith(prefix):
            version = collection[len(prefix):].strip()
            return version or None
        return None

    def active_index_version(self) -> str | None:
        """当前活动别名指向的索引版本（knowledge_v{n} → v{n}），供 run 记录与检索过滤复用。"""
        return self._version_from_collection(self.store.alias_collection(self.alias))

    async def _search(self, query: str, language: str, index_version: str | None) -> SearchResult:
        collection = self.store.alias_collection(self.alias)
        if not collection:
            return SearchResult(degraded=True, reason="ALIAS_MISSING")
        vectors = await self.embedder.embed([query])
        if not vectors:
            return SearchResult(degraded=True, reason="EMBEDDING_EMPTY")
        query_filter: dict[str, Any] = {
            "language": ["java", "general"],
            "reviewStatus": "APPROVED",
        }
        # 12.3 查询期强制过滤 indexVersion=当前别名版本；未显式传入时从活动集合名推导。
        effective_version = index_version or self._version_from_collection(collection)
        if effective_version:
            query_filter["indexVersion"] = effective_version
        raw = self.store.search(collection, vectors[0], self.top_k, query_filter)
        eligible = [p for p in raw if p.score >= self.threshold]
        eligible.sort(key=lambda p: p.score, reverse=True)

        per_doc: dict[str, int] = {}
        selected: list[RetrievedChunk] = []
        used_tokens = 0
        for point in eligible:
            payload = point.payload
            document_id = str(payload.get("documentId", ""))
            if not document_id:
                continue
            if per_doc.get(document_id, 0) >= self.max_per_document:
                continue
            content = str(payload.get("content", ""))
            tokens = self.counter.count(content)
            if used_tokens + tokens > self.max_context_tokens:
                continue
            chunk = RetrievedChunk(
                chunk_id=point.id,
                document_id=document_id,
                document_version=int(payload.get("documentVersion", 1)),
                title=str(payload.get("title", document_id)),
                content=content,
                score=float(point.score),
                language=str(payload.get("language", "general")),
                index_version=str(payload.get("indexVersion", "")),
            )
            selected.append(chunk)
            per_doc[document_id] = per_doc.get(document_id, 0) + 1
            used_tokens += tokens
            if len(selected) >= self.max_chunks:
                break
        degraded = len(selected) == 0
        return SearchResult(
            chunks=selected,
            degraded=degraded,
            reason="NO_RELEVANT_KNOWLEDGE" if degraded else None,
        )
