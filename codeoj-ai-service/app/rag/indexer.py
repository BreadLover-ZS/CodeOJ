"""12.2/12.5 知识入库：contentHash 去重、新版本集合、抽样验证后原子切换别名。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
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


async def load_verify_queries(
    knowledge_dir: Path,
    embedder: EmbeddingClient,
    document_ids: set[str],
    min_queries: int = 10,
) -> list[tuple[str, list[float], str]]:
    """读取 knowledge/verify_queries.json 并编码为 (query, vector, expectedDocumentId)。"""
    path = knowledge_dir / "verify_queries.json"
    if not path.exists():
        raise ValueError(f"缺少抽样验证查询文件：{path}（12.2/12.5 要求 ≥10 条固定查询）")
    payload = json.loads(path.read_text(encoding="utf-8"))
    queries = payload.get("queries") if isinstance(payload, dict) else None
    if not isinstance(queries, list) or len(queries) < min_queries:
        raise ValueError(f"抽样验证查询必须 ≥{min_queries} 条（12.2/12.5 门禁）")
    texts: list[str] = []
    expected: list[str] = []
    for item in queries:
        if not isinstance(item, dict):
            raise ValueError("抽样验证查询格式错误")
        text = str(item.get("query") or "").strip()
        document_id = str(item.get("expectedDocumentId") or "").strip()
        if not text or document_id not in document_ids:
            raise ValueError(f"抽样验证查询无效：{item}")
        texts.append(text)
        expected.append(document_id)
    vectors = await embedder.embed(texts)
    if len(vectors) != len(texts):
        raise ValueError("抽样验证查询 Embedding 数量不匹配")
    return [(text, vector, document_id) for text, vector, document_id in zip(texts, vectors, expected)]


def _planned_points(doc: SourceDocument, chunks: list[Chunk], index_version: str) -> list[VectorPoint]:
    return [
        VectorPoint(
            id=chunk.chunk_id,
            vector=[],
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
        for chunk in chunks
    ]


def _point_signature(point: VectorPoint) -> tuple[Any, ...]:
    payload = point.payload or {}
    return (
        str(point.id),
        str(payload.get("documentId", "")),
        int(payload.get("documentVersion", 0) or 0),
        int(payload.get("chunkNo", 0) or 0),
        str(payload.get("language", "")),
        tuple(str(tag) for tag in (payload.get("tags") or [])),
        str(payload.get("title", "")),
        str(payload.get("content", "")),
        str(payload.get("reviewStatus", "")),
        str(payload.get("indexVersion", "")),
    )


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

    def _verify(self, collection: str, index_version: str,
                verify_queries: list[tuple[str, list[float], str]]) -> list[str]:
        errors: list[str] = []
        for text, vector, expected_document_id in verify_queries:
            hits = self.store.search(
                collection, vector, 5,
                {"reviewStatus": "APPROVED", "indexVersion": index_version},
            )
            if not any(
                str((hit.payload or {}).get("documentId", "")) == expected_document_id
                for hit in hits
            ):
                errors.append(f"抽样检索未命中预期文档: {text} -> {expected_document_id}")
        return errors

    async def build(
        self,
        documents: list[SourceDocument],
        index_version: str,
        *,
        session: Session | None = None,
        verify_queries: list[tuple[str, list[float], str]] | None = None,
        min_verify_queries: int = 10,
    ) -> dict[str, Any]:
        """构建新物理集合 knowledge_v{n}；抽样验证通过后才切换别名，失败保留旧别名并清理新集合。

        约束（12.5 故障隔离）：
        - 已生效的活动版本视作不可变：同版本重复构建只允许与现有集合完全一致的幂等复用，
          任何文档变更都要求提升 indexVersion；验证失败不会改动活动集合。
        - DB 中 reviewStatus=REVOKED 的文档优先级高于 manifest 的 APPROVED，重建时自动跳过；
          重新启用必须显式调用 reapprove_document。
        """
        collection = f"knowledge_{index_version}"
        verify_queries = verify_queries or []
        base = {"collection": collection, "skippedRevoked": []}
        if len(verify_queries) < min_verify_queries:
            return {**base, "ok": False, "documents": [],
                    "errors": [f"抽样验证查询不足 {min_verify_queries} 条（12.2/12.5 门禁）"]}
        revoked_ids: set[str] = set()
        if session is not None:
            revoked_ids = set(
                session.execute(
                    select(KnowledgeDocument.documentId).where(KnowledgeDocument.reviewStatus == "REVOKED")
                ).scalars()
            )
        plans: list[tuple[SourceDocument, list[Chunk]]] = []
        skipped_revoked: list[str] = []
        for doc in documents:
            if doc.review_status != "APPROVED":
                continue
            if doc.document_id in revoked_ids:
                skipped_revoked.append(doc.document_id)
                continue
            chunks = chunk_document(
                doc.document_id,
                doc.document_version,
                doc.content,
                self.counter,
                max_tokens=self.chunk_max_tokens,
                overlap_tokens=self.chunk_overlap_tokens,
            )
            plans.append((doc, chunks))
        base["skippedRevoked"] = sorted(skipped_revoked)
        if not plans:
            return {**base, "ok": False, "documents": [], "errors": ["没有 APPROVED 文档可入库"]}

        active = self.store.alias_collection(self.alias)
        target_active = active == collection
        if target_active:
            # 活动版本不可变：只允许与当前活动集合逐点一致的幂等复用，禁止任何原地写入。
            existing = {_point_signature(point) for point in self.store.list_points(collection)}
            planned = {
                _point_signature(point)
                for doc, chunks in plans
                for point in _planned_points(doc, chunks, index_version)
            }
            if existing != planned:
                return {**base, "ok": False, "documents": [],
                        "errors": ["INDEX_VERSION_ACTIVE_MISMATCH: 索引版本已生效且内容不一致，请提升 indexVersion 后重建"]}
            errors = self._verify(collection, index_version, verify_queries)
            if errors:
                return {**base, "ok": False, "documents": [doc.document_id for doc, _ in plans],
                        "errors": ["INDEX_VERSION_VERIFY_FAILED"] + errors}
            return {**base, "ok": True, "reused": True, "documents": [doc.document_id for doc, _ in plans],
                    "errors": [], "verified": len(verify_queries)}

        if self.store.collection_exists(collection):
            # 上次失败残留的非活动集合：清理后重建，保证同一版本重复构建不产生脏向量。
            self.store.delete_collection(collection)
        self.store.ensure_collection(collection, self.dimension)
        indexed_docs: list[str] = []
        pending_rows: list[tuple[SourceDocument, list[Chunk]]] = []
        errors: list[str] = []
        try:
            for doc, chunks in plans:
                vectors = await self.embedder.embed([c.content for c in chunks])
                if len(vectors) != len(chunks):
                    raise RuntimeError(f"文档 {doc.document_id} Embedding 数量与分块数量不一致")
                points = _planned_points(doc, chunks, index_version)
                for point, vector in zip(points, vectors):
                    point.vector = vector
                self.store.upsert(collection, points)
                # 同文档只保留最新 APPROVED 版本
                self.store.delete_old_versions(collection, doc.document_id, doc.document_version)
                indexed_docs.append(doc.document_id)
                pending_rows.append((doc, chunks))
            errors = self._verify(collection, index_version, verify_queries)
        except Exception:
            if self.store.collection_exists(collection):
                self.store.delete_collection(collection)
            raise
        if errors:
            if self.store.collection_exists(collection):
                self.store.delete_collection(collection)
            return {**base, "ok": False, "documents": indexed_docs, "errors": errors}
        try:
            if session is not None:
                for doc, chunks in pending_rows:
                    self._record_db(session, doc, chunks, index_version)
                session.flush()
            self.store.switch_alias(self.alias, collection)
        except Exception as exc:
            if session is not None:
                session.rollback()
            if self.store.collection_exists(collection):
                self.store.delete_collection(collection)
            return {**base, "ok": False, "documents": indexed_docs,
                    "errors": [f"别名切换失败: {exc}"]}
        return {**base, "ok": True, "documents": indexed_docs, "errors": [], "verified": len(verify_queries)}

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

    def reapprove_document(self, document_id: str, reviewer: str, session: Session) -> bool:
        """显式重新审核：清除持久化的 REVOKED 状态；未调用前 manifest 的 APPROVED 不会重新入库。"""
        if not reviewer or not reviewer.strip():
            raise ValueError("reviewer 不能为空")
        record = session.get(KnowledgeDocument, document_id)
        if record is None:
            return False
        now = utcnow()
        record.reviewStatus = "APPROVED"
        record.reviewer = reviewer.strip()
        record.effectiveAt = now
        record.updatedAt = now
        session.flush()
        return True
