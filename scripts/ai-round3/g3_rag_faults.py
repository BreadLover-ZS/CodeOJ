"""G3 F4：真实 Qdrant + 真实 Embedding 的版本构建、撤销、并发发布、别名缺失验证。

用法：python scripts/ai-round3/g3_rag_faults.py <runDir>
仅使用本轮独立栈；测试文档以 f4- 前缀隔离，结束后恢复活动别名并清理测试集合/DB 行。
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "codeoj-ai-service"))

import httpx  # noqa: E402
from sqlalchemy import delete, select  # noqa: E402

from export_evidence import export_snapshot  # noqa: E402
from g3_common import Harness, wait_until  # noqa: E402


def qdrant_alias_action(qdrant_url: str, actions: list[dict]) -> None:
    r = httpx.post(f"{qdrant_url}/collections/aliases", json={"actions": actions}, timeout=10)
    r.raise_for_status()


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: g3_rag_faults.py <runDir>")
    run_dir = Path(sys.argv[1])
    h = Harness(run_dir, "f4")
    sys.path.insert(0, str(HERE))
    from app.core.config import Settings
    from app.core.tokens import TokenCounter
    from app.rag.embedder import OpenAIEmbeddingClient
    from app.rag.indexer import KnowledgeIndexer, load_manifest, load_verify_queries
    from app.rag.vector_store import QdrantVectorStore
    from app.repositories import db as db_module
    from app.repositories.db import session_scope
    from app.models.db import KnowledgeChunk, KnowledgeDocument

    qdrant_url = f"http://127.0.0.1:{h.state['ports']['QDRANT_PORT']}"
    settings = Settings(
        mysql_host="127.0.0.1", mysql_port=h.mysql_port, mysql_user="codeoj_ai",
        mysql_password=h.creds["mysqlPassword"], mysql_database="codeoj_ai",
        qdrant_url=qdrant_url, qdrant_api_key="",
    )
    engine = db_module.init_engine(settings.database_url)
    store = QdrantVectorStore(qdrant_url, "")
    embedder = OpenAIEmbeddingClient(
        base_url=settings.embedding_base_url, api_key=settings.embedding_api_key,
        model=settings.embedding_model, dimension=settings.embedding_dim,
        timeout=max(10.0, settings.embedding_timeout_seconds),
    )
    counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
    f4_alias = "knowledge_active_f4"
    original_alias_collection = store.alias_collection("knowledge_active")
    h.ids["f4_original_active_collection"] = original_alias_collection
    temp_dir = run_dir / "g3" / "f4-knowledge"
    collections_created: list[str] = []
    test_doc_ids: list[str] = []

    async def run() -> None:
        try:
            # 准备带 f4- 前缀的隔离知识副本
            if temp_dir.exists():
                shutil.rmtree(temp_dir)
            temp_dir.mkdir(parents=True)
            src = ROOT / "codeoj-ai-service" / "knowledge"
            manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
            verify_raw = json.loads((src / "verify_queries.json").read_text(encoding="utf-8"))
            for doc in manifest["documents"]:
                old_id = doc["documentId"]
                new_id = f"f4-{old_id}"
                test_doc_ids.append(new_id)
                doc["documentId"] = new_id
                shutil.copy(src / doc["file"], temp_dir / doc["file"])
                doc["reviewStatus"] = "APPROVED"
                doc["documentVersion"] = int(doc["documentVersion"])
            for q in verify_raw["queries"]:
                q["expectedDocumentId"] = f"f4-{q['expectedDocumentId']}"
            (temp_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
            (temp_dir / "verify_queries.json").write_text(json.dumps(verify_raw, ensure_ascii=False, indent=2), encoding="utf-8")

            docs = load_manifest(temp_dir)
            verify = await load_verify_queries(temp_dir, embedder, {d.document_id for d in docs})
            indexer = KnowledgeIndexer(
                store=store, embedder=embedder, counter=counter, alias=f4_alias,
                dimension=settings.embedding_dim, chunk_max_tokens=settings.chunk_max_tokens,
                chunk_overlap_tokens=settings.chunk_overlap_tokens,
            )

            # 1) 新版本构建成功并切换 f4 测试别名
            with session_scope() as session:
                result_a = await indexer.build(docs, "f4a", session=session, verify_queries=verify)
            collections_created.append("knowledge_f4a")
            alias_a = store.alias_collection(f4_alias)
            points_a = store.list_points("knowledge_f4a") if store.collection_exists("knowledge_f4a") else []
            h.check(
                "F4-BUILD-NEW-VERSION", "真实 Qdrant 新版本构建成功，抽样验证通过后才切换别名",
                bool(result_a.get("ok")) and alias_a == "knowledge_f4a" and len(points_a) > 0
                and len({p.payload.get("documentId") for p in points_a}) == len(docs),
                {"ok": result_a.get("ok"), "alias": alias_a, "points": len(points_a),
                 "documents": result_a.get("documents"), "errors": result_a.get("errors")},
            )

            # 2) 撤销测试文档：活动集合删除该文档向量且 DB 持久化 REVOKED
            revoked_id = "f4-java-state-reset"
            with session_scope() as session:
                indexer.revoke_document(revoked_id, session=session)
            points_after_revoke = store.list_points("knowledge_f4a") if store.collection_exists("knowledge_f4a") else []
            revoked_points = [p for p in points_after_revoke if (p.payload or {}).get("documentId") == revoked_id]
            db_status = h.scalar("codeoj_ai", "SELECT reviewStatus FROM knowledge_document WHERE documentId=%s", (revoked_id,))
            h.check(
                "F4-REVOKE", "撤销文档：活动别名集合先删向量，DB 持久化 REVOKED",
                not revoked_points and db_status == "REVOKED" and store.alias_collection(f4_alias) == "knowledge_f4a",
                {"revokedPoints": len(revoked_points), "dbStatus": db_status, "alias": store.alias_collection(f4_alias)},
            )

            # 3) 未显式 reapprove 时构建新版本：撤销文档被跳过、不重新上线
            verify2 = [q for q in verify if q[2] != revoked_id]
            with session_scope() as session:
                result_b = await indexer.build(docs, "f4b", session=session, verify_queries=verify2)
            collections_created.append("knowledge_f4b")
            alias_b = store.alias_collection(f4_alias)
            points_b = store.list_points("knowledge_f4b") if store.collection_exists("knowledge_f4b") else []
            revoked_in_b = [p for p in points_b if (p.payload or {}).get("documentId") == revoked_id]
            h.check(
                "F4-REVOKED-NOT-REONLINE", "新版本构建跳过已撤销文档，别名切换后仍不重新上线",
                bool(result_b.get("ok")) and revoked_id in (result_b.get("skippedRevoked") or [])
                and alias_b == "knowledge_f4b" and not revoked_in_b,
                {"ok": result_b.get("ok"), "skippedRevoked": result_b.get("skippedRevoked"),
                 "alias": alias_b, "points": len(points_b), "revokedInB": len(revoked_in_b),
                 "errors": result_b.get("errors")},
            )

            # 4) 失败构建不污染活动索引：构造无法命中的抽样查询
            before_alias = store.alias_collection(f4_alias)
            before_points = len(store.list_points("knowledge_f4b")) if store.collection_exists("knowledge_f4b") else 0
            bad_verify = [("量子物理与天体运动无关查询", vec, "f4-java-multi-case-input") for _, vec, _ in verify2[:10]]
            with session_scope() as session:
                result_fail = await indexer.build(docs, "f4fail", session=session, verify_queries=bad_verify)
            collections_created.append("knowledge_f4fail")
            after_alias = store.alias_collection(f4_alias)
            after_points = len(store.list_points("knowledge_f4b")) if store.collection_exists("knowledge_f4b") else 0
            fail_exists = store.collection_exists("knowledge_f4fail")
            h.check(
                "F4-BUILD-FAILURE-ISOLATION", "抽样验证失败的构建不切换别名、不污染活动集合",
                not result_fail.get("ok") and after_alias == before_alias == "knowledge_f4b"
                and after_points == before_points and not fail_exists,
                {"ok": result_fail.get("ok"), "errors": result_fail.get("errors"),
                 "aliasBefore": before_alias, "aliasAfter": after_alias,
                 "pointsBefore": before_points, "pointsAfter": after_points, "failedCollectionExists": fail_exists},
            )

            # 5) 并发发布与撤销：显式 reapprove 后构建 f4c，switch_alias 时持锁延迟，同时发起撤销
            with session_scope() as session:
                ok_re = indexer.reapprove_document(revoked_id, "g3-f4-test", session)
            switched = threading.Event()

            class DelayingStore(QdrantVectorStore):
                def switch_alias(self, alias: str, collection: str) -> None:
                    if alias == f4_alias and collection == "knowledge_f4c":
                        switched.set()
                        time.sleep(1.5)
                    super().switch_alias(alias, collection)

            slow_store = DelayingStore(qdrant_url, "")
            slow_indexer = KnowledgeIndexer(
                store=slow_store, embedder=embedder, counter=counter, alias=f4_alias,
                dimension=settings.embedding_dim, chunk_max_tokens=settings.chunk_max_tokens,
                chunk_overlap_tokens=settings.chunk_overlap_tokens,
            )
            build_result: dict = {}

            def build_thread():
                async def _do():
                    with session_scope() as session:
                        build_result["result"] = await slow_indexer.build(
                            docs, "f4c", session=session, verify_queries=verify
                        )
                asyncio.run(_do())

            thread = threading.Thread(target=build_thread)
            thread.start()
            switched.wait(timeout=45)
            with session_scope() as session:
                indexer.revoke_document(revoked_id, session=session)
            thread.join(timeout=45)
            collections_created.append("knowledge_f4c")
            alias_c = store.alias_collection(f4_alias)
            points_c = store.list_points("knowledge_f4c") if store.collection_exists("knowledge_f4c") else []
            revoked_in_c = [p for p in points_c if (p.payload or {}).get("documentId") == revoked_id]
            db_status_c = h.scalar("codeoj_ai", "SELECT reviewStatus FROM knowledge_document WHERE documentId=%s", (revoked_id,))
            h.check(
                "F4-CONCURRENT-PUBLISH-REVOKE", "并发发布与撤销串行化：撤销等待发布锁后删除向量，已撤销内容不重新上线",
                bool(ok_re) and bool(switched.is_set()) and bool((build_result.get("result") or {}).get("ok"))
                and alias_c == "knowledge_f4c" and not revoked_in_c and db_status_c == "REVOKED",
                {"reapprove": ok_re, "switched": switched.is_set(),
                 "build": build_result.get("result", {}).get("ok"), "alias": alias_c,
                 "revokedInC": len(revoked_in_c), "dbStatus": db_status_c},
            )

            # 6) 活动别名缺失：真实 API 降级且不虚构引用；完成后恢复原活动别名
            h.mock_reset()
            h.start_worker(via_proxy=False)
            qdrant_alias_action(qdrant_url, [{"delete_alias": {"alias_name": "knowledge_active"}}])
            try:
                t = h.new_task()
                tid = t["taskId"]
                h.ids["f4_alias_missing_task"] = tid
                final = h.wait_task(h.client_a, tid, timeout=45)
                result = final.get("result") or {}
                counts = h.task_counts(tid)
                h.check(
                    "F4-ALIAS-MISSING", "活动别名缺失时任务明确检索降级，不虚构引用",
                    final.get("status") == "SUCCEEDED" and result.get("retrievalDegraded") is True
                    and result.get("citations") == [] and counts["messages"].get("ASSISTANT") == 1,
                    {"final": final.get("status"), "retrievalDegraded": result.get("retrievalDegraded"),
                     "citations": result.get("citations"), "messages": counts["messages"]},
                )
            finally:
                if original_alias_collection:
                    qdrant_alias_action(qdrant_url, [{"create_alias": {
                        "collection_name": original_alias_collection, "alias_name": "knowledge_active"}}])
            restored = store.alias_collection("knowledge_active")
            h.check(
                "F4-ALIAS-RESTORED", "活动别名已恢复至原集合",
                restored == original_alias_collection,
                {"restored": restored, "original": original_alias_collection},
            )
            export_snapshot(run_dir, "after-f4")
        finally:
            # 清理 f4 测试别名、集合与与测试文档 DB 行；不触碰 knowledge_active
            try:
                if store.alias_collection(f4_alias):
                    qdrant_alias_action(qdrant_url, [{"delete_alias": {"alias_name": f4_alias}}])
            except Exception:
                pass
            for cname in set(collections_created):
                try:
                    if store.collection_exists(cname):
                        store.delete_collection(cname)
                except Exception:
                    pass
            try:
                with session_scope() as session:
                    doc_ids = list(session.execute(
                        select(KnowledgeDocument.documentId).where(KnowledgeDocument.documentId.like("f4-%"))
                    ).scalars())
                    if doc_ids:
                        session.execute(delete(KnowledgeChunk).where(KnowledgeChunk.documentId.in_(doc_ids)))
                        session.execute(delete(KnowledgeDocument).where(KnowledgeDocument.documentId.in_(doc_ids)))
                    session.commit()
            except Exception:
                pass

    # 保证活动别名最后恢复
    try:
        asyncio.run(run())
    except Exception as exc:
        h.check("F4", "F4 suite exception", False, {"error": repr(exc)})
    finally:
        try:
            current = store.alias_collection("knowledge_active")
            if original_alias_collection and current != original_alias_collection:
                if current:
                    qdrant_alias_action(qdrant_url, [{"delete_alias": {"alias_name": "knowledge_active"}}])
                qdrant_alias_action(qdrant_url, [{"create_alias": {
                    "collection_name": original_alias_collection, "alias_name": "knowledge_active"}}])
        except Exception as exc:
            h.check("F4", "restore active alias failed", False, {"error": repr(exc)})
        try:
            h.start_worker(via_proxy=False)
        except Exception:
            pass
        code = h.finish()
        h.close()
        if code != 0:
            sys.exit(code)


if __name__ == "__main__":
    main()
