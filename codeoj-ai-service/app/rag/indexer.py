"""12.2/12.5 知识入库：contentHash 去重、新版本集合、抽样验证后原子切换别名。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.core.tokens import TokenCounter
from app.models.db import KnowledgeChunk, KnowledgeDocument
from app.rag.chunker import Chunk, chunk_document
from app.rag.embedder import EmbeddingClient
from app.rag.vector_store import VectorPoint, VectorStore


@dataclass
class SourceDocument:
    document_id: str
    title: str
    source: str
    language: str
    tags: list[str]
    document_version: int
    content_hash: str
    content: str
    review_status: str = "DRAFT"
    reviewer: str | None = None


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_manifest(knowledge_dir: Path) -> list[SourceDocument]:
    manifest_path = knowledge_dir / "manifest.json"
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    documents: list[SourceDocument] = []
    for entry in data.get("documents", []):
        body = (knowledge_dir / entry["file"]).read_text(encoding="utf-8").strip()
        documents.append(
            SourceDocument(
                document_id=str(entry["documentId"]),
                title=str(entry["title"]),
                source=str(entry["source"]),
                language=str(entry["language"]),
                tags=list(entry.get("tags") or []),
                document_version=int(entry.get("documentVersion") or 1),
                content_hash=sha256_text(body),
                content=body,
                review_status=str(entry.get("reviewStatus") or "DRAFT"),
                reviewer=entry.get("reviewer"),
            )
        )
    return documents


class KnowledgeIndexer:
    def __init__(
        self,
        *,
        store: VectorStore,
        embedder: EmbeddingClient,
        counter: TokenCounter,
        alias: str,
        dimension: int = 1024,
        chunk_max_tokens: int = 800,
        chunk_overlap_tokens: int = 50,
    ):
        self.store = store
        self.embedder = embedder
        self.counter = counter
        self.alias = alias
        self.dimension = dimension
        self.chunk_max_tokens = chunk_max_tokens
        self.chunk_overlap_tokens = chunk_overlap_tokens

    async def build(
        self,
        documents: list[SourceDocument],
        index_version: str,
        *,
        session: Session | None = None,
        verify_query: tuple[str, list[float]] | None = None,
    ) -> dict[str, Any]:
        """构建新物理集合 knowledge_v{n}；校验通过后切换别名，失败保留旧别名。"""
        collection = f"knowledge_{index_version}"
        self.store.ensure_collection(collection, self.dimension)
        indexed_docs: list[str] = []
        errors: list[str] = []
        for doc in documents:
            if doc.review_status != "APPROVED":
                continue
            chunks: list[Chunk] = chunk_document(
                doc.document_id,
                doc.document_version,
                doc.content,
                self.counter,
                max_tokens=self.chunk_max_tokens,
                overlap_tokens=self.chunk_overlap_tokens,
            )
            vectors = await self.embedder.embed([c.content for c in chunks])
            points = [
                VectorPoint(
                    id=chunk.chunk_id,
                    vector=vector,
                    payload={
                        "documentId": doc.document_id,
                        "documentVersion": doc.document_version,
                        "chunkNo": chunk.chunk_no,
                        "language": doc.language,
                        "tags": doc.tags,
                        "title": doc.title,
                        "content": chunk.content,
                        "reviewStatus": doc.review_status,
                        "indexVersion": index_version,
                    },
                )
                for chunk, vector in zip(chunks, vectors)
            ]
            self.store.upsert(collection, points)
            # 同文档只保留最新 APPROVED 版本
            self.store.delete_old_versions(collection, doc.document_id, doc.document_version)
            indexed_docs.append(doc.document_id)
            if session is not None:
                self._record_db(session, doc, chunks, index_version)
        if indexed_docs and verify_query is not None:
            text, vector = verify_query
            hits = self.store.search(collection, vector, 1, {"reviewStatus": "APPROVED", "indexVersion": index_version})
            if not hits:
                errors.append(f"抽样检索失败: {text}")
        if errors:
            return {"ok": False, "collection": collection, "errors": errors, "documents": indexed_docs}
        if indexed_docs:
            self.store.switch_alias(self.alias, collection)
        if session is not None:
            session.flush()
        return {"ok": True, "collection": collection, "errors": [], "documents": indexed_docs}

    def _record_db(self, session: Session, doc: SourceDocument, chunks: list[Chunk], index_version: str) -> None:
        now: datetime = utcnow()
        existing = session.get(KnowledgeDocument, doc.document_id)
        if existing is None:
            existing = KnowledgeDocument(
                documentId=doc.document_id,
                createdAt=now,
                updatedAt=now,
                title=doc.title,
                source=doc.source,
                language=doc.language,
                tags=json.dumps(doc.tags, ensure_ascii=False),
                documentVersion=doc.document_version,
                contentHash=doc.content_hash,
                reviewStatus=doc.review_status,
                reviewer=doc.reviewer,
                effectiveAt=now,
                indexedVersion=index_version,
            )
            session.add(existing)
        else:
            existing.title = doc.title
            existing.source = doc.source
            existing.language = doc.language
            existing.tags = json.dumps(doc.tags, ensure_ascii=False)
            existing.documentVersion = doc.document_version
            existing.contentHash = doc.content_hash
            existing.reviewStatus = doc.review_status
            existing.reviewer = doc.reviewer
            existing.effectiveAt = existing.effectiveAt or now
            existing.indexedVersion = index_version
            existing.updatedAt = now
        for chunk in chunks:
            chunk_row = session.get(KnowledgeChunk, chunk.chunk_id)
            if chunk_row is None:
                session.add(
                    KnowledgeChunk(
                        chunkId=chunk.chunk_id,
                        documentId=doc.document_id,
                        documentVersion=doc.document_version,
                        chunkNo=chunk.chunk_no,
                        content=chunk.content,
                        tokenCount=chunk.token_count,
                        contentHash=chunk.content_hash,
                    )
                )

    def revoke_document(self, document_id: str, session: Session | None = None) -> None:
        """12.5 知识撤销：立即从活动集合删除全部向量并置 REVOKED（幂等）。"""
        collection = self.store.alias_collection(self.alias)
        if collection:
            self.store.delete_document(collection, document_id)
        if session is not None:
            record = session.get(KnowledgeDocument, document_id)
            if record is not None:
                record.reviewStatus = "REVOKED"
                record.updatedAt = utcnow()
                session.flush()
