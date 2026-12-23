"""知识检索标定评测：Recall@5、Hit@5 与无结果场景误引用率。

用法：
  python evaluation/eval_retrieval.py --offline   # 本地字符 n-gram 冒烟（不代表真实语义指标）
  python evaluation/eval_retrieval.py --live      # 使用 .env 中真实 Embedding + Qdrant 活动别名

--live 的指标才可用于设计 15.4 的 RAG Recall@5 >= 0.80 门禁。
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
from pathlib import Path
from typing import Any

from app.core.config import Settings
from app.core.timeutil import utcnow
from app.core.tokens import TokenCounter
from app.rag.embedder import OpenAIEmbeddingClient
from app.rag.indexer import KnowledgeIndexer, load_manifest
from app.rag.retriever import KnowledgeRetriever
from app.rag.vector_store import InMemoryVectorStore, QdrantVectorStore

ROOT = Path(__file__).resolve().parent
SERVICE_ROOT = ROOT.parent


class CharNgramEmbedding:
    """离线冒烟用字符 2-gram 哈希向量；仅用于验证评测脚本与数据形状。"""

    def __init__(self, dimension: int = 1024):
        self.dimension = dimension

    async def embed(self, texts: list[str]) -> list[list[float]]:
        result: list[list[float]] = []
        for text in texts:
            cleaned = "".join((text or "").lower().split())
            vector = [0.0] * self.dimension
            grams = [cleaned[i : i + 2] for i in range(max(0, len(cleaned) - 1))] or [cleaned]
            for gram in grams:
                digest = hashlib.sha256(gram.encode("utf-8")).digest()
                idx = int.from_bytes(digest[:4], "big") % self.dimension
                vector[idx] += 1.0
            norm = math.sqrt(sum(v * v for v in vector)) or 1.0
            result.append([v / norm for v in vector])
        return result


def load_queries(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


async def run(offline: bool) -> dict[str, Any]:
    settings = Settings()
    counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
    if offline:
        embedder: Any = CharNgramEmbedding(settings.embedding_dim)
        store: Any = InMemoryVectorStore()
        alias = "knowledge_active_eval"
        threshold = 0.45
        index_version = "eval-offline"
        retriever_embedder = embedder
    else:
        embedder = OpenAIEmbeddingClient(
            base_url=settings.embedding_base_url,
            api_key=settings.embedding_api_key,
            model=settings.embedding_model,
            dimension=settings.embedding_dim,
            timeout=settings.embedding_timeout_seconds,
        )
        store = QdrantVectorStore(settings.qdrant_url, settings.qdrant_api_key)
        alias = settings.qdrant_alias
        threshold = settings.retrieval_threshold
        index_version = None
        retriever_embedder = embedder

    if offline:
        documents = load_manifest(SERVICE_ROOT / "knowledge")
        indexer = KnowledgeIndexer(
            store=store,
            embedder=embedder,
            counter=counter,
            alias=alias,
            dimension=settings.embedding_dim,
            chunk_max_tokens=settings.chunk_max_tokens,
            chunk_overlap_tokens=settings.chunk_overlap_tokens,
        )
        await indexer.build(documents, index_version)

    retriever = KnowledgeRetriever(
        embedder=retriever_embedder,
        store=store,
        alias=alias,
        counter=counter,
        top_k=settings.retrieval_top_k,
        threshold=threshold,
        max_per_document=settings.retrieval_max_per_document,
        max_chunks=settings.retrieval_max_chunks,
        max_context_tokens=settings.budget_retrieval_tokens,
        timeout_seconds=settings.embedding_timeout_seconds,
    )

    queries = load_queries(ROOT / "retrieval_queries_30.jsonl")
    rows: list[dict[str, Any]] = []
    recalls: list[float] = []
    hits: list[float] = []
    false_citations = 0
    degraded_count = 0
    negative_count = 0
    for item in queries:
        result = await retriever.search(item["query"], language="java", index_version=index_version)
        got_docs = [c.document_id for c in result.chunks]
        expected = set(item.get("expectedDocumentIds") or [])
        if result.degraded:
            degraded_count += 1
        if expected:
            matched = expected.intersection(got_docs)
            recall = len(matched) / len(expected)
            recalls.append(recall)
            hits.append(1.0 if matched else 0.0)
        else:
            negative_count += 1
            if got_docs:
                false_citations += 1
        rows.append({
            "queryId": item["queryId"],
            "query": item["query"],
            "expected": sorted(expected),
            "retrieved": got_docs,
            "degraded": result.degraded,
            "reason": result.reason,
        })

    recall_at_5 = sum(recalls) / len(recalls) if recalls else 0.0
    hit_at_5 = sum(hits) / len(hits) if hits else 0.0
    report = {
        "mode": "offline-smoke" if offline else "live",
        "generatedAt": utcnow().isoformat(),
        "embeddingModel": "char-ngram-smoke" if offline else settings.embedding_model,
        "indexVersion": index_version or "active",
        "queryCount": len(queries),
        "positiveQueryCount": len(recalls),
        "negativeQueryCount": negative_count,
        "recallAt5": round(recall_at_5, 4),
        "hitAt5": round(hit_at_5, 4),
        "noResultFalseCitationCount": false_citations,
        "degradedQueryCount": degraded_count,
        "gate": {
            "recallAt5Threshold": 0.80,
            "recallAt5Passed": (recall_at_5 >= 0.80) if not offline else None,
            "noResultFalseCitationPassed": false_citations == 0,
            "note": "offline-smoke 仅验证脚本与数据，不可用于发布门禁结论" if offline else "live 指标可用于门禁判定",
        },
        "rows": rows,
    }
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--offline", action="store_true", help="离线字符 n-gram 冒烟")
    group.add_argument("--live", action="store_true", help="真实 Embedding + Qdrant")
    parser.add_argument("--output", default=str(ROOT / "reports" / "retrieval_report.json"))
    args = parser.parse_args()
    report = asyncio.run(run(offline=args.offline))
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
