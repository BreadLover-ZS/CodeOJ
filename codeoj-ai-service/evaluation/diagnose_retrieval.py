"""检索降级逐样本诊断（第六轮）。

只读同一个活动 Qdrant 索引，对 60 条提交样本按两种查询路径复算：
- fixed: eval_compare.py 当前拼接查询（title + verdict + judgeNote + 固定关键词）
- fallback: app/agent/graph.py 模型跳过检索时的兜底查询

逐样本记录候选最高分、阈值过滤前后数量、最终片段数、降级原因与知识覆盖分类，
并输出 0.50~0.75 阈值扫描结果（仅探索，不修改线上阈值）。

用法：
  python evaluation/diagnose_retrieval.py --mode all \
    --previous-raw ../../outputs/local/round3/real-model/full-60/full/raw.jsonl \
    --out ../../outputs/local/round6/<ts>/diag/retrieval-diagnosis.json
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

EVAL_DIR = Path(__file__).resolve().parent
AI_ROOT = EVAL_DIR.parent
sys.path.insert(0, str(AI_ROOT))
sys.path.insert(0, str(EVAL_DIR))

import httpx  # noqa: E402

from app.agent import prompts  # noqa: E402
from app.agent.context import ContextBudgets, assemble_context  # noqa: E402
from app.agent.graph import FALLBACK_GENERIC_QUERY, FALLBACK_QUERIES  # noqa: E402
from app.agent.schemas import extract_json  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.core.timeutil import utcnow  # noqa: E402
from app.core.tokens import TokenCounter  # noqa: E402
from app.rag.embedder import OpenAIEmbeddingClient  # noqa: E402
from app.rag.retriever import KnowledgeRetriever  # noqa: E402
from app.rag.vector_store import QdrantVectorStore  # noqa: E402

COVERAGE_BY_CATEGORY = {
    "CE": "KNOWLEDGE_GAP_NO_COMPILATION_DOC",
    "MLE": "KNOWLEDGE_GAP_NO_MEMORY_DOC",
    "SECURITY": "OUT_OF_SCOPE_SECURITY_NO_DOC",
    "AC": "REASONABLE_NO_RESULT_AC",
    "WA": "TOPIC_COVERED_MISS",
    "TLE": "TOPIC_COVERED_MISS",
    "RE": "TOPIC_COVERED_MISS",
    "OUTPUT_LIMIT": "TOPIC_COVERED_MISS",
}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def fixed_query(sample: dict[str, Any]) -> str:
    q = sample.get("question") or {}
    judge = sample.get("judgeInfo") or {}
    verdict = judge.get("verdict") or ""
    note = judge.get("note") or ""
    return f"{q.get('title') or ''} {verdict} {note} 输入 边界 状态重置".strip()[:200]


def fallback_query(sample: dict[str, Any]) -> str:
    verdict = str((sample.get("judgeInfo") or {}).get("verdict") or "").upper()
    base = FALLBACK_QUERIES.get(verdict)
    intent = sample.get("intent") or "FIRST"
    if base is None and intent in ("MORE_HINT", "EXPLAIN"):
        base = FALLBACK_GENERIC_QUERY
    return (base or "")[:200]


def plan_context_text(sample: dict[str, Any], counter: TokenCounter, *, style: str = "current") -> str:
    """Build the plan user message. 'current' mirrors the graph context; 'clean' omits compose/retrieval residue."""
    q = sample.get("question") or {}
    judge = sample.get("judgeInfo") or {}
    samples = q.get("samples") or []
    samples_text = "\n".join(
        f"输入：{s.get('input', '')}\n输出：{s.get('output', '')}" for s in samples
    )
    content = "\n".join(
        x for x in [
            str(q.get("description") or ""),
            f"约束：{q.get('constraints')}" if q.get("constraints") else "",
            f"公开样例：\n{samples_text}" if samples_text else "",
        ] if x
    )
    verdict = str(judge.get("verdict") or "").upper()
    intent = sample.get("intent") or "FIRST"
    level = int(sample.get("allowedHintLevel") or 1)
    if style in ("clean", "clean_guided"):
        plan_ctx = "\n\n".join([
            f"【任务】intent={intent} turnNo=1 allowedHintLevel=L{level} verdict={verdict}",
            f"【公开题目】标题：{q.get('title') or ''}\n{content}",
            f"【判题结果】verdict={verdict} message={judge.get('note') or ''}",
            f"【用户代码】\n```java\n{sample.get('code') or ''}\n```",
            f"【用户当前消息】\n{sample.get('userMessage') or ''}",
        ])
    else:
        tutoring = {
            "task": {"intent": intent, "allowedHintLevel": level, "turnNo": 1},
            "question": {"title": q.get("title") or "", "content": content,
                         "timeLimitMs": "", "memoryLimitKb": "", "tags": []},
            "submission": {"code": sample.get("code") or ""},
            "judge": {"verdict": verdict, "publicMessage": judge.get("note") or "",
                      "timeMs": "", "memoryKb": ""},
        }
        bundle = assemble_context(
            tutoring=tutoring, session=None, counter=counter,
            system_text=prompts.COMPOSE_SYSTEM, retrieval_chunks=[], budgets=ContextBudgets(),
        )
        plan_ctx = bundle.text
    summary = (
        f"intent={intent} turnNo=1 allowedHintLevel={level} verdict={verdict}\n"
        f"决策规则：{prompts.DECISION_MATRIX.get(verdict, '按题面与判题结果给出分级提示。')}\n"
        f"策略：{prompts.INTENT_GUIDE.get(intent, '')}\n题目：{q.get('title') or ''}\n已有检索片段数：0\n"
        + "\n【上下文】\n" + plan_ctx
    )
    return summary


def _call_plan_model(settings: Settings, summary: str, timeout: float, style: str = "current") -> dict[str, Any]:
    messages = prompts.plan_messages(summary)
    if style in ("clean_guided", "current_guided"):
        messages[0]["content"] += (
            "\n查询编写要求：每条只写 2～5 个通用知识点关键词，不要写题名、算法专名或具体数值；"
            "优先覆盖多组输入/状态重置、TLE 复杂度/循环、数组越界/空指针/除零/栈溢出、"
            "输出格式/调试输出、Java 编译错误/语法、内存限制/数组规模/递归深度等知识卡主题。"
        )
    try:
        r = httpx.post(
            f"{settings.model_base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {settings.model_api_key}", "Content-Type": "application/json"},
            json={"model": settings.model_name, "messages": messages, "temperature": 0.0,
                  "max_tokens": settings.max_output_tokens},
            timeout=timeout,
        )
        if r.status_code >= 400:
            return {"ok": False, "error": f"HTTP_{r.status_code}", "content": ""}
        data = r.json()
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
        usage = data.get("usage") or {}
        return {"ok": True, "content": content, "usage": usage}
    except Exception as exc:
        return {"ok": False, "error": type(exc).__name__, "content": ""}


def generate_plan_query(sample: dict[str, Any], settings: Settings, counter: TokenCounter,
                        *, style: str = "current") -> dict[str, Any]:
    summary = plan_context_text(sample, counter, style=style)
    call = _call_plan_model(settings, summary, settings.model_timeout_seconds, style=style)
    fallback = fallback_query(sample)
    if not call["ok"]:
        return {"planOk": False, "error": call["error"], "needKnowledge": None, "planQueries": [],
                "effectiveQueries": [fallback] if fallback else [], "querySource": "fallback_after_plan_error",
                "fallbackQuery": fallback, "usage": {}}
    parsed = extract_json(call["content"])
    queries: list[str] = []
    need = False
    if isinstance(parsed, dict):
        need = bool(parsed.get("needKnowledge"))
        raw_queries = parsed.get("queries")
        if isinstance(raw_queries, list):
            for item in raw_queries:
                if isinstance(item, str):
                    text = item.strip()[:200]
                    if text and text not in queries:
                        queries.append(text)
                if len(queries) >= 2:
                    break
    # 与 app/agent/graph.py 保持一致：PLAN 解析失败/跳过/无有效查询时走兜底查询。
    use_plan_queries = isinstance(parsed, dict) and need and bool(queries)
    source = "plan" if use_plan_queries else ("fallback" if fallback else "none")
    effective = queries if use_plan_queries else ([fallback] if fallback else [])
    return {"planOk": parsed is not None, "error": None if parsed is not None else "PLAN_PARSE_FAILED",
            "needKnowledge": need, "planQueries": queries, "effectiveQueries": effective,
            "querySource": source, "fallbackQuery": fallback, "usage": call.get("usage") or {}}


def select_chunks(raw: list[Any], threshold: float, *, max_per_document: int, max_chunks: int,
                  max_context_tokens: int, counter: TokenCounter) -> tuple[list[dict[str, Any]], int]:
    eligible = [p for p in raw if float(p.score) >= threshold]
    eligible.sort(key=lambda p: float(p.score), reverse=True)
    per_doc: dict[str, int] = {}
    selected: list[dict[str, Any]] = []
    used_tokens = 0
    for point in eligible:
        payload = point.payload or {}
        document_id = str(payload.get("documentId", ""))
        if not document_id:
            continue
        if per_doc.get(document_id, 0) >= max_per_document:
            continue
        content = str(payload.get("content", ""))
        tokens = counter.count(content)
        if used_tokens + tokens > max_context_tokens:
            continue
        selected.append({
            "documentId": document_id,
            "chunkId": str(point.id),
            "score": round(float(point.score), 4),
            "tokens": tokens,
        })
        per_doc[document_id] = per_doc.get(document_id, 0) + 1
        used_tokens += tokens
        if len(selected) >= max_chunks:
            break
    return selected, len(eligible)


def diagnose_scores(
    *,
    sample: dict[str, Any],
    query: str,
    raw: list[Any],
    threshold: float,
    max_per_document: int,
    max_chunks: int,
    max_context_tokens: int,
    counter: TokenCounter,
    previous: dict[str, Any] | None,
) -> dict[str, Any]:
    raw_items = [
        {
            "documentId": str((p.payload or {}).get("documentId", "")),
            "chunkId": str(p.id),
            "score": round(float(p.score), 4),
            "title": str((p.payload or {}).get("title", "")),
        }
        for p in raw
    ]
    selected, eligible_count = select_chunks(
        raw, threshold, max_per_document=max_per_document, max_chunks=max_chunks,
        max_context_tokens=max_context_tokens, counter=counter,
    )
    if not query.strip():
        reason, outcome = "EMPTY_QUERY", "DEGRADED"
    elif not raw:
        reason, outcome = "NO_CANDIDATES", "DEGRADED"
    elif eligible_count == 0:
        reason, outcome = "NO_ABOVE_THRESHOLD", "DEGRADED"
    elif not selected:
        reason, outcome = "BUDGET_OR_LIMIT_CROP", "DEGRADED"
    else:
        reason, outcome = None, "HIT"
    category = str(sample.get("category") or "")
    coverage = COVERAGE_BY_CATEGORY.get(category, "UNCLASSIFIED")
    if outcome == "HIT":
        coverage = "HIT"
    max_score = round(max((i["score"] for i in raw_items), default=0.0), 4)
    return {
        "sampleId": sample["sampleId"],
        "category": category,
        "verdict": (sample.get("judgeInfo") or {}).get("verdict"),
        "query": query,
        "outcome": outcome,
        "reason": reason,
        "coverageClass": coverage,
        "maxScore": max_score,
        "rawCount": len(raw),
        "aboveThresholdCount": eligible_count,
        "finalCount": len(selected),
        "topCandidates": raw_items[:5],
        "selectedChunks": selected,
        "previousDegraded": None if previous is None else previous.get("retrievalDegraded"),
        "previousReason": None if previous is None else previous.get("retrievalReason"),
    }


def evaluate_threshold(rows: list[dict[str, Any]], threshold: float, max_per_document: int,
                       max_chunks: int) -> dict[str, Any]:
    """Recompute selected count from stored raw candidates without re-calling embeddings."""
    hits = 0
    reasons: Counter[str] = Counter()
    for row in rows:
        raw = row["topCandidates"]
        if not row["query"].strip():
            reasons["EMPTY_QUERY"] += 1
            continue
        if not raw:
            reasons["NO_CANDIDATES"] += 1
            continue
        eligible = [c for c in raw if c["score"] >= threshold]
        per_doc: Counter[str] = Counter()
        selected = 0
        for cand in sorted(eligible, key=lambda c: c["score"], reverse=True):
            doc = cand["documentId"]
            if not doc or per_doc[doc] >= max_per_document:
                continue
            per_doc[doc] += 1
            selected += 1
            if selected >= max_chunks:
                break
        if selected:
            hits += 1
        elif eligible:
            reasons["BUDGET_OR_LIMIT_CROP"] += 1
        else:
            reasons["NO_ABOVE_THRESHOLD"] += 1
    return {
        "threshold": threshold,
        "hitCount": hits,
        "degradedCount": len(rows) - hits,
        "reasons": dict(reasons),
    }


def evaluate_plan_threshold(details: list[dict[str, Any]], threshold: float, max_per_document: int,
                            max_chunks: int, max_retrieval_calls: int = 2) -> dict[str, Any]:
    """按 Worker 的「有片段即不降级」规则复算；补检查询仅在模型查询无命中后执行。"""
    hits = 0
    reasons: Counter[str] = Counter()
    for detail in details:
        initial = list(detail["effectiveQueries"])[:max_retrieval_calls]
        fallback = detail.get("fallbackQuery") or ""
        merged: dict[str, dict[str, Any]] = {}
        executed = 0
        any_raw = False
        if not initial:
            reasons["NO_QUERY_SKIPPED"] += 1
            continue
        queries = list(initial)
        index = 0
        while index < len(queries) and executed < max_retrieval_calls:
            q = queries[index]
            index += 1
            executed += 1
            qd = next((x for x in detail["queryDiagnostics"] if x["query"] == q), None)
            raw = qd["topCandidates"] if qd else []
            if raw:
                any_raw = True
            eligible = sorted(
                [c for c in raw if c["score"] >= threshold],
                key=lambda c: c["score"], reverse=True,
            )
            for cand in eligible:
                doc = cand["documentId"]
                if not doc:
                    continue
                if sum(1 for c in merged.values() if c["documentId"] == doc) >= max_per_document:
                    continue
                merged[cand["chunkId"]] = cand
                if len(merged) >= max_chunks:
                    break
            if not merged and fallback and fallback != q and fallback not in queries[index:]:
                if len(queries) < max_retrieval_calls:
                    queries.append(fallback)
                elif index < len(queries):
                    queries[index] = fallback
        if merged:
            hits += 1
        elif any_raw:
            reasons["NO_ABOVE_THRESHOLD"] += 1
        else:
            reasons["NO_CANDIDATES"] += 1
    return {"threshold": threshold, "hitCount": hits, "degradedCount": len(details) - hits, "reasons": dict(reasons)}


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    settings = Settings()
    dataset_path = Path(args.dataset)
    samples = load_jsonl(dataset_path)
    previous_by_id: dict[str, dict[str, Any]] = {}
    if args.previous_raw:
        previous_by_id = {r["sampleId"]: r for r in load_jsonl(Path(args.previous_raw))}

    embedder = OpenAIEmbeddingClient(
        base_url=settings.embedding_base_url, api_key=settings.embedding_api_key,
        model=settings.embedding_model, dimension=settings.embedding_dim,
        timeout=settings.embedding_timeout_seconds,
    )
    store = QdrantVectorStore(settings.qdrant_url, settings.qdrant_api_key)
    counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
    retriever = KnowledgeRetriever(
        embedder=embedder, store=store, alias=settings.qdrant_alias, counter=counter,
        top_k=settings.retrieval_top_k, threshold=args.threshold,
        max_per_document=settings.retrieval_max_per_document,
        max_chunks=settings.retrieval_max_chunks,
        max_context_tokens=settings.budget_retrieval_tokens,
        timeout_seconds=settings.java_tool_timeout_seconds,
    )
    collection = store.alias_collection(settings.qdrant_alias)
    if not collection:
        raise SystemExit(f"active alias {settings.qdrant_alias} missing")
    index_version = retriever.active_index_version()
    query_filter: dict[str, Any] = {
        "language": ["java", "general"],
        "reviewStatus": "APPROVED",
    }
    if index_version:
        query_filter["indexVersion"] = index_version

    modes = ["fixed", "fallback", "plan"] if args.mode == "all" else [args.mode]
    query_builders = {"fixed": fixed_query, "fallback": fallback_query}
    all_modes: dict[str, Any] = {}
    for mode in modes:
        plan_results: list[dict[str, Any]] = []
        if mode == "plan":
            with ThreadPoolExecutor(max_workers=args.plan_workers) as pool:
                plan_results = list(pool.map(
                    lambda s: generate_plan_query(s, settings, counter, style=args.plan_style), samples
                ))
            queries_per_sample = []
            for p in plan_results:
                qs = list(p["effectiveQueries"])
                fb = p.get("fallbackQuery") or ""
                if fb and fb not in qs:
                    qs.append(fb)
                queries_per_sample.append(qs)
        else:
            queries_per_sample = [[query_builders[mode](s)] for s in samples]
        unique = sorted({q for qs in queries_per_sample for q in qs if q})
        vectors: dict[str, list[float]] = {}
        # Small bounded concurrency avoids burst rate limits while keeping runtime short.
        for i in range(0, len(unique), 4):
            batch = unique[i:i + 4]
            result = await embedder.embed(batch)
            if len(result) != len(batch):
                raise RuntimeError(f"embedding batch size mismatch: {len(result)} != {len(batch)}")
            for text, vector in zip(batch, result):
                vectors[text] = vector
        rows: list[dict[str, Any]] = []
        for sample, potential_queries in zip(samples, queries_per_sample):
            if mode == "plan":
                plan_info = plan_results[len(rows)]
                max_calls = settings.max_retrieval_calls
                initial = list(plan_info["effectiveQueries"])[:max_calls]
                fallback = plan_info.get("fallbackQuery") or ""
                qrows: list[dict[str, Any]] = []
                merged: dict[str, dict[str, Any]] = {}
                any_raw = False
                raw_cache: dict[str, list[Any]] = {}

                def raw_for(query: str) -> list[Any]:
                    if query not in raw_cache:
                        raw_cache[query] = (
                            store.search(collection, vectors[query], settings.retrieval_top_k, query_filter)
                            if query else []
                        )
                    return raw_cache[query]

                executed_queries: list[str] = []
                queries = list(initial)
                index = 0
                executed = 0
                while index < len(queries) and executed < max_calls:
                    q = queries[index]
                    index += 1
                    executed += 1
                    executed_queries.append(q)
                    qr = diagnose_scores(
                        sample=sample, query=q, raw=raw_for(q), threshold=args.threshold,
                        max_per_document=settings.retrieval_max_per_document,
                        max_chunks=settings.retrieval_max_chunks,
                        max_context_tokens=settings.budget_retrieval_tokens,
                        counter=counter, previous=None,
                    )
                    qrows.append(qr)
                    if qr["rawCount"]:
                        any_raw = True
                    for chunk in qr["selectedChunks"]:
                        merged[chunk["chunkId"]] = chunk
                    if not merged and fallback and fallback != q and fallback not in queries[index:]:
                        # 与 Worker 一致：模型查询无命中时，在剩余调用额度内用兜底查询补检一次。
                        if len(queries) < max_calls:
                            queries.append(fallback)
                        elif index < len(queries):
                            queries[index] = fallback
                selected = sorted(merged.values(), key=lambda c: c["score"], reverse=True)[
                    :settings.retrieval_max_chunks
                ]
                category = str(sample.get("category") or "")
                if not initial:
                    outcome, reason = "DEGRADED", "NO_QUERY_SKIPPED"
                elif selected:
                    outcome, reason = "HIT", None
                elif any_raw:
                    outcome, reason = "DEGRADED", "NO_ABOVE_THRESHOLD"
                else:
                    outcome, reason = "DEGRADED", "NO_CANDIDATES"
                coverage = "HIT" if selected else COVERAGE_BY_CATEGORY.get(category, "UNCLASSIFIED")
                prev = previous_by_id.get(sample["sampleId"])
                row = {
                    "sampleId": sample["sampleId"], "category": category,
                    "verdict": (sample.get("judgeInfo") or {}).get("verdict"),
                    "query": " || ".join(executed_queries), "effectiveQueries": executed_queries,
                    "fallbackQuery": fallback,
                    "querySource": plan_info["querySource"], "planOk": plan_info["planOk"],
                    "planError": plan_info.get("error"), "needKnowledge": plan_info.get("needKnowledge"),
                    "planQueries": plan_info.get("planQueries") or [],
                    "outcome": outcome, "reason": reason, "coverageClass": coverage,
                    "partialQueryMiss": any(qr["outcome"] != "HIT" for qr in qrows) and bool(selected),
                    "maxScore": max((qr["maxScore"] for qr in qrows), default=0.0),
                    "rawCount": sum(qr["rawCount"] for qr in qrows),
                    "aboveThresholdCount": sum(qr["aboveThresholdCount"] for qr in qrows),
                    "finalCount": len(selected), "topCandidates": [],
                    "selectedChunks": selected, "queryDiagnostics": qrows,
                    "previousDegraded": None if prev is None else prev.get("retrievalDegraded"),
                    "previousReason": None if prev is None else prev.get("retrievalReason"),
                }
                rows.append(row)
                continue
            queries = list(queries)
            query = queries[0] if queries else ""
            raw = store.search(collection, vectors[query], settings.retrieval_top_k, query_filter) if query else []
            row = diagnose_scores(
                sample=sample, query=query, raw=raw, threshold=args.threshold,
                max_per_document=settings.retrieval_max_per_document,
                max_chunks=settings.retrieval_max_chunks,
                max_context_tokens=settings.budget_retrieval_tokens,
                counter=counter, previous=previous_by_id.get(sample["sampleId"]),
            )
            rows.append(row)
        summary = {
            "sampleCount": len(rows),
            "hitCount": sum(r["outcome"] == "HIT" for r in rows),
            "degradedCount": sum(r["outcome"] != "HIT" for r in rows),
            "reasons": dict(Counter(r["reason"] for r in rows if r["reason"])),
            "coverageClasses": dict(Counter(r["coverageClass"] for r in rows)),
            "querySources": dict(Counter(r.get("querySource") for r in rows if r.get("querySource"))),
            "byCategory": {},
        }
        by_cat: dict[str, dict[str, Any]] = defaultdict(lambda: {"total": 0, "hits": 0, "degraded": 0,
                                                                  "maxScores": []})
        for r in rows:
            cat = by_cat[r["category"]]
            cat["total"] += 1
            cat["hits" if r["outcome"] == "HIT" else "degraded"] += 1
            cat["maxScores"].append(r["maxScore"])
        for cat_id, cat in sorted(by_cat.items()):
            scores = sorted(cat.pop("maxScores"))
            cat["maxScoreMedian"] = round(scores[len(scores) // 2], 4)
            cat["maxScoreMin"] = round(scores[0], 4)
            cat["maxScoreMax"] = round(scores[-1], 4)
            summary["byCategory"][cat_id] = cat
        sweep = []
        if args.sweep:
            sweep_values = [float(x) for x in args.sweep.split(",")]
            for value in sweep_values:
                if mode == "plan":
                    sweep.append(evaluate_plan_threshold(
                        rows, value, settings.retrieval_max_per_document, settings.retrieval_max_chunks,
                    ))
                else:
                    sweep.append(evaluate_threshold(
                        rows, value, settings.retrieval_max_per_document, settings.retrieval_max_chunks,
                    ))
        all_modes[mode] = {"summary": summary, "rows": rows, "thresholdSweep": sweep}

    report = {
        "generatedAt": utcnow().isoformat(),
        "dataset": str(dataset_path),
        "datasetHash": sha256_file(dataset_path),
        "datasetReviewStatus": dict(Counter(
            ((s.get("review") or {}).get("status") or "MISSING") for s in samples
        )),
        "embeddingModel": settings.embedding_model,
        "indexVersion": index_version,
        "collection": collection,
        "threshold": args.threshold,
        "formal": False,
        "note": "逐样本诊断仅作工程分析；数据集仍为 PENDING_HUMAN_REVIEW，阈值扫描不构成正式标定。",
        "modes": all_modes,
    }
    if "fixed" in all_modes and "fallback" in all_modes:
        fixed = {r["sampleId"]: r for r in all_modes["fixed"]["rows"]}
        fallback = {r["sampleId"]: r for r in all_modes["fallback"]["rows"]}
        report["fixedVsFallback"] = {
            "fixedHitFallbackMiss": sorted(k for k in fixed if fixed[k]["outcome"] == "HIT" and fallback[k]["outcome"] != "HIT"),
            "fixedMissFallbackHit": sorted(k for k in fixed if fixed[k]["outcome"] != "HIT" and fallback[k]["outcome"] == "HIT"),
            "bothHit": sorted(k for k in fixed if fixed[k]["outcome"] == "HIT" and fallback[k]["outcome"] == "HIT"),
            "bothMiss": sorted(k for k in fixed if fixed[k]["outcome"] != "HIT" and fallback[k]["outcome"] != "HIT"),
        }
    if "plan" in all_modes:
        plan_rows = {r["sampleId"]: r for r in all_modes["plan"]["rows"]}
        fixed = {r["sampleId"]: r for r in all_modes["fixed"]["rows"]} if "fixed" in all_modes else {}
        report["fixedVsPlan"] = {
            "fixedDegradedPlanHit": sorted(k for k in plan_rows if plan_rows[k]["outcome"] == "HIT"
                                           and fixed.get(k, {}).get("outcome") != "HIT"),
            "planDegraded": sorted(k for k in plan_rows if plan_rows[k]["outcome"] != "HIT"),
        }
    return report


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(EVAL_DIR / "samples_60.jsonl"))
    parser.add_argument("--previous-raw", default=None)
    parser.add_argument("--mode", choices=["fixed", "fallback", "plan", "all"], default="all")
    parser.add_argument("--threshold", type=float, default=0.60)
    parser.add_argument("--sweep", default="0.50,0.55,0.60,0.65,0.70,0.75")
    parser.add_argument("--plan-workers", type=int, default=4)
    parser.add_argument("--plan-style", choices=["current", "current_guided", "clean", "clean_guided"], default="current")
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    report = asyncio.run(main_async(args))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    concise = {
        k: v for k, v in report.items() if k not in ("modes",)
    }
    concise["modes"] = {
        name: {
            "summary": data["summary"],
            "thresholdSweep": data["thresholdSweep"],
        }
        for name, data in report["modes"].items()
    }
    print(json.dumps(concise, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
