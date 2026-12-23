"""知识入库命令行：构建新索引版本并切换别名 / 撤销文档（12.2、12.5）。

用法：
    python -m app.rag.index_cli build --index-version v1
    python -m app.rag.index_cli revoke --document-id java-multi-case-input
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.core.config import get_settings
from app.core.tokens import TokenCounter
from app.rag.embedder import OpenAIEmbeddingClient
from app.rag.indexer import KnowledgeIndexer, load_manifest
from app.rag.vector_store import QdrantVectorStore
from app.repositories import db as db_module
from app.repositories.db import session_scope


async def _load_verify_queries(
    knowledge_dir: Path, embedder: OpenAIEmbeddingClient, document_ids: set[str]
) -> list[tuple[str, list[float], str]]:
    path = knowledge_dir / "verify_queries.json"
    if not path.exists():
        raise SystemExit(f"缺少抽样验证查询文件：{path}（12.2/12.5 要求 ≥10 条固定查询）")
    payload = json.loads(path.read_text(encoding="utf-8"))
    queries = payload.get("queries") if isinstance(payload, dict) else None
    if not isinstance(queries, list) or len(queries) < 10:
        raise SystemExit("抽样验证查询必须 ≥10 条（12.2/12.5 门禁）")
    texts: list[str] = []
    expected: list[str] = []
    for item in queries:
        if not isinstance(item, dict):
            raise SystemExit("抽样验证查询格式错误")
        text = str(item.get("query") or "").strip()
        document_id = str(item.get("expectedDocumentId") or "").strip()
        if not text or document_id not in document_ids:
            raise SystemExit(f"抽样验证查询无效：{item}")
        texts.append(text)
        expected.append(document_id)
    vectors = await embedder.embed(texts)
    if len(vectors) != len(texts):
        raise SystemExit("抽样验证查询 Embedding 数量不匹配")
    return [(text, vector, document_id) for text, vector, document_id in zip(texts, vectors, expected)]


async def _build(index_version: str, knowledge_dir: Path, with_db: bool) -> None:
    settings = get_settings()
    counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
    store = QdrantVectorStore(settings.qdrant_url, settings.qdrant_api_key)
    embedder = OpenAIEmbeddingClient(
        base_url=settings.embedding_base_url,
        api_key=settings.embedding_api_key,
        model=settings.embedding_model,
        dimension=settings.embedding_dim,
        timeout=settings.embedding_timeout_seconds,
    )
    indexer = KnowledgeIndexer(
        store=store,
        embedder=embedder,
        counter=counter,
        alias=settings.qdrant_alias,
        dimension=settings.embedding_dim,
        chunk_max_tokens=settings.chunk_max_tokens,
        chunk_overlap_tokens=settings.chunk_overlap_tokens,
    )
    documents = load_manifest(knowledge_dir)
    verify_queries = await _load_verify_queries(
        knowledge_dir, embedder, {doc.document_id for doc in documents}
    )
    if with_db:
        db_module.init_engine(settings.database_url)
        with session_scope() as session:
            result = await indexer.build(
                documents, index_version, session=session, verify_queries=verify_queries
            )
    else:
        result = await indexer.build(documents, index_version, verify_queries=verify_queries)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["ok"]:
        raise SystemExit(1)


def _revoke(document_id: str) -> None:
    settings = get_settings()
    db_module.init_engine(settings.database_url)
    store = QdrantVectorStore(settings.qdrant_url, settings.qdrant_api_key)
    indexer = KnowledgeIndexer(
        store=store,
        embedder=OpenAIEmbeddingClient(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
            model=settings.embedding_model,
            dimension=settings.embedding_dim,
        ),
        counter=TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens),
        alias=settings.qdrant_alias,
        dimension=settings.embedding_dim,
    )
    with session_scope() as session:
        indexer.revoke_document(document_id, session=session)
    print(json.dumps({"ok": True, "documentId": document_id, "reviewStatus": "REVOKED"}))


def main() -> None:
    parser = argparse.ArgumentParser(description="CodeOJ AI knowledge indexing")
    sub = parser.add_subparsers(dest="command", required=True)
    build_cmd = sub.add_parser("build")
    build_cmd.add_argument("--index-version", required=True, help="例如 v1（物理集合 knowledge_v1）")
    build_cmd.add_argument("--knowledge-dir", default="knowledge")
    build_cmd.add_argument("--skip-db", action="store_true")
    revoke_cmd = sub.add_parser("revoke")
    revoke_cmd.add_argument("--document-id", required=True)
    args = parser.parse_args()
    if args.command == "build":
        asyncio.run(_build(args.index_version, Path(args.knowledge_dir), not args.skip_db))
    else:
        _revoke(args.document_id)


if __name__ == "__main__":
    main()
