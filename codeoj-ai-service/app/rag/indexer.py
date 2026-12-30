"""12.2/12.5 知识入库：contentHash 去重、新版本集合、抽样验证后原子切换别名。"""

from __future__ import annotations

import hashlib
import json
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy import text as sql_text
from sqlalchemy.orm import Session

from app.core.timeutil import utcnow
from app.core.tokens import TokenCounter
from app.models.db import KnowledgeChunk, KnowledgeDocument
from app.rag.chunker import Chunk, chunk_document
from app.rag.embedder import EmbeddingClient
from app.rag.vector_store import AliasQueryError, VectorPoint, VectorStore

PUBLISH_LOCK_NAME = "codeoj_ai_knowledge_publish"
_PROCESS_PUBLISH_LOCK = threading.Lock()


class PublishLockError(RuntimeError):
    """无法获取知识发布/撤销协调锁。"""


class DocumentRevokedError(RuntimeError):
    """持久化写入时发现文档已被撤销。"""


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


def _embedding_text(doc: SourceDocument, chunk: Chunk) -> str:
    """检索向量使用“文档标题 + 分块正文”的上下文文本；分块原文仍按 content 存储与引用。"""
    return f"{doc.title}\n{chunk.content}"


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

    def _revoked_ids(
        self,
        session: Session | None,
        doc_ids: set[str] | None = None,
        *,
        for_update: bool = False,
    ) -> set[str]:
        if session is None:
            return set()
        if doc_ids is not None:
            if not doc_ids:
                return set()
            stmt = select(KnowledgeDocument.documentId, KnowledgeDocument.reviewStatus).where(
                KnowledgeDocument.documentId.in_(sorted(doc_ids))
            )
            if for_update:
                stmt = stmt.with_for_update()
            rows = session.execute(stmt).all()
            return {row[0] for row in rows if row[1] == "REVOKED"}
        rows = session.execute(
            select(KnowledgeDocument.documentId).where(KnowledgeDocument.reviewStatus == "REVOKED")
        ).scalars()
        return set(rows)

    @contextmanager
    def _publish_lock(self, session: Session | None):
        """构建发布与撤销的跨进程/进程内互斥：MySQL 用 GET_LOCK，SQLite 用进程锁。"""
        if session is not None and session.get_bind().dialect.name == "mysql":
            lock_conn = session.get_bind().connect()
            try:
                acquired = lock_conn.execute(
                    sql_text("SELECT GET_LOCK(:name, :timeout)"),
                    {"name": PUBLISH_LOCK_NAME, "timeout": 15},
                ).scalar()
                lock_conn.commit()
                if int(acquired or 0) != 1:
                    raise PublishLockError("无法获取知识发布锁，可能存在并发索引发布/撤销")
                try:
                    yield
                finally:
                    try:
                        lock_conn.execute(
                            sql_text("SELECT RELEASE_LOCK(:name)"), {"name": PUBLISH_LOCK_NAME}
                        )
                        lock_conn.commit()
                    except Exception:
                        lock_conn.rollback()
            finally:
                lock_conn.close()
            return
        if not _PROCESS_PUBLISH_LOCK.acquire(timeout=15):
            raise PublishLockError("无法获取知识发布锁，可能存在并发索引发布/撤销")
        try:
            yield
        finally:
            _PROCESS_PUBLISH_LOCK.release()

    def _alias_resolution(self, collection: str) -> str:
        """异常后确认别名实际指向：target / other / unknown。"""
        try:
            current = self.store.alias_collection(self.alias)
        except Exception:
            return "unknown"
        return "target" if current == collection else "other"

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
        - DB 中 reviewStatus=REVOKED 的文档优先级高于 manifest 的 APPROVED；发布前在协调锁内
          再次 FOR UPDATE 校验撤销状态，避免构建期间的管理员撤销被覆盖。
        - 别名查询异常与别名缺失严格区分：查询失败时返回 ALIAS_QUERY_FAILED，绝不删除任何集合。
        - 别名切换异常先核对实际指向：已生效则按成功提交；确认未生效才清理新集合；无法确认时保留集合待人工核对。
        """
        collection = f"knowledge_{index_version}"
        verify_queries = verify_queries or []
        base: dict[str, Any] = {"collection": collection, "skippedRevoked": []}
        if len(verify_queries) < min_verify_queries:
            return {**base, "ok": False, "documents": [],
                    "errors": [f"抽样验证查询不足 {min_verify_queries} 条（12.2/12.5 门禁）"]}
        try:
            revoked_ids = self._revoked_ids(session)
        except Exception as exc:
            if session is not None:
                session.rollback()
            return {**base, "ok": False, "documents": [], "errors": [f"REVOKED_QUERY_FAILED: {exc}"]}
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

        try:
            active = self.store.alias_collection(self.alias)
        except AliasQueryError as exc:
            return {**base, "ok": False, "documents": [], "errors": [f"ALIAS_QUERY_FAILED: {exc}"]}

        if active == collection:
            # 活动版本不可变：在发布锁内复验撤销状态，只允许与当前活动集合逐点一致的只读幂等复用。
            try:
                with self._publish_lock(session):
                    revoked_now = self._revoked_ids(
                        session, {doc.document_id for doc, _ in plans}, for_update=True
                    )
                    if revoked_now:
                        skipped_revoked = sorted(set(skipped_revoked) | revoked_now)
                        plans = [(doc, chunks) for doc, chunks in plans if doc.document_id not in revoked_now]
                        base["skippedRevoked"] = skipped_revoked
                    if not plans:
                        return {**base, "ok": False, "documents": [], "errors": ["没有 APPROVED 文档可入库"]}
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
                    if session is not None:
                        for doc, chunks in plans:
                            self._record_db(session, doc, chunks, index_version)
                        session.flush()
                        session.commit()
                    return {**base, "ok": True, "reused": True,
                            "documents": [doc.document_id for doc, _ in plans],
                            "errors": [], "verified": len(verify_queries)}
            except DocumentRevokedError as exc:
                if session is not None:
                    session.rollback()
                return {**base, "ok": False, "documents": [],
                        "errors": [f"DOCUMENT_REVOKED_DURING_BUILD: {exc}"]}
            except PublishLockError as exc:
                if session is not None:
                    session.rollback()
                return {**base, "ok": False, "documents": [], "errors": [f"PUBLISH_LOCK_FAILED: {exc}"]}
            except Exception as exc:
                if session is not None:
                    session.rollback()
                return {**base, "ok": False, "documents": [],
                        "errors": [f"REUSE_PUBLISH_FAILED: {exc}"]}

        if self.store.collection_exists(collection):
            # 上次失败残留的非活动集合：清理后重建，保证同一版本重复构建不产生脏向量。
            self.store.delete_collection(collection)
        self.store.ensure_collection(collection, self.dimension)
        indexed_docs: list[str] = []
        pending_rows: list[tuple[SourceDocument, list[Chunk]]] = []
        errors: list[str] = []
        try:
            for doc, chunks in plans:
                vectors = await self.embedder.embed([_embedding_text(doc, c) for c in chunks])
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

        # 发布临界区：与撤销互斥；切换前重新校验撤销状态，切换异常先确认实际指向再决定清理。
        try:
            with self._publish_lock(session):
                revoked_now = self._revoked_ids(
                    session, {doc.document_id for doc, _ in pending_rows}, for_update=True
                )
                if revoked_now:
                    for doc_id in revoked_now:
                        self.store.delete_document(collection, doc_id)
                    pending_rows = [
                        (doc, chunks) for doc, chunks in pending_rows if doc.document_id not in revoked_now
                    ]
                    indexed_docs = [doc_id for doc_id in indexed_docs if doc_id not in revoked_now]
                    skipped_revoked = sorted(set(skipped_revoked) | revoked_now)
                    base["skippedRevoked"] = skipped_revoked
                    if not pending_rows:
                        self.store.delete_collection(collection)
                        return {**base, "ok": False, "documents": [], "errors": ["构建期间文档已被全部撤销"]}
                    # 移除构建期间被撤销的文档后重新抽样验证，避免发布缺失文档的索引。
                    errors = self._verify(collection, index_version, verify_queries)
                    if errors:
                        self.store.delete_collection(collection)
                        return {**base, "ok": False, "documents": indexed_docs,
                                "errors": ["REVOKED_DURING_BUILD_VERIFY_FAILED"] + errors}
                if session is not None:
                    for doc, chunks in pending_rows:
                        self._record_db(session, doc, chunks, index_version)
                    session.flush()
                switch_error: Exception | None = None
                try:
                    self.store.switch_alias(self.alias, collection)
                except Exception as exc:
                    switch_error = exc
                if switch_error is not None:
                    resolution = self._alias_resolution(collection)
                    if resolution == "unknown":
                        if session is not None:
                            session.rollback()
                        return {**base, "ok": False, "documents": indexed_docs,
                                "collectionRetained": True,
                                "errors": [f"ALIAS_SWITCH_UNCERTAIN: {switch_error}"]}
                    if resolution != "target":
                        if session is not None:
                            session.rollback()
                        if self.store.collection_exists(collection):
                            self.store.delete_collection(collection)
                        return {**base, "ok": False, "documents": indexed_docs,
                                "errors": [f"别名切换失败: {switch_error}"]}
                    # 别名实际已指向新集合（如响应丢失）：按成功处理，禁止清理刚生效的集合。
                try:
                    if session is not None:
                        session.commit()
                except Exception as exc:
                    if session is not None:
                        session.rollback()
                    return {**base, "ok": False, "documents": indexed_docs,
                            "collectionRetained": True,
                            "errors": [f"DB_COMMIT_FAILED_AFTER_ALIAS_SWITCH: {exc}"]}
                result: dict[str, Any] = {
                    **base, "ok": True, "documents": indexed_docs, "errors": [],
                    "verified": len(verify_queries),
                }
                if switch_error is not None:
                    result["aliasConfirmedAfterError"] = True
                return result
        except DocumentRevokedError as exc:
            if session is not None:
                session.rollback()
            if self.store.collection_exists(collection):
                self.store.delete_collection(collection)
            return {**base, "ok": False, "documents": indexed_docs,
                    "errors": [f"DOCUMENT_REVOKED_DURING_BUILD: {exc}"]}
        except PublishLockError as exc:
            if session is not None:
                session.rollback()
            if self.store.collection_exists(collection):
                self.store.delete_collection(collection)
            return {**base, "ok": False, "documents": indexed_docs,
                    "errors": [f"PUBLISH_LOCK_FAILED: {exc}"]}
        except Exception as exc:
            if session is not None:
                session.rollback()
            resolution = self._alias_resolution(collection)
            if resolution == "other" and self.store.collection_exists(collection):
                self.store.delete_collection(collection)
            return {**base, "ok": False, "documents": indexed_docs,
                    **({"collectionRetained": True} if resolution != "other" else {}),
                    "errors": [f"PUBLISH_FAILED: {exc}"]}

    def _record_db(self, session: Session, doc: SourceDocument, chunks: list[Chunk], index_version: str) -> None:
        now: datetime = utcnow()
        existing = session.get(KnowledgeDocument, doc.document_id)
        if existing is not None and existing.reviewStatus == "REVOKED":
            raise DocumentRevokedError(doc.document_id)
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
        """12.5 知识撤销：在发布锁内先删活动向量、再提交 REVOKED，查询/删除失败不落库（保持可重试）。"""
        with self._publish_lock(session):
            collection = self.store.alias_collection(self.alias)  # 查询失败抛 AliasQueryError，DB 不变
            if collection:
                self.store.delete_document(collection, document_id)
            if session is not None:
                record = session.get(KnowledgeDocument, document_id)
                if record is not None:
                    record.reviewStatus = "REVOKED"
                    record.updatedAt = utcnow()
                    session.flush()
                session.commit()

    def reapprove_document(self, document_id: str, reviewer: str, session: Session) -> bool:
        """显式重新审核：清除持久化的 REVOKED 状态；未调用前 manifest 的 APPROVED 不会重新入库。"""
        if not reviewer or not reviewer.strip():
            raise ValueError("reviewer 不能为空")
        with self._publish_lock(session):
            record = session.get(KnowledgeDocument, document_id)
            if record is None:
                return False
            now = utcnow()
            record.reviewStatus = "APPROVED"
            record.reviewer = reviewer.strip()
            record.effectiveAt = now
            record.updatedAt = now
            session.flush()
            session.commit()
            return True
