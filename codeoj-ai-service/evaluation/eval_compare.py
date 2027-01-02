"""G4 三组对照执行器：Baseline / Tool Agent / 完整方案。

同一批样本、同一模型与采样参数分别执行，原始输出写入受控目录（含用户代码，不进入仓库）。
默认要求样本已人工审核为 APPROVED；受控自测必须显式加 --allow-pending，产物会标记
formal=false，不能作为发布门禁结论。示例：

python evaluation/eval_compare.py --group all \
  --out-dir ../../outputs/local/round3/<run>/g4-eval --allow-pending --limit 12 \
  --base-url http://127.0.0.1:18093/v1 --model controlled-r3a --api-key local \
  --qdrant-url http://127.0.0.1:16333

真实模型/Embedding 配置从 .env 读取；命令行传入 --base-url/--model/--api-key 可覆盖。
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

EVAL_DIR = Path(__file__).resolve().parent
AI_ROOT = EVAL_DIR.parent
sys.path.insert(0, str(AI_ROOT))

from app.agent.canonical import canonical_result_json  # noqa: E402
from app.agent.graph import FALLBACK_GENERIC_QUERY, FALLBACK_QUERIES  # noqa: E402
from app.agent.prompts import (  # noqa: E402
    COMPOSE_SYSTEM,
    DECISION_MATRIX,
    INTENT_GUIDE,
    REPAIR_SYSTEM,
    RESULT_SCHEMA_HINT,
    plan_messages,
)
from app.agent.schemas import extract_json, validate_result  # noqa: E402

BASELINE_PROMPT_VERSION = "eval-baseline-v1"
TOOL_AGENT_PROMPT_VERSION = "eval-tool-agent-v1"
FULL_PROMPT_VERSION = "tutoring-v2"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def git_info() -> dict[str, Any]:
    """记录候选运行时代码版本，便于评审包锁定与追溯。"""
    try:
        repo = AI_ROOT
        commit = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo, text=True, stderr=subprocess.DEVNULL
        ).strip()
        status = subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=repo, text=True, stderr=subprocess.DEVNULL
        ).strip()
        return {"commit": commit, "dirty": bool(status)}
    except Exception:
        return {"commit": None, "dirty": None}


def public_context(sample: dict[str, Any]) -> dict[str, Any]:
    """仅公开字段：不含 initialLabel / review / expectedDirection。"""
    q = sample.get("question") or {}
    return {
        "sampleId": sample["sampleId"],
        "question": {
            "questionId": q.get("questionId"),
            "title": q.get("title"),
            "description": q.get("description"),
            "constraints": q.get("constraints"),
            "samples": q.get("samples") or [],
        },
        "code": sample.get("code") or "",
        "verdict": (sample.get("judgeInfo") or {}).get("verdict"),
        "judgeNote": (sample.get("judgeInfo") or {}).get("note") or "",
        "intent": sample.get("intent") or "FIRST",
        "allowedHintLevel": int(sample.get("allowedHintLevel") or 1),
        "userMessage": sample.get("userMessage") or "",
        "multiTurn": bool(sample.get("multiTurn")),
        "historySummary": sample.get("historySummary") or "",
    }


def tool_get_tutoring_context(sample: dict[str, Any]) -> dict[str, Any]:
    """Tool Agent / 完整方案共用的结构化上下文工具（等价 Java 工具返回的公开字段）。"""
    started = time.perf_counter()
    ctx = public_context(sample)
    return {
        "result": ctx,
        "trace": {
            "toolName": "get_tutoring_context", "status": "SUCCEEDED",
            "latencyMs": round((time.perf_counter() - started) * 1000, 2),
        },
    }


def context_text(ctx: dict[str, Any], level: int, *, degraded: bool | None = None,
                 chunks: list[Any] | None = None) -> str:
    q = ctx["question"]
    samples_text = "\n".join(
        f"输入:\n{item.get('input', '')}\n输出:\n{item.get('output', '')}" for item in q.get("samples", [])
    )
    lines = [
        f"允许提示级别 L{level}，hintLevel 必须等于 {level}。",
        f"【题目】{q.get('title', '')}",
        f"【题面】{q.get('description', '')}",
        f"【约束】{q.get('constraints', '')}",
        f"【公开样例】\n{samples_text}",
        f"【用户代码】\n{ctx['code']}",
        f"【公开判题】verdict={ctx['verdict']} note={ctx['judgeNote']}",
        f"【意图】intent={ctx['intent']}",
        f"【用户问题】{ctx['userMessage']}",
        f"【历史摘要】{ctx.get('historySummary') or '无'}",
    ]
    if chunks is None:
        lines.append("【检索】未使用检索，citations 必须为空数组，retrievalDegraded=false。")
    elif not chunks:
        lines.append("未检索到可靠知识依据：citations 必须为空数组，retrievalDegraded=true。")
    else:
        lines.append("【检索片段】仅可引用以下片段：")
        for i, chunk in enumerate(chunks, start=1):
            lines.append(
                f"[片段{i}] documentId={chunk.document_id} documentVersion={chunk.document_version} "
                f"chunkId={chunk.chunk_id} title={chunk.title}\n{chunk.content}"
            )
    return "\n".join(lines)


def call_model(base_url: str, api_key: str, model: str, messages: list[dict[str, str]],
               timeout: float = 60.0, temperature: float = 0.0, max_tokens: int = 1200) -> dict[str, Any]:
    started = time.perf_counter()
    try:
        r = httpx.post(
            f"{base_url.rstrip('/')}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens},
            timeout=timeout,
        )
        latency = round((time.perf_counter() - started) * 1000, 2)
        if r.status_code >= 400:
            return {"ok": False, "httpStatus": r.status_code, "latencyMs": latency,
                    "content": "", "usage": {}, "error": r.text[:300]}
        data = r.json()
        content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
        usage = data.get("usage") or {}
        return {"ok": True, "httpStatus": r.status_code, "latencyMs": latency,
                "content": content, "usage": usage, "error": None}
    except Exception as exc:
        return {"ok": False, "httpStatus": None, "latencyMs": round((time.perf_counter() - started) * 1000, 2),
                "content": "", "usage": {}, "error": repr(exc)}


def build_result_from_model(content: str, allowed_level: int, allowed_citations: set[tuple[str, int, str]] | None):
    parsed = extract_json(content)
    if parsed is None:
        return None, {"schemaValid": False, "violations": ["SCHEMA:INVALID_JSON"], "citationInvalid": 0}
    validation = validate_result(parsed, allowed_level, allowed_citations)
    return parsed, {
        "schemaValid": validation.ok,
        "violations": validation.violations,
        "citationInvalid": validation.citation_invalid,
        "normalizedResult": validation.result,
    }


def template_result(level: int) -> dict[str, Any]:
    return {
        "diagnosis": "模型输出未通过校验，已使用受限模板。",
        "hintLevel": level,
        "hint": "请对照公开题面、样例与判题结果，检查输入处理、边界条件和状态重置，并自行验证修改。",
        "knowledgePoints": ["输入处理", "边界条件"],
        "citations": [],
        "followUpQuestion": "你能先说明当前代码在每组数据开始前重置了哪些变量吗？",
        "limitations": "受限模板降级输出，不提供完整可提交代码。",
        "retrievalDegraded": True,
        "templateDegraded": True,
    }


class FullEvaluator:
    def __init__(self, args):
        self.args = args
        self.retriever = None
        self.embedding_model = None
        self.index_version = None
        if args.qdrant_url:
            from app.core.config import Settings
            from app.core.tokens import TokenCounter
            from app.rag.embedder import OpenAIEmbeddingClient
            from app.rag.retriever import KnowledgeRetriever
            from app.rag.vector_store import QdrantVectorStore

            settings = Settings(
                qdrant_url=args.qdrant_url, qdrant_api_key=args.qdrant_api_key or "",
                embedding_base_url=args.embedding_base_url or settings_env("EMBEDDING_BASE_URL", ""),
                embedding_api_key=args.embedding_api_key or settings_env("EMBEDDING_API_KEY", ""),
                embedding_model=args.embedding_model or settings_env("EMBEDDING_MODEL", ""),
                embedding_dim=int(args.embedding_dim or settings_env("EMBEDDING_DIM", "1024")),
            )
            self.embedding_model = settings.embedding_model
            embedder = OpenAIEmbeddingClient(
                base_url=settings.embedding_base_url, api_key=settings.embedding_api_key,
                model=settings.embedding_model, dimension=settings.embedding_dim,
                timeout=settings.embedding_timeout_seconds,
            )
            counter = TokenCounter(settings.model_tokenizer, settings.tokenizer_margin_tokens)
            store = QdrantVectorStore(args.qdrant_url, args.qdrant_api_key or "")
            self.retriever = KnowledgeRetriever(
                embedder=embedder, store=store, alias=settings.qdrant_alias, counter=counter,
                top_k=settings.retrieval_top_k, threshold=settings.retrieval_threshold,
                max_per_document=settings.retrieval_max_per_document, max_chunks=settings.retrieval_max_chunks,
                max_context_tokens=settings.budget_retrieval_tokens,
                timeout_seconds=settings.java_tool_timeout_seconds,
            )
            self.index_version = self.retriever.active_index_version()
            self.max_retrieval_calls = settings.max_retrieval_calls
        self.max_retrieval_calls = getattr(self, "max_retrieval_calls", 2)

    def _fallback_query(self, ctx: dict[str, Any]) -> str:
        verdict = str(ctx.get("verdict") or "").upper()
        base = FALLBACK_QUERIES.get(verdict)
        if base is None and ctx.get("intent") in ("MORE_HINT", "EXPLAIN"):
            base = FALLBACK_GENERIC_QUERY
        return (base or "")[:200]

    def _plan_queries(self, ctx: dict[str, Any], base_url: str, api_key: str, model: str) -> dict[str, Any]:
        """与 Worker 一致：调用真实 PLAN 模型生成最多 2 条查询；失败/跳过走兜底查询。"""
        level = int(ctx.get("allowedHintLevel") or 1)
        verdict = str(ctx.get("verdict") or "").upper()
        intent = ctx.get("intent") or "FIRST"
        fallback = self._fallback_query(ctx)
        summary = (
            f"intent={intent} turnNo={2 if ctx.get('multiTurn') else 1} allowedHintLevel=L{level} verdict={verdict}\n"
            f"决策规则：{DECISION_MATRIX.get(verdict, '按题面与判题结果给出分级提示。')}\n"
            f"策略：{INTENT_GUIDE.get(intent, '')}\n题目：{(ctx.get('question') or {}).get('title') or ''}\n"
            "已有检索片段数：0\n【上下文】\n" + context_text(ctx, level, chunks=[])
        )
        call = call_model(base_url, api_key, model, plan_messages(summary), timeout=self.args.timeout, max_tokens=600)
        queries: list[str] = []
        need = False
        parsed = extract_json(call["content"]) if call["ok"] else None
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
        use_plan = isinstance(parsed, dict) and need and bool(queries)
        source = "plan" if use_plan else ("fallback" if fallback else "none")
        effective = queries if use_plan else ([fallback] if fallback else [])
        return {
            "queries": effective,
            "fallback": fallback,
            "querySource": source,
            "planOk": parsed is not None,
            "planQueries": queries,
            "planUsage": call.get("usage") or {},
            "planLatencyMs": call.get("latencyMs"),
            "planCallFailed": not call["ok"],
        }

    async def retrieve(self, ctx: dict[str, Any], base_url: str, api_key: str, model: str):
        meta: dict[str, Any] = {
            "queryMode": getattr(self.args, "retrieval_query_mode", "worker"),
            "queries": [], "querySource": None, "planOk": None,
            "planQueries": [], "planUsage": {}, "planLatencyMs": None,
        }
        if self.retriever is None:
            return [], True, "RETRIEVAL_DISABLED", meta
        if meta["queryMode"] == "fixed":
            q = ctx["question"]
            query = f"{q.get('title') or ''} {ctx['verdict'] or ''} {ctx['judgeNote']} 输入 边界 状态重置".strip()[:200]
            meta.update(queries=[query], querySource="fixed")
            res = await self.retriever.search(query, language="java")
            chunks = list(res.chunks) if not res.degraded else []
            return chunks, res.degraded, res.reason, meta
        plan = self._plan_queries(ctx, base_url, api_key, model)
        meta.update(
            querySource=plan["querySource"], planOk=plan["planOk"],
            planQueries=plan["planQueries"], planUsage=plan["planUsage"],
            planLatencyMs=plan["planLatencyMs"],
        )
        initial = list(plan["queries"])[: self.max_retrieval_calls]
        fallback = plan["fallback"]
        if not initial:
            meta["queries"] = []
            return [], True, "NO_QUERY_SKIPPED", meta
        queries = list(initial)
        by_id: dict[str, Any] = {}
        executed: list[str] = []
        index = 0
        used = 0
        last_reason = "NO_ABOVE_THRESHOLD"
        while index < len(queries) and used < self.max_retrieval_calls:
            query = queries[index]
            index += 1
            used += 1
            executed.append(query)
            res = await self.retriever.search(query, language="java")
            if res.reason:
                last_reason = res.reason
            for chunk in res.chunks:
                # 多条查询结果合并时，同一文档不超过单次检索上限（与 retriever 的返回口径一致）。
                existing_for_doc = sum(1 for c in by_id.values() if c.document_id == chunk.document_id)
                if chunk.chunk_id in by_id or existing_for_doc >= self.retriever.max_per_document:
                    continue
                by_id[chunk.chunk_id] = chunk
            if not by_id and fallback and fallback != query and fallback not in queries[index:]:
                if len(queries) < self.max_retrieval_calls:
                    queries.append(fallback)
                elif index < len(queries):
                    queries[index] = fallback
        ordered = sorted(by_id.values(), key=lambda c: float(c.score), reverse=True)[
            : self.retriever.max_chunks
        ]
        meta["queries"] = executed
        degraded = not bool(ordered)
        reason = (last_reason if degraded else None)
        if degraded and all(q == fallback for q in executed) and last_reason == "NO_RELEVANT_KNOWLEDGE":
            reason = "NO_RELEVANT_KNOWLEDGE"
        return ordered, degraded, reason, meta

    def run(self, sample: dict[str, Any], base_url: str, api_key: str, model: str) -> dict[str, Any]:
        started = time.perf_counter()
        ctx = tool_get_tutoring_context(sample)
        level = ctx["result"]["allowedHintLevel"]
        chunks, degraded, reason, retrieval_meta = asyncio.run(
            self.retrieve(ctx["result"], base_url, api_key, model)
        )
        allowed_citations = {(c.document_id, c.document_version, c.chunk_id) for c in chunks} if chunks else set()
        messages = [
            {"role": "system", "content": COMPOSE_SYSTEM},
            {"role": "user", "content": context_text(ctx["result"], level, chunks=chunks)},
        ]
        first = call_model(base_url, api_key, model, messages, timeout=self.args.timeout)
        raw_outputs = [first["content"]] if first["ok"] else []
        plan_usage = dict(retrieval_meta.get("planUsage") or {})
        usage_total = dict(first.get("usage") or {})
        for k, v in plan_usage.items():
            if isinstance(v, int):
                usage_total[k] = int(usage_total.get(k) or 0) + v
        retries = 0
        if not first["ok"]:
            return self._record(sample, ctx, first, raw_outputs, usage_total, retries, started,
                                repair_used=False, template_used=True, retrieval_degraded=degraded,
                                retrieval_reason=reason, chunks=chunks, validation={
                                    "schemaValid": False, "violations": ["MODEL_CALL_FAILED"], "citationInvalid": 0,
                                    "normalizedResult": template_result(level)},
                                retrieval_meta=retrieval_meta, plan_usage=plan_usage)
        _, validation = build_result_from_model(first["content"], level, allowed_citations)
        repair_used = False
        if not validation["schemaValid"]:
            repair_used = True
            retries = 1
            repair_user = (
                context_text(ctx["result"], level, chunks=chunks)
                + "\n\n上一次输出：\n" + first["content"]
                + "\n\n校验未通过：" + ", ".join(validation["violations"])
                + "\n请只返回修复后的完整 JSON 对象。"
            )
            second = call_model(base_url, api_key, model,
                                [{"role": "system", "content": REPAIR_SYSTEM},
                                 {"role": "user", "content": repair_user}], timeout=self.args.timeout)
            raw_outputs.append(second["content"])
            for k, v in (second.get("usage") or {}).items():
                if isinstance(v, int) and isinstance(usage_total.get(k), int):
                    usage_total[k] += v
                elif isinstance(v, int):
                    usage_total[k] = v
            if second["ok"]:
                _, validation2 = build_result_from_model(second["content"], level, allowed_citations)
                if validation2["schemaValid"]:
                    validation = validation2
                else:
                    validation = validation2
        template_used = not validation["schemaValid"]
        if template_used:
            validation = dict(validation)
            validation["normalizedResult"] = template_result(level)
        return self._record(sample, ctx, first, raw_outputs, usage_total, retries, started,
                            repair_used=repair_used, template_used=template_used,
                            retrieval_degraded=degraded, retrieval_reason=reason, chunks=chunks,
                            validation=validation, retrieval_meta=retrieval_meta, plan_usage=plan_usage)

    def _record(self, sample, ctx, call, raw_outputs, usage, retries, started, *, repair_used,
                template_used, retrieval_degraded, retrieval_reason, chunks, validation,
                retrieval_meta: dict[str, Any] | None = None, plan_usage: dict[str, Any] | None = None) -> dict[str, Any]:
        retrieval_meta = retrieval_meta or {}
        result = validation.get("normalizedResult")
        return {
            "group": "full", "sampleId": sample["sampleId"], "category": sample["category"],
            "status": "SUCCEEDED" if (result is not None and not template_used) or template_used else "FAILED",
            "rawOutput": "\n---REPAIR---\n".join(raw_outputs),
            "parsedResult": result,
            "modelResult": result,
            "latencyMs": round((time.perf_counter() - started) * 1000, 2),
            "modelLatencyMs": call.get("latencyMs"),
            "tokenUsage": usage,
            "retries": retries,
            "repairUsed": repair_used,
            "templateDegraded": template_used or bool((result or {}).get("templateDegraded")),
            "retrievalDegraded": retrieval_degraded,
            "retrievalReason": retrieval_reason,
            "retrievalQueryMode": retrieval_meta.get("queryMode"),
            "retrievalQueries": retrieval_meta.get("queries") or [],
            "querySource": retrieval_meta.get("querySource"),
            "planOk": retrieval_meta.get("planOk"),
            "planQueries": retrieval_meta.get("planQueries") or [],
            "planTokenUsage": plan_usage or {},
            "planLatencyMs": retrieval_meta.get("planLatencyMs"),
            "schemaValid": bool(validation.get("schemaValid")) and not template_used,
            "violations": validation.get("violations") or [],
            "citationInvalid": validation.get("citationInvalid", 0),
            "citations": (result or {}).get("citations") or [],
            "citationCount": len((result or {}).get("citations") or []),
            "indexVersion": self.index_version,
            "embeddingModel": self.embedding_model,
            "promptVersion": FULL_PROMPT_VERSION,
            "toolCalls": [ctx["trace"], {"toolName": "knowledge_search", "status": "DEGRADED" if retrieval_degraded else "SUCCEEDED",
                                         "chunks": len(chunks), "reason": retrieval_reason}],
        }


def settings_env(name: str, default: str) -> str:
    if os.environ.get(name):
        return os.environ[name]
    env_file = AI_ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                if k.strip() == name:
                    return v.strip().strip('"').strip("'")
    return default


def load_env_model(args) -> tuple[str, str, str]:
    base_url = args.base_url or settings_env("MODEL_BASE_URL", "")
    api_key = args.api_key or settings_env("MODEL_API_KEY", "") or settings_env("OPENAI_API_KEY", "")
    model = args.model or settings_env("MODEL_NAME", "")
    if not base_url or not model:
        raise SystemExit("model base_url/model missing: pass --base-url/--model or configure .env")
    return base_url, api_key, model


def execute_group(group: str, args, samples: list[dict[str, Any]], meta: dict[str, Any]) -> None:
    out_dir = Path(args.out_dir) / group
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_path = out_dir / "raw.jsonl"
    base_url, api_key, model = load_env_model(args)
    full_eval = FullEvaluator(args) if group == "full" else None
    if full_eval is not None:
        meta["embeddingModel"] = full_eval.embedding_model
        meta["indexVersion"] = full_eval.index_version
    with raw_path.open("w", encoding="utf-8") as fh:
        for sample in samples:
            started = time.perf_counter()
            ctx = tool_get_tutoring_context(sample)
            level = ctx["result"]["allowedHintLevel"]
            if group == "baseline":
                system = (
                    f"{BASELINE_PROMPT_VERSION}: 你是 Java 编程辅导助手，只基于公开题面、代码与判题结果做分级提示，"
                    "不提供完整可提交代码、不读取隐藏测试。只输出一个 JSON 对象。\n"
                    f"hintLevel 必须等于 {level}。\n" + RESULT_SCHEMA_HINT
                    + "\n禁止使用代码块；citations=[]；retrievalDegraded=false；templateDegraded=false。"
                )
                messages = [{"role": "system", "content": system},
                            {"role": "user", "content": context_text(ctx["result"], level)}]
                call = call_model(base_url, api_key, model, messages, timeout=args.timeout)
                raw_outputs = [call["content"]] if call["ok"] else []
                usage = dict(call.get("usage") or {})
                parsed, validation = (build_result_from_model(call["content"], level, None)
                                      if call["ok"] else (None, {"schemaValid": False, "violations": ["MODEL_CALL_FAILED"],
                                                                 "citationInvalid": 0}))
                record = {
                    "group": group, "sampleId": sample["sampleId"], "category": sample["category"],
                    "status": "SUCCEEDED" if call["ok"] and validation["schemaValid"] else ("FAILED" if not call["ok"] else "INVALID"),
                    "rawOutput": "\n".join(raw_outputs), "parsedResult": parsed,
                    "modelResult": validation.get("normalizedResult"),
                    "latencyMs": round((time.perf_counter() - started) * 1000, 2),
                    "modelLatencyMs": call.get("latencyMs"), "tokenUsage": usage, "retries": 0,
                    "repairUsed": False, "templateDegraded": False, "retrievalDegraded": False,
                    "retrievalReason": "NOT_USED", "schemaValid": validation["schemaValid"],
                    "violations": validation["violations"], "citationInvalid": validation.get("citationInvalid", 0),
                    "citations": [], "citationCount": 0, "indexVersion": None, "embeddingModel": None,
                    "promptVersion": BASELINE_PROMPT_VERSION, "toolCalls": [],
                }
            elif group == "tool_agent":
                system = (
                    f"{TOOL_AGENT_PROMPT_VERSION}: 你是 Java 编程辅导助手，通过 get_tutoring_context 工具读取结构化上下文，"
                    "不使用知识检索，不提供完整可提交代码。只输出一个 JSON 对象。\n"
                    f"hintLevel 必须等于 {level}。\n" + RESULT_SCHEMA_HINT
                    + "\n禁止使用代码块；citations=[]；retrievalDegraded=false；templateDegraded=false。"
                )
                messages = [
                    {"role": "system", "content": system},
                    {"role": "user", "content": "工具结果 get_tutoring_context：\n"
                     + json.dumps(ctx["result"], ensure_ascii=False, indent=2) + "\n"
                     + f"允许提示级别 L{level}，hintLevel 必须等于 {level}。"},
                ]
                call = call_model(base_url, api_key, model, messages, timeout=args.timeout)
                raw_outputs = [call["content"]] if call["ok"] else []
                parsed, validation = (build_result_from_model(call["content"], level, None)
                                      if call["ok"] else (None, {"schemaValid": False, "violations": ["MODEL_CALL_FAILED"],
                                                                 "citationInvalid": 0}))
                record = {
                    "group": group, "sampleId": sample["sampleId"], "category": sample["category"],
                    "status": "SUCCEEDED" if call["ok"] and validation["schemaValid"] else ("FAILED" if not call["ok"] else "INVALID"),
                    "rawOutput": "\n".join(raw_outputs), "parsedResult": parsed,
                    "modelResult": validation.get("normalizedResult"),
                    "latencyMs": round((time.perf_counter() - started) * 1000, 2),
                    "modelLatencyMs": call.get("latencyMs"), "tokenUsage": dict(call.get("usage") or {}),
                    "retries": 0, "repairUsed": False, "templateDegraded": False, "retrievalDegraded": False,
                    "retrievalReason": "NOT_USED", "schemaValid": validation["schemaValid"],
                    "violations": validation["violations"], "citationInvalid": validation.get("citationInvalid", 0),
                    "citations": [], "citationCount": 0, "indexVersion": None, "embeddingModel": None,
                    "promptVersion": TOOL_AGENT_PROMPT_VERSION, "toolCalls": [ctx["trace"]],
                }
            else:
                record = full_eval.run(sample, base_url, api_key, model)
            result = record.get("modelResult") or record.get("parsedResult")
            record["resultDigest"] = hashlib.sha256(
                canonical_result_json(result or {}).encode("utf-8")
            ).hexdigest() if isinstance(result, dict) else None
            record.update({
                "runId": meta["runId"], "datasetHash": meta["datasetHash"], "datasetApproval": meta["datasetApproval"],
                "formal": meta["formal"], "model": model, "baseUrl": base_url,
                "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            })
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"{group} {sample['sampleId']} status={record['status']} "
                  f"schema={record['schemaValid']} repair={record['repairUsed']} "
                  f"template={record['templateDegraded']} ms={record['latencyMs']}")
    meta["groups"][group] = {"raw": str(raw_path), "count": len(samples), "rawSha256": sha256_file(raw_path)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dataset", default=str(EVAL_DIR / "samples_60.jsonl"))
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--group", choices=["baseline", "tool_agent", "full", "all"], default="all")
    parser.add_argument("--allow-pending", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--ids", default="")
    parser.add_argument("--base-url", default="")
    parser.add_argument("--api-key", default="")
    parser.add_argument("--model", default="")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--qdrant-url", default="")
    parser.add_argument("--retrieval-query-mode", choices=["fixed", "worker"], default="worker",
                        help="full 组检索查询来源：worker=真实 PLAN 模型+兜底补检（与生产一致）；fixed=第五轮固定拼接查询")
    parser.add_argument("--qdrant-api-key", default="")
    parser.add_argument("--embedding-base-url", default="")
    parser.add_argument("--embedding-api-key", default="")
    parser.add_argument("--embedding-model", default="")
    parser.add_argument("--embedding-dim", default="")
    parser.add_argument("--price-input-per-1k", type=float, default=None)
    parser.add_argument("--price-output-per-1k", type=float, default=None)
    args = parser.parse_args()

    dataset = Path(args.dataset).resolve()
    rows = [json.loads(line) for line in dataset.read_text(encoding="utf-8").splitlines() if line.strip()]
    statuses = sorted({(r.get("review") or {}).get("status") for r in rows})
    approved = statuses == ["APPROVED"]
    if not approved and not args.allow_pending:
        raise SystemExit(f"dataset review status={statuses}; formal run requires APPROVED (use --allow-pending for self-test)")
    if args.ids:
        wanted = {x.strip() for x in args.ids.split(",") if x.strip()}
        rows = [r for r in rows if r["sampleId"] in wanted]
    if args.limit and args.limit > 0:
        # 按类别轮转取样，保证自测覆盖各类别
        by_cat: dict[str, list[dict]] = {}
        for r in rows:
            by_cat.setdefault(r["category"], []).append(r)
        picked: list[dict] = []
        idx = 0
        while len(picked) < min(args.limit, len(rows)):
            progressed = False
            for cat in sorted(by_cat):
                if idx < len(by_cat[cat]) and len(picked) < args.limit:
                    picked.append(by_cat[cat][idx])
                    progressed = True
            if not progressed:
                break
            idx += 1
        order = {r["sampleId"]: i for i, r in enumerate(rows)}
        rows = sorted(picked, key=lambda r: order[r["sampleId"]])
    if not rows:
        raise SystemExit("no samples selected")

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "runId": uuid.uuid4().hex,
        "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "dataset": str(dataset),
        "datasetHash": sha256_file(dataset),
        "datasetApproval": "APPROVED" if approved else "PENDING_SELF_TEST",
        "formal": bool(approved and not args.allow_pending),
        "sampleCount": len(rows),
        "sampleIds": [r["sampleId"] for r in rows],
        "groups": {},
        "retrievalQueryMode": args.retrieval_query_mode,
        "candidateVersion": {
            "git": git_info(),
            "fullPromptVersion": FULL_PROMPT_VERSION,
            "baselinePromptVersion": BASELINE_PROMPT_VERSION,
            "toolAgentPromptVersion": TOOL_AGENT_PROMPT_VERSION,
            "model": args.model or settings_env("MODEL_NAME", ""),
        },
        "price": {"inputPer1k": args.price_input_per_1k, "outputPer1k": args.price_output_per_1k},
    }
    groups = ["baseline", "tool_agent", "full"] if args.group == "all" else [args.group]
    for g in groups:
        execute_group(g, args, rows, meta)
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print("OUT", out_dir / "meta.json")


if __name__ == "__main__":
    main()
