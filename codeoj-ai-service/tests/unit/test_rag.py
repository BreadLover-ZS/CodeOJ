"""12. RAG：切片、入库、检索过滤/阈值/去重/降级/撤销。"""

from __future__ import annotations

import pytest

from app.core.tokens import TokenCounter
from app.rag.chunker import chunk_document
from app.rag.indexer import KnowledgeIndexer, SourceDocument, load_manifest
from app.rag.retriever import KnowledgeRetriever
from app.rag.vector_store import (
    AliasQueryError,
    InMemoryVectorStore,
    QdrantVectorStore,
    ScoredPoint,
    VectorPoint,
)


class KeywordEmbedder:
    """测试用确定性 Embedding：维度对应关键词组。"""

    KEYWORDS = ("多组输入", "复杂度", "越界")

    def __init__(self, dimension: int = 4):
        self.dimension = dimension

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors = []
        for text in texts:
            vec = [0.0] * self.dimension
            for index, keyword in enumerate(self.KEYWORDS):
                if keyword[:2] in text:
                    vec[index] = 1.0
            if not any(vec):
                vec[-1] = 1.0
            vectors.append(vec)
        return vectors


async def make_verify_queries(embedder, pairs: list[tuple[str, str]]) -> list[tuple[str, list[float], str]]:
    """把 (query, expectedDocumentId) 扩展/编码为 >=10 条验证查询。"""
    texts = [text for text, _ in pairs]
    expected = [doc_id for _, doc_id in pairs]
    while len(texts) < 10:
        idx = len(texts) % len(pairs)
        texts.append(pairs[idx][0] + f" #{len(texts)}")
        expected.append(pairs[idx][1])
    vectors = await embedder.embed(texts)
    return [(text, vector, doc_id) for text, vector, doc_id in zip(texts, vectors, expected)]


def make_doc(document_id: str, title: str, content: str, language: str = "java", version: int = 1) -> SourceDocument:
    import hashlib

    return SourceDocument(
        document_id=document_id,
        title=title,
        source="test",
        language=language,
        tags=["test"],
        document_version=version,
        content_hash=hashlib.sha256(content.encode("utf-8")).hexdigest(),
        content=content,
        review_status="APPROVED",
        reviewer="tester",
    )


@pytest.fixture()
def counter() -> TokenCounter:
    return TokenCounter("cl100k_base", 16)


def test_chunker_splits_sections_and_long_text_stably(counter):
    text = "# 标题\n\n## 小节一\n多组输入需要循环读取。\n\n## 小节二\n" + "\n".join(
        f"第{i}行：循环内需要重置状态并检查边界条件。" for i in range(80)
    )
    chunks = chunk_document("doc-1", 1, text, counter, max_tokens=80, overlap_tokens=10)
    assert len(chunks) >= 2
    assert all(chunk.token_count <= 160 for chunk in chunks)
    again = chunk_document("doc-1", 1, text, counter, max_tokens=80, overlap_tokens=10)
    assert [c.chunk_id for c in chunks] == [c.chunk_id for c in again]
    assert len({c.chunk_id for c in chunks}) == len(chunks)


def test_project_knowledge_manifest_is_reviewed_and_parseable(counter):
    from pathlib import Path

    docs = load_manifest(Path(__file__).resolve().parents[2] / "knowledge")
    assert len(docs) >= 4
    assert all(doc.review_status == "APPROVED" for doc in docs)
    assert all(doc.content.strip() for doc in docs)
    total_chunks = sum(len(chunk_document(d.document_id, d.document_version, d.content, counter)) for d in docs)
    assert total_chunks >= len(docs)


def test_project_verify_queries_meet_gate():
    import json
    from pathlib import Path

    knowledge = Path(__file__).resolve().parents[2] / "knowledge"
    docs = load_manifest(knowledge)
    payload = json.loads((knowledge / "verify_queries.json").read_text(encoding="utf-8"))
    queries = payload["queries"]
    assert len(queries) >= 10
    ids = {doc.document_id for doc in docs}
    assert all(item["query"].strip() and item["expectedDocumentId"] in ids for item in queries)


@pytest.mark.asyncio
async def test_indexer_builds_new_collection_switches_alias_and_is_idempotent(engine, counter):
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    store = InMemoryVectorStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    docs = [
        make_doc("doc-multi", "多组输入", "## 读取\n多组输入使用 while 循环读取直到结束。\n## 状态\n每组数据重置状态。"),
        make_doc("doc-tle", "复杂度", "## 复杂度\n估算循环次数与复杂度，避免超时。"),
        make_doc("doc-draft", "草稿", "未审核内容", version=1),
    ]
    docs[2].review_status = "DRAFT"
    verify_v1 = await make_verify_queries(
        embedder, [("多组输入 检索", "doc-multi"), ("复杂度 检索", "doc-tle")]
    )
    with session_scope() as session:
        result = await indexer.build(docs, "v1", session=session, verify_queries=verify_v1)
    assert result["ok"] is True
    assert result["collection"] == "knowledge_v1"
    assert result["verified"] >= 10
    assert store.alias_collection("knowledge_active") == "knowledge_v1"
    assert "doc-draft" not in result["documents"]
    first_count = len(store.collections["knowledge_v1"])
    assert first_count >= 2

    with session_scope() as session:
        stored_docs = session.query(KnowledgeDocument).all()
        assert {d.documentId for d in stored_docs} == {"doc-multi", "doc-tle"}
        assert all(d.indexedVersion == "v1" for d in stored_docs)
    # 重复构建同一版本：相同 point id 幂等 upsert，不产生重复向量
    with session_scope() as session:
        await indexer.build(docs[:2], "v1", session=session, verify_queries=verify_v1)
    assert len(store.collections["knowledge_v1"]) == first_count

    # 新版本：旧版本文档向量被删除
    updated = make_doc("doc-multi", "多组输入", "## 读取\n新版说明：多组输入循环读取。", version=2)
    verify_v2 = await make_verify_queries(embedder, [("多组输入 版本2", "doc-multi")])
    with session_scope() as session:
        await indexer.build([updated], "v2", session=session, verify_queries=verify_v2)
    v2_points = store.collections["knowledge_v2"].values()
    assert all(p.payload["documentVersion"] == 2 for p in v2_points)
    assert store.alias_collection("knowledge_active") == "knowledge_v2"


@pytest.mark.asyncio
async def test_indexer_requires_verification_and_keeps_old_alias_on_failure(counter):
    store = InMemoryVectorStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    docs = [make_doc("doc-multi", "多组输入", "## 读取\n多组输入循环读取。")]
    insufficient = await indexer.build(docs, "v1", verify_queries=[("多组输入", [1.0, 0, 0, 0], "doc-multi")])
    assert insufficient["ok"] is False
    assert store.collection_exists("knowledge_v1") is False
    assert store.alias_collection("knowledge_active") is None

    good = await make_verify_queries(embedder, [("多组输入", "doc-multi")])
    built = await indexer.build(docs, "v1", verify_queries=good)
    assert built["ok"] is True
    # 新版本抽样验证未命中预期文档：失败并清理新集合，旧别名继续服务
    wrong = await make_verify_queries(embedder, [("多组输入", "doc-not-exist")])
    failed = await indexer.build(docs, "v2", verify_queries=wrong)
    assert failed["ok"] is False and failed["errors"]
    assert store.collection_exists("knowledge_v2") is False
    assert store.alias_collection("knowledge_active") == "knowledge_v1"


@pytest.mark.asyncio
async def test_retriever_threshold_filters_dedupe_and_budget(counter):
    store = InMemoryVectorStore()
    embedder = KeywordEmbedder()

    def point(cid: str, doc: str, language: str, review: str, text: str, vector: list[float], index="v1", version=1):
        return VectorPoint(
            cid, vector,
            {"documentId": doc, "documentVersion": version, "chunkNo": 0, "language": language,
             "title": f"标题-{doc}", "content": text, "reviewStatus": review, "indexVersion": index},
        )

    store.ensure_collection("knowledge_v1", 4)
    store.upsert("knowledge_v1", [
        point("c1", "doc-a", "java", "APPROVED", "多组输入读取", [1.0, 0, 0, 0]),
        point("c2", "doc-a", "java", "APPROVED", "多组输入状态", [1.0, 0, 0, 0]),
        point("c3", "doc-a", "java", "APPROVED", "多组输入边界", [1.0, 0, 0, 0]),
        point("c4", "doc-b", "java", "APPROVED", "复杂度分析", [0.0, 1.0, 0, 0]),
        point("c5", "doc-c", "python", "APPROVED", "多组输入", [1.0, 0, 0, 0]),
        point("c6", "doc-d", "java", "REVOKED", "多组输入", [1.0, 0, 0, 0]),
        point("c7", "doc-e", "java", "APPROVED", "旧版本多组输入", [1.0, 0, 0, 0], index="v0"),
        point("c8", "doc-f", "general", "APPROVED", "多组输入通用", [0.8, 0.6, 0, 0]),
    ])
    store.switch_alias("knowledge_active", "knowledge_v1")
    retriever = KnowledgeRetriever(
        embedder=embedder, store=store, alias="knowledge_active", counter=counter,
        top_k=8, threshold=0.60, max_per_document=2, max_chunks=4, max_context_tokens=3000, timeout_seconds=2.0,
    )
    result = await retriever.search("多组输入", language="java", index_version="v1")
    ids = [c.chunk_id for c in result.chunks]
    assert result.degraded is False
    # doc-a 只保留 2 个片段；doc-b 低于阈值；doc-c 语言不符；doc-d 已撤销；doc-e 索引版本不符
    assert ids.count("c1") + ids.count("c2") + ids.count("c3") == 2
    assert "c4" not in ids and "c5" not in ids and "c6" not in ids and "c7" not in ids
    # general 文档以 0.8 余弦过阈值
    assert "c8" in ids
    assert all(c.score >= 0.60 for c in result.chunks)
    # 未显式传入 index_version 时也必须按活动别名版本过滤（knowledge_v1 → v1）
    implicit = await retriever.search("多组输入", language="java")
    assert retriever.active_index_version() == "v1"
    assert "c7" not in [c.chunk_id for c in implicit.chunks]
    assert "c8" in [c.chunk_id for c in implicit.chunks]

    # 阈值边界：0.8 低于 0.85 时被过滤
    strict = KnowledgeRetriever(
        embedder=embedder, store=store, alias="knowledge_active", counter=counter,
        top_k=8, threshold=0.85, max_per_document=2, max_chunks=4,
    )
    strict_result = await strict.search("多组输入", language="java", index_version="v1")
    assert all(c.document_id == "doc-a" for c in strict_result.chunks)


@pytest.mark.asyncio
async def test_retriever_degrades_on_missing_alias_or_store_failure(counter):
    class BrokenStore(InMemoryVectorStore):
        def search(self, collection, vector, limit, query_filter):
            raise RuntimeError("qdrant down")

    embedder = KeywordEmbedder()
    empty_store = InMemoryVectorStore()
    retriever = KnowledgeRetriever(embedder=embedder, store=empty_store, alias="knowledge_active", counter=counter)
    missing = await retriever.search("多组输入")
    assert missing.degraded is True and missing.chunks == [] and missing.reason == "ALIAS_MISSING"

    broken = BrokenStore()
    broken.ensure_collection("knowledge_v1", 4)
    broken.switch_alias("knowledge_active", "knowledge_v1")
    retriever2 = KnowledgeRetriever(embedder=embedder, store=broken, alias="knowledge_active", counter=counter)
    failed = await retriever2.search("多组输入")
    assert failed.degraded is True and failed.chunks == [] and failed.reason == "RuntimeError"

    class AliasTimeoutStore(InMemoryVectorStore):
        def alias_collection(self, alias):
            raise AliasQueryError("alias query timeout")

    alias_timeout = KnowledgeRetriever(
        embedder=embedder, store=AliasTimeoutStore(), alias="knowledge_active", counter=counter
    )
    timed_out = await alias_timeout.search("多组输入")
    assert timed_out.degraded is True and timed_out.chunks == []
    assert timed_out.reason == "AliasQueryError"

    class NoResultStore(InMemoryVectorStore):
        def search(self, collection, vector, limit, query_filter):
            return [ScoredPoint("x", 0.10, {"documentId": "d", "content": "低相关"})]

    low_store = NoResultStore()
    low_store.ensure_collection("knowledge_v1", 4)
    low_store.switch_alias("knowledge_active", "knowledge_v1")
    low = KnowledgeRetriever(embedder=embedder, store=low_store, alias="knowledge_active", counter=counter)
    no_hit = await low.search("多组输入")
    assert no_hit.degraded is True and no_hit.chunks == []


@pytest.mark.asyncio
async def test_active_version_rebuild_failure_never_mutates_active_collection(engine, counter):
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    store = InMemoryVectorStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    documents = [make_doc("doc-multi", "多组输入", "## 读取\n版本1 多组输入循环读取。", version=1)]
    verify_v1 = await make_verify_queries(embedder, [("多组输入", "doc-multi")])
    with session_scope() as session:
        first = await indexer.build(documents, "v1", session=session, verify_queries=verify_v1)
    assert first["ok"] is True
    before = {pid: dict(point.payload) for pid, point in store.collections["knowledge_v1"].items()}

    # 场景 A：同 indexVersion 下文档变更为 v2 → 必须拒绝且活动集合逐点不变
    changed = [make_doc("doc-multi", "多组输入", "## 读取\n版本2 多组输入循环读取。", version=2)]
    with session_scope() as session:
        mismatch = await indexer.build(changed, "v1", session=session, verify_queries=verify_v1)
    assert mismatch["ok"] is False
    assert any("INDEX_VERSION_ACTIVE_MISMATCH" in error for error in mismatch["errors"])
    assert store.alias_collection("knowledge_active") == "knowledge_v1"
    assert {pid: dict(p.payload) for pid, p in store.collections["knowledge_v1"].items()} == before
    with session_scope() as session:
        stored = session.get(KnowledgeDocument, "doc-multi")
        assert stored.documentVersion == 1 and stored.indexedVersion == "v1"

    # 场景 B：同内容但抽样验证失败 → 同样不得写入或切换
    wrong = await make_verify_queries(embedder, [("多组输入", "doc-not-exist")])
    with session_scope() as session:
        verify_failed = await indexer.build(documents, "v1", session=session, verify_queries=wrong)
    assert verify_failed["ok"] is False
    assert any("INDEX_VERSION_VERIFY_FAILED" in error for error in verify_failed["errors"])
    assert store.alias_collection("knowledge_active") == "knowledge_v1"
    assert {pid: dict(p.payload) for pid, p in store.collections["knowledge_v1"].items()} == before

    # 完全一致的重复构建才是幂等复用（不产生新写入）
    with session_scope() as session:
        reused = await indexer.build(documents, "v1", session=session, verify_queries=verify_v1)
    assert reused["ok"] is True and reused["reused"] is True
    assert {pid: dict(p.payload) for pid, p in store.collections["knowledge_v1"].items()} == before


@pytest.mark.asyncio
async def test_revoked_document_never_revived_by_rebuild_until_explicit_reapproval(engine, counter):
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    store = InMemoryVectorStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    docs = [
        make_doc("doc-multi", "多组输入", "## 读取\n多组输入循环读取。"),
        make_doc("doc-tle", "复杂度", "## 优化\n复杂度分析降低时间复杂度。"),
    ]
    verify_both = await make_verify_queries(
        embedder, [("多组输入", "doc-multi"), ("复杂度", "doc-tle")]
    )
    with session_scope() as session:
        built = await indexer.build(docs, "v1", session=session, verify_queries=verify_both)
    assert built["ok"] is True

    with session_scope() as session:
        indexer.revoke_document("doc-multi", session=session)
        assert session.get(KnowledgeDocument, "doc-multi").reviewStatus == "REVOKED"
    assert all(
        p.payload["documentId"] != "doc-multi" for p in store.collections["knowledge_v1"].values()
    )

    # 原 manifest 仍为 APPROVED，用新版本重建也不得让已撤销内容重新入库
    verify_tle = await make_verify_queries(embedder, [("复杂度", "doc-tle")])
    with session_scope() as session:
        rebuilt = await indexer.build(docs, "v2", session=session, verify_queries=verify_tle)
    assert rebuilt["ok"] is True
    assert rebuilt["skippedRevoked"] == ["doc-multi"]
    assert rebuilt["documents"] == ["doc-tle"]
    assert store.alias_collection("knowledge_active") == "knowledge_v2"
    assert all(
        p.payload["documentId"] == "doc-tle" for p in store.collections["knowledge_v2"].values()
    )
    with session_scope() as session:
        assert session.get(KnowledgeDocument, "doc-multi").reviewStatus == "REVOKED"
        assert session.get(KnowledgeDocument, "doc-tle").reviewStatus == "APPROVED"

    # 只有显式重新审核后才能恢复
    with session_scope() as session:
        assert indexer.reapprove_document("doc-multi", "reviewer-b", session) is True
    with session_scope() as session:
        reapproved = await indexer.build(docs, "v3", session=session, verify_queries=verify_both)
    assert reapproved["ok"] is True
    assert set(reapproved["documents"]) == {"doc-multi", "doc-tle"}
    assert set(reapproved["skippedRevoked"]) == set()
    with session_scope() as session:
        record = session.get(KnowledgeDocument, "doc-multi")
        assert record.reviewStatus == "APPROVED"


@pytest.mark.asyncio
async def test_revoke_document_removes_vectors_and_marks_db(engine, counter):
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    store = InMemoryVectorStore()
    indexer = KnowledgeIndexer(
        store=store, embedder=KeywordEmbedder(), counter=counter, alias="knowledge_active", dimension=4,
    )
    docs = [make_doc("doc-1", "多组输入", "## 读取\n多组输入循环读取。")]
    verify = await make_verify_queries(KeywordEmbedder(), [("多组输入", "doc-1")])
    with session_scope() as session:
        await indexer.build(docs, "v1", session=session, verify_queries=verify)
    assert store.collections["knowledge_v1"]
    with session_scope() as session:
        indexer.revoke_document("doc-1", session=session)
    assert store.collections["knowledge_v1"] == {}
    with session_scope() as session:
        record = session.get(KnowledgeDocument, "doc-1")
        assert record.reviewStatus == "REVOKED"
    # 幂等
    with session_scope() as session:
        indexer.revoke_document("doc-1", session=session)


def test_qdrant_adapter_uses_global_alias_scan_and_atomic_typed_switch():
    from qdrant_client import models

    class FakeQdrantClient:
        def __init__(self):
            self.aliases = [
                models.AliasDescription(alias_name="knowledge_active", collection_name="knowledge_v1")
            ]
            self.operations = None

        def get_aliases(self):
            return models.CollectionsAliasesResponse(aliases=list(self.aliases))

        def update_collection_aliases(self, change_aliases_operations):
            self.operations = list(change_aliases_operations)
            self.aliases = [
                models.AliasDescription(alias_name="knowledge_active", collection_name="knowledge_v2")
            ]
            return True

    fake = FakeQdrantClient()
    store = QdrantVectorStore.__new__(QdrantVectorStore)
    store.client = fake
    assert store.alias_collection("knowledge_active") == "knowledge_v1"
    store.switch_alias("knowledge_active", "knowledge_v2")
    assert len(fake.operations) == 2
    assert isinstance(fake.operations[0], models.DeleteAliasOperation)
    assert isinstance(fake.operations[1], models.CreateAliasOperation)
    assert fake.operations[1].create_alias.collection_name == "knowledge_v2"
    assert fake.operations[1].create_alias.alias_name == "knowledge_active"
    assert store.alias_collection("knowledge_active") == "knowledge_v2"
    # 已指向目标集合时不重复操作
    store.switch_alias("knowledge_active", "knowledge_v2")
    assert len(fake.operations) == 2


@pytest.mark.asyncio
async def test_alias_query_failure_never_deletes_active_collection_or_marks_revoked(engine, counter):
    """P1：查询活动别名超时必须与别名缺失区分，不得误删活动集合或造成 DB/向量不一致。"""
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    class FlakyAliasStore(InMemoryVectorStore):
        fail_alias_query = False

        def alias_collection(self, alias):
            if self.fail_alias_query:
                raise AliasQueryError("get_aliases timeout")
            return super().alias_collection(alias)

    store = FlakyAliasStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    docs = [make_doc("doc-multi", "多组输入", "## 读取\n版本1 多组输入循环读取。", version=1)]
    verify_v1 = await make_verify_queries(embedder, [("多组输入", "doc-multi")])
    with session_scope() as session:
        built = await indexer.build(docs, "v1", session=session, verify_queries=verify_v1)
    assert built["ok"] is True
    before = {pid: dict(p.payload) for pid, p in store.collections["knowledge_v1"].items()}

    # 同版本重建期间查询别名失败：必须返回明确错误，活动集合与别名保持完好
    store.fail_alias_query = True
    with session_scope() as session:
        failed = await indexer.build(docs, "v1", session=session, verify_queries=verify_v1)
    assert failed["ok"] is False
    assert any("ALIAS_QUERY_FAILED" in error for error in failed["errors"])
    assert "knowledge_v1" in store.collections
    assert {pid: dict(p.payload) for pid, p in store.collections["knowledge_v1"].items()} == before

    # 撤销期间查询别名失败：抛错且 DB 保持 APPROVED、向量保持可检索，运算符可安全重试
    with session_scope() as session:
        with pytest.raises(AliasQueryError):
            indexer.revoke_document("doc-multi", session=session)
        assert session.get(KnowledgeDocument, "doc-multi").reviewStatus == "APPROVED"
    assert any(p.payload["documentId"] == "doc-multi" for p in store.collections["knowledge_v1"].values())

    store.fail_alias_query = False
    assert store.alias_collection("knowledge_active") == "knowledge_v1"
    # 别名恢复可查询后，重试撤销成功且 DB/向量一致
    with session_scope() as session:
        indexer.revoke_document("doc-multi", session=session)
        assert session.get(KnowledgeDocument, "doc-multi").reviewStatus == "REVOKED"
    assert not any(p.payload["documentId"] == "doc-multi" for p in store.collections["knowledge_v1"].values())


@pytest.mark.asyncio
async def test_switch_alias_response_lost_treats_effective_switch_as_success(engine, counter):
    """P1：switch_alias 已生效但响应丢失，不得清理刚生效的新集合，按成功提交 DB。"""
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    class LostResponseStore(InMemoryVectorStore):
        def __init__(self):
            super().__init__()
            self.lose_next_switch_response = False

        def switch_alias(self, alias, collection):
            super().switch_alias(alias, collection)
            if self.lose_next_switch_response:
                self.lose_next_switch_response = False
                raise TimeoutError("alias switch response lost")

    store = LostResponseStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    docs_v1 = [make_doc("doc-multi", "多组输入", "## 读取\n版本1 多组输入循环读取。", version=1)]
    verify_v1 = await make_verify_queries(embedder, [("多组输入", "doc-multi")])
    with session_scope() as session:
        assert (await indexer.build(docs_v1, "v1", session=session, verify_queries=verify_v1))["ok"]

    docs_v2 = [make_doc("doc-multi", "多组输入", "## 读取\n版本2 多组输入循环读取。", version=2)]
    store.lose_next_switch_response = True
    with session_scope() as session:
        result = await indexer.build(docs_v2, "v2", session=session, verify_queries=verify_v1)
    assert result["ok"] is True
    assert result["aliasConfirmedAfterError"] is True
    assert store.alias_collection("knowledge_active") == "knowledge_v2"
    assert "knowledge_v2" in store.collections
    assert any(p.payload["documentVersion"] == 2 for p in store.collections["knowledge_v2"].values())
    with session_scope() as session:
        stored = session.get(KnowledgeDocument, "doc-multi")
        assert stored.documentVersion == 2 and stored.indexedVersion == "v2"


@pytest.mark.asyncio
async def test_switch_alias_failure_branches_never_delete_unconfirmed_or_active_collection(engine, counter):
    """P1：确认未切换才清理新集合；确认失败时保留集合待人工核对；未生效时回滚 DB 并清理新集合。"""
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    class SwitchFailureStore(InMemoryVectorStore):
        def __init__(self):
            super().__init__()
            self.mode = "none"
            self.fail_alias_query = False

        def alias_collection(self, alias):
            if self.fail_alias_query:
                raise AliasQueryError("alias query unavailable")
            return super().alias_collection(alias)

        def switch_alias(self, alias, collection):
            if self.mode == "none":
                return super().switch_alias(alias, collection)
            if self.mode == "uncertain":
                self.fail_alias_query = True
                raise TimeoutError("switch timeout")
            raise ConnectionError("switch rejected")

    store = SwitchFailureStore()
    embedder = KeywordEmbedder()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    docs_v1 = [make_doc("doc-multi", "多组输入", "## 读取\n版本1 多组输入循环读取。", version=1)]
    verify_v1 = await make_verify_queries(embedder, [("多组输入", "doc-multi")])
    with session_scope() as session:
        assert (await indexer.build(docs_v1, "v1", session=session, verify_queries=verify_v1))["ok"]

    # 1) 切换明确未生效：回滚 DB、清理 v2、别名仍 v1
    docs_v2 = [make_doc("doc-multi", "多组输入", "## 读取\n版本2 多组输入循环读取。", version=2)]
    store.mode = "reject"
    with session_scope() as session:
        rejected = await indexer.build(docs_v2, "v2", session=session, verify_queries=verify_v1)
    assert rejected["ok"] is False
    assert "knowledge_v2" not in store.collections
    assert store.alias_collection("knowledge_active") == "knowledge_v1"
    with session_scope() as session:
        assert session.get(KnowledgeDocument, "doc-multi").documentVersion == 1

    # 2) 切换响应丢失且确认查询也失败：绝不删除 v2，标记待人工核对
    store.mode = "uncertain"
    with session_scope() as session:
        uncertain = await indexer.build(docs_v2, "v2", session=session, verify_queries=verify_v1)
    assert uncertain["ok"] is False
    assert uncertain.get("collectionRetained") is True
    assert any("ALIAS_SWITCH_UNCERTAIN" in error for error in uncertain["errors"])
    assert "knowledge_v2" in store.collections
    with session_scope() as session:
        assert session.get(KnowledgeDocument, "doc-multi").documentVersion == 1
    store.fail_alias_query = False
    assert store.alias_collection("knowledge_active") == "knowledge_v1"


@pytest.mark.asyncio
async def test_revoke_during_build_is_not_overwritten_and_excluded_before_publish(engine, counter):
    """P1：构建期间管理员撤销文档，发布前复验必须跳过并从新集合移除，DB 不得被改回 APPROVED。"""
    from app.models.db import KnowledgeDocument
    from app.repositories.db import session_scope

    store = InMemoryVectorStore()
    base_embedder = KeywordEmbedder()
    hook_indexer: KnowledgeIndexer | None = None

    class RevokingDuringEmbed(KeywordEmbedder):
        triggered = False

        async def embed(self, texts):
            if hook_indexer is not None and not self.triggered:
                self.triggered = True
                with session_scope() as revoke_session:
                    hook_indexer.revoke_document("doc-multi", session=revoke_session)
            return await base_embedder.embed(texts)

    embedder = RevokingDuringEmbed()
    indexer = KnowledgeIndexer(
        store=store, embedder=embedder, counter=counter, alias="knowledge_active",
        dimension=4, chunk_max_tokens=200, chunk_overlap_tokens=20,
    )
    hook_indexer = indexer
    docs = [
        make_doc("doc-multi", "多组输入", "## 读取\n多组输入循环读取。", version=1),
        make_doc("doc-tle", "复杂度", "## 优化\n复杂度分析降低时间复杂度。", version=1),
    ]
    verify_both = await make_verify_queries(
        embedder, [("多组输入", "doc-multi"), ("复杂度", "doc-tle")]
    )
    # 先完成一次正常构建建立 DB/活动索引，避免本次首建触发 hook 的初始 embedding 注入干扰
    embedder.triggered = True
    with session_scope() as session:
        assert (await indexer.build(docs, "v1", session=session, verify_queries=verify_both))["ok"]
    with session_scope() as session:
        assert session.get(KnowledgeDocument, "doc-multi").reviewStatus == "APPROVED"

    # 构建 v2 时，在 embedding 阶段并发执行管理员撤销（v2 验证只要求 doc-tle）
    embedder.triggered = False
    verify_tle = await make_verify_queries(embedder, [("复杂度", "doc-tle")])
    embedder.triggered = False
    with session_scope() as session:
        result = await indexer.build(docs, "v2", session=session, verify_queries=verify_tle)
    assert result["ok"] is True, result
    assert result["skippedRevoked"] == ["doc-multi"]
    assert result["documents"] == ["doc-tle"]
    assert store.alias_collection("knowledge_active") == "knowledge_v2"
    assert all(
        p.payload["documentId"] == "doc-tle" for p in store.collections["knowledge_v2"].values()
    )
    with session_scope() as session:
        assert session.get(KnowledgeDocument, "doc-multi").reviewStatus == "REVOKED"
        assert session.get(KnowledgeDocument, "doc-tle").reviewStatus == "APPROVED"


def test_qdrant_alias_query_failure_raises_instead_of_returning_none():
    class BrokenAliasClient:
        def get_aliases(self):
            raise TimeoutError("qdrant timeout")

    store = QdrantVectorStore.__new__(QdrantVectorStore)
    store.client = BrokenAliasClient()
    with pytest.raises(AliasQueryError):
        store.alias_collection("knowledge_active")
