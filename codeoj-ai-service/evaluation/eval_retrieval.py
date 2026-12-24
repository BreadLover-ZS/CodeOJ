"""知识检索标定评测：Recall@5、Hit@5 与无结果场景误引用率。

用法：
  python evaluation/eval_retrieval.py --offline   # 本地字符 n-gram 冒烟（不代表真实语义指标）
  python evaluation/eval_retrieval.py --live      # 使用 .env 中真实 Embedding + Qdrant 活动别名

指标口径：直接对活动集合做 Top5 片段检索（带 language/reviewStatus/indexVersion 过滤与阈值），
按 documentId 去重后计算文档级 Recall@5/Hit@5；不使用业务检索器的 max_chunks=4、每文档≤2 等上下文裁剪参数。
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
from app.rag.indexer import KnowledgeIndexer, load_manifest, load_verify_queries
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


def _version_from_collection(collection: str) -> str | None:
    prefix = "knowledge_"
    if collection.startswith(prefix):
        version = collection[len(prefix):].strip()
        return version or None
    return None


async def run(offline: bool, threshold_override: float | None = None) -> dict[str, Any]:
    settings = Settings()
    counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
    index_version: str | None = None
    if offline:
        embedder: Any = CharNgramEmbedding(settings.embedding_dim)
        store: Any = InMemoryVectorStore()
        alias = "knowledge_active_eval"
        threshold = threshold_override if threshold_override is not None else 0.45
        index_version = "eval-offline"
        documents = load_manifest(SERVICE_ROOT / "knowledge")
        verify_queries = await load_verify_queries(
            SERVICE_ROOT / "knowledge", embedder, {doc.document_id for doc in documents}
        )
        indexer = KnowledgeIndexer(
            store=store,
            embedder=embedder,
            counter=counter,
            alias=alias,
            dimension=settings.embedding_dim,
            chunk_max_tokens=settings.chunk_max_tokens,
            chunk_overlap_tokens=settings.chunk_overlap_tokens,
        )
        build_result = await indexer.build(
            documents, index_version, verify_queries=verify_queries
        )
        if not build_result.get("ok"):
            raise RuntimeError(f"离线评测索引构建失败: {build_result.get('errors')}")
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
        threshold = threshold_override if threshold_override is not None else settings.retrieval_threshold

    collection = store.alias_collection(alias)
    if not collection:
        raise RuntimeError(f"活动知识别名 {alias} 不存在，请先执行知识入库（build）后再评测")
    active_version = _version_from_collection(collection) or index_version
    if not active_version:
        raise RuntimeError(f"无法从活动集合 {collection} 推导索引版本（期望 knowledge_v{{n}}）")
    query_filter: dict[str, Any] = {
        "language": ["java", "general"],
        "reviewStatus": "APPROVED",
        "indexVersion": active_version,
    }

    queries = load_queries(ROOT / "retrieval_queries_30.jsonl")
    rows: list[dict[str, Any]] = []
    recalls: list[float] = []
    hits: list[float] = []
    false_citations = 0
    degraded_count = 0
    negative_count = 0
    for item in queries:
        degraded = False
        reason = None
        top5_docs: list[str] = []
        top5_chunks: list[dict[str, Any]] = []
        try:
            vectors = await embedder.embed([item["query"]])
            if not vectors:
                raise RuntimeError("EMBEDDING_EMPTY")
            # 口径修正：直接取 Top5 片段（非业务检索器裁剪后的 ≤4 片段），再按阈值与文档去重。
            scored = store.search(collection, vectors[0], 5, query_filter)
            eligible = [hit for hit in scored if float(hit.score) >= threshold]
            for hit in eligible:
                document_id = str((hit.payload or {}).get("documentId", ""))
                top5_chunks.append({
                    "documentId": document_id,
                    "chunkId": str(hit.id),
                    "score": round(float(hit.score), 4),
                })
                if document_id and document_id not in top5_docs:
                    top5_docs.append(document_id)
        except Exception as exc:  # 依赖故障显式计入 degraded，不伪装成 0 命中
            degraded = True
            reason = f"EVAL_ERROR:{type(exc).__name__}"
            degraded_count += 1
        expected = set(item.get("expectedDocumentIds") or [])
        if expected:
            matched = expected.intersection(top5_docs)
            recall = len(matched) / len(expected)
            recalls.append(recall)
            hits.append(1.0 if matched else 0.0)
        else:
            negative_count += 1
            if top5_docs:
                false_citations += 1
        rows.append({
            "queryId": item["queryId"],
            "query": item["query"],
            "expected": sorted(expected),
            "retrieved": top5_docs,
            "top5Chunks": top5_chunks,
            "degraded": degraded,
            "reason": reason,
        })

    recall_at_5 = sum(recalls) / len(recalls) if recalls else 0.0
    hit_at_5 = sum(hits) / len(hits) if hits else 0.0
    report = {
        "mode": "offline-smoke" if offline else "live",
        "generatedAt": utcnow().isoformat(),
        "embeddingModel": "char-ngram-smoke" if offline else settings.embedding_model,
        "indexVersion": active_version,
        "threshold": threshold,
        "metricScope": "top5-chunks-dedup-by-document; independent of business max_chunks=4",
        "queryCount": len(queries),
        "positiveQueryCount": len(recalls),
        "negativeQueryCount": negative_count,
        "recallAt5": round(recall_at_5, 4),
        "hitAt5": round(hit_at_5, 4),
        "noResultFalseCitationCount": false_citations,
        "degradedQueryCount": degraded_count,
        "gate": {
            "recallAt5Threshold": 0.80,
            "recallAt5Passed": None if offline else (degraded_count == 0 and recall_at_5 >= 0.80),
            "noResultFalseCitationPassed": None if offline else false_citations == 0,
            "degradedQueryCountPassed": None if offline else degraded_count == 0,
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
    parser.add_argument("--threshold", type=float, default=None, help="覆盖阈值（用于 0.50~0.75 标定扫描）")
    parser.add_argument("--output", default=str(ROOT / "reports" / "retrieval_report.json"))
    args = parser.parse_args()
    report = asyncio.run(run(offline=args.offline, threshold_override=args.threshold))
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
