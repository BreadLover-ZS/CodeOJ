"""11.2 Agent 状态机（LangGraph）：显式节点、条件边、有限循环与确定性降级。"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol

from langgraph.graph import END, StateGraph

from app.agent import prompts
from app.agent.canonical import canonical_digest
from app.agent.context import ContextBudgets, assemble_context
from app.agent.schemas import extract_json, validate_result
from app.agent.state import TutoringState
from app.core.config import Settings
from app.core.errors import ModelError, PlatformError, StaleRunError, ToolError
from app.core.model_client import ModelClient
from app.core.timeutil import utcnow
from app.core.tokens import TokenCounter
from app.observability.logging import metrics
from app.repositories.ledger import LedgerRepository
from app.tools.java_client import JavaToolClient


class Recorder(Protocol):
    def update_node(self, run_id: str, node: str) -> None: ...
    def record_tool(self, *, run_id: str, tool_name: str, args: object, status: str,
                    error_code: str | None, latency_ms: int) -> None: ...
    def record_refs(self, run_id: str, refs: list[dict[str, Any]]) -> None: ...
    def bind_session(self, run_id: str, session_id: str, session_version: int) -> None: ...
    def snapshot(self, run_id: str, kind: str, payload: dict[str, Any]) -> None: ...
    def model_call_done(self, *, run_id: str, call_no: int, purpose: str,
                        error_code: str | None, schema_valid: bool | None) -> None: ...
    def finish(self, run_id: str, **kwargs: Any) -> None: ...


class RetrieverProtocol(Protocol):
    async def search(self, query: str, language: str = "java", index_version: str | None = None): ...


@dataclass
class AgentDeps:
    settings: Settings
    java: JavaToolClient
    model: ModelClient
    counter: TokenCounter
    ledger: LedgerRepository
    retriever: RetrieverProtocol | None
    recorder: Recorder

    def budgets(self) -> ContextBudgets:
        s = self.settings
        return ContextBudgets(
            system=s.budget_system_tokens,
            question=s.budget_question_tokens,
            code=s.budget_code_tokens,
            recent=s.budget_recent_tokens,
            summary=s.budget_summary_tokens,
            retrieval=s.budget_retrieval_tokens,
            code_limit_bytes=s.code_limit_bytes,
            recent_window=s.recent_message_window,
            summary_max_chars=s.history_summary_max_chars,
        )

    def remaining(self, state: TutoringState) -> float:
        return float(state.get("deadlineAt", 0.0)) - time.monotonic()


def _now() -> float:
    return time.monotonic()


async def _tool_call(deps: AgentDeps, state: TutoringState, name: str, args: dict[str, Any], fn):
    started = time.monotonic()
    try:
        result = await fn()
    except StaleRunError:
        raise
    except ToolError as exc:
        deps.recorder.record_tool(
            run_id=state["runId"], tool_name=name, args=args,
            status="TIMEOUT" if exc.code == "AI_TOOL_TIMEOUT" else "FAILED",
            error_code=exc.code, latency_ms=int((time.monotonic() - started) * 1000),
        )
        raise
    deps.recorder.record_tool(
        run_id=state["runId"], tool_name=name, args=args, status="SUCCEEDED",
        error_code=None, latency_ms=int((time.monotonic() - started) * 1000),
    )
    return result


def _begin(deps: AgentDeps, state: TutoringState, node: str, **updates: Any) -> dict[str, Any]:
    deps.recorder.update_node(state["runId"], node)
    merged: dict[str, Any] = {"node": node, "iterations": int(state.get("iterations", 0)) + 1}
    merged.update(updates)
    return merged


def _parse_model_output(content: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """支持直接结果对象或 {result, sessionUpdate} 包络，返回 (result, sessionUpdate)。"""
    parsed = extract_json(content)
    if parsed is None:
        return None, None
    if isinstance(parsed.get("result"), dict):
        update = parsed.get("sessionUpdate") if isinstance(parsed.get("sessionUpdate"), dict) else None
        return parsed["result"], update
    return parsed, None


def _normalize_summary(value: Any, previous: str | None, max_chars: int) -> str | None:
    if value is None:
        return previous
    if not isinstance(value, str):
        return previous
    text = value.strip()
    if not text:
        return previous
    if len(text) > max_chars:
        text = text[: max_chars - 16] + "…（摘要已截断）"
    return text


# Fallback queries used when the plan model skips retrieval or returns no usable query.
FALLBACK_QUERIES: dict[str, str] = {
    "WA": "多组输入 循环 状态重置 输入处理 输出格式 边界",
    "TLE": "TLE 复杂度 双重循环 死循环 循环推进 时间复杂度",
    "RE": "数组越界 空指针 除零 栈溢出 运行时错误",
    "CE": "Java 编译错误 语法 Scanner 导入",
    "MLE": "内存限制 数组规模 递归深度",
    "OUTPUT_LIMIT": "输出格式 空格 换行 调试输出 输出超限",
}
FALLBACK_GENERIC_QUERY = "循环 状态重置 输入处理 输出格式 边界"


def build_template_result(
    *,
    allowed_hint_level: int,
    intent: str,
    verdict: str,
    retrieval_degraded: bool,
    reason: str,
    extra_notes: list[str] | None = None,
) -> dict[str, Any]:
    """bounded_fallback 受限模板：不调模型、按构造满足 Schema 与内容策略。"""
    verdict_text = verdict or "UNKNOWN"
    diagnosis = f"根据公开题面与判题结果（{verdict_text}），当前代码存在需要进一步自查的问题，请结合下列方向逐项检查。"
    hints = {
        1: "建议先对照题目要求检查输入读取方式、循环条件和边界情况，并用题面中的最小样例在本地手动推演一遍。",
        2: "请重点检查：输入是否按题目要求全部读取，循环内需要在每轮开始重置的状态是否已初始化，以及下标与边界是否正确。",
        3: "按步骤自查：1）用公开样例手工执行代码并记录每轮变量值；2）检查循环条件与状态重置；3）核对输出格式与样例是否一致。",
    }
    hint = hints.get(allowed_hint_level, hints[1])
    reason_text = {
        "BUDGET_EXHAUSTED": "本次调用预算不足",
        "DEADLINE": "本次执行时间不足",
        "OUTPUT_INVALID": "模型输出未通过校验",
        "NO_RETRIEVER": "未启用知识检索",
    }.get(reason, "服务降级")
    limitation_parts = [f"本次为受限模板降级输出（{reason_text}），未调用模型，未读取隐藏测试数据"]
    if retrieval_degraded:
        limitation_parts.append("未检索到可靠知识依据")
    if allowed_hint_level >= 3:
        limitation_parts.append("已达到最高提示级别")
    if extra_notes:
        limitation_parts.extend(extra_notes)
    limitations = "；".join(limitation_parts)[:300]
    return {
        "diagnosis": diagnosis,
        "hintLevel": allowed_hint_level,
        "hint": hint,
        "knowledgePoints": ["自查清单"],
        "citations": [],
        "followUpQuestion": "",
        "limitations": limitations,
        "retrievalDegraded": bool(retrieval_degraded),
        "templateDegraded": True,
    }


def build_graph(deps: AgentDeps):
    settings = deps.settings

    async def _call_model(
        state: TutoringState, purpose: str, messages: list[dict[str, str]]
    ) -> dict[str, Any]:
        """8.6 统一模型调用：每次 HTTP 尝试独立预留、独立结算/保留/释放；网络重试也受账本约束。"""
        if deps.remaining(state) <= 0.2:
            return {"ok": False, "budget": True, "error": "DEADLINE", "modelCalls": int(state.get("modelCalls", 0))}
        call_no = int(state.get("modelCalls", 0))
        attempts = 0
        while True:
            if deps.remaining(state) <= 0.2:
                return {"ok": False, "budget": True, "error": "DEADLINE", "modelCalls": call_no}
            call_no += 1
            payload = {"model": settings.model_name, "messages": messages, "max_tokens": settings.max_output_tokens}
            estimate = deps.counter.estimate_reservation_input(payload)
            reservation = deps.ledger.reserve(
                task_id=state["taskId"],
                run_id=state["runId"],
                call_no=call_no,
                purpose=purpose,
                model=settings.model_name,
                reserved_input=estimate.tokens,
                reserved_output=settings.max_output_tokens,
                token_budget=int(state.get("tokenBudget", settings.task_token_budget)),
                estimation_mode=estimate.mode,
            )
            if reservation is None:
                metrics.inc("ai_budget_reserve_denied_total")
                return {"ok": False, "budget": True, "error": "BUDGET_EXHAUSTED", "modelCalls": call_no}
            timeout = min(settings.model_timeout_seconds, max(0.1, deps.remaining(state)))
            started = time.monotonic()
            metrics.inc("ai_model_calls_total")
            metrics.inc(f"ai_model_calls_{purpose.lower()}_total")
            try:
                response = await deps.model.complete(
                    messages, max_tokens=settings.max_output_tokens, timeout=timeout, purpose=purpose
                )
            except ModelError as exc:
                latency = int((time.monotonic() - started) * 1000)
                metrics.observe("ai_model_latency_ms", latency)
                metrics.inc("ai_model_call_errors_total")
                metrics.inc(f"ai_model_error_{exc.code.lower()}")
                if not exc.sent:
                    deps.ledger.abort(reservation.call_id, error_code=exc.code)
                    metrics.inc("ai_model_call_aborted_total")
                else:
                    deps.ledger.note_unknown(
                        reservation.call_id, error_code=exc.code, latency_ms=latency
                    )
                    metrics.inc("ai_model_call_unknown_total")
                deps.recorder.model_call_done(
                    run_id=state["runId"], call_no=call_no, purpose=purpose,
                    error_code=exc.code, schema_valid=None,
                )
                attempts += 1
                if exc.retryable and attempts <= settings.model_max_retries and deps.remaining(state) > 0.2:
                    metrics.inc("ai_model_retries_total")
                    continue
                return {"ok": False, "error": exc.code, "modelCalls": call_no, "budget": False}
            latency = int((time.monotonic() - started) * 1000)
            metrics.observe("ai_model_latency_ms", latency)
            parsed, _ = _parse_model_output(response.content) if purpose != "PLAN" else (extract_json(response.content), None)
            schema_valid = parsed is not None
            settlement = deps.ledger.settle(
                reservation.call_id,
                actual_input=response.input_tokens,
                actual_output=response.output_tokens,
                usage_present=response.usage_present,
                http_status=response.http_status,
                schema_valid=schema_valid,
                latency_ms=latency,
            )
            metrics.inc("ai_model_calls_succeeded_total")
            if schema_valid:
                metrics.inc("ai_model_output_schema_valid_total")
            else:
                metrics.inc("ai_model_output_schema_invalid_total")
            deps.recorder.model_call_done(
                run_id=state["runId"], call_no=call_no, purpose=purpose,
                error_code=None, schema_valid=schema_valid,
            )
            if settlement.overrun:
                # 实际用量超过预留：按实际结算并冻结该 task 后续所有模型调用（8.6）
                metrics.inc("ai_budget_overrun_total")
                return {
                    "ok": False, "budget": True, "error": "BUDGET_EXHAUSTED",
                    "modelCalls": call_no, "budgetOverrun": True, "raw": response.content,
                }
            return {
                "ok": True, "raw": response.content, "modelCalls": call_no,
                "budgetOverrun": False,
            }

    async def prepare(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "prepare")
        task_id = state["taskId"]
        run_id = state["runId"]
        run_gen = int(state["runGeneration"])
        try:
            tutoring = await _tool_call(
                deps, state, "get_tutoring_context",
                {"taskId": task_id, "runId": run_id, "runGeneration": run_gen},
                lambda: deps.java.tutoring_context(task_id, run_id, run_gen),
            )
            deps.recorder.snapshot(run_id, "TUTORING_CONTEXT", tutoring)
            turn_no = int((tutoring.get("task") or {}).get("turnNo", state.get("turnNo", 1)))
            session: dict[str, Any] | None = None
            if turn_no > 1:
                session = await _tool_call(
                    deps, state, "get_session_context",
                    {"taskId": task_id, "runId": run_id, "runGeneration": run_gen},
                    lambda: deps.java.session_context(task_id, run_id, run_gen),
                )
                deps.recorder.snapshot(run_id, "SESSION_CONTEXT", session)
        except ToolError as exc:
            error = "AI_TOOL_TIMEOUT" if exc.code == "AI_TOOL_TIMEOUT" else "AI_CONTEXT_UNAVAILABLE"
            metrics.inc("ai_tool_errors_total")
            metrics.inc(f"ai_context_error_{error.lower()}")
            updates.update(errorCode=error, fatal=True, toolCalls=int(state.get("toolCalls", 0)) + 1)
            return updates
        tool_calls = int(state.get("toolCalls", 0)) + (2 if turn_no > 1 else 1)
        updates.update(tutoringContext=tutoring, sessionContext=session, toolCalls=tool_calls)
        if session is not None:
            deps.recorder.bind_session(
                run_id, str(session.get("sessionId") or ""), int(session.get("sessionVersion") or 0)
            )
            updates.update(
                sessionId=session.get("sessionId", ""),
                sessionVersion=session.get("sessionVersion", state.get("sessionVersion")),
                currentHintLevel=session.get("currentHintLevel", 1),
                allowedHintLevel=session.get("allowedHintLevel", state.get("allowedHintLevel", 1)),
                turnNo=turn_no,
                intent=session.get("intent", state.get("intent", "FIRST")),
                currentUserMessage=session.get("currentUserMessage"),
                historySummary=session.get("historySummary"),
                recentMessages=session.get("recentMessages") or [],
            )
        else:
            updates.update(
                currentHintLevel=0,
                turnNo=turn_no,
                currentUserMessage=None,
                historySummary=None,
                recentMessages=[],
            )
        try:
            bundle = assemble_context(
                tutoring=tutoring, session=session, counter=deps.counter,
                system_text=prompts.COMPOSE_SYSTEM, retrieval_chunks=[],
                budgets=deps.budgets(), max_input_tokens=settings.max_input_tokens,
            )
        except PlatformError as exc:
            updates.update(errorCode=exc.code, fatal=True)
            return updates
        updates.update(
            contextText=bundle.text, limitationsNotes=bundle.limitations,
            questionDegraded=bundle.question_trimmed,
            retrievalChunks=[], retrievalRefs=[],
        )
        return updates

    def plan_text(state: TutoringState) -> str:
        tutoring = state.get("tutoringContext") or {}
        judge = tutoring.get("judge") or {}
        question = tutoring.get("question") or {}
        matrix = prompts.DECISION_MATRIX.get(str(judge.get("verdict", "")), "按题面与判题结果给出分级提示。")
        intent_guide = prompts.INTENT_GUIDE.get(state.get("intent", "FIRST"), "")
        summary = (
            f"intent={state.get('intent')} turnNo={state.get('turnNo')} allowedHintLevel={state.get('allowedHintLevel')} "
            f"verdict={judge.get('verdict')}\n决策规则：{matrix}\n策略：{intent_guide}\n"
            f"题目：{question.get('title', '')}\n"
            f"已有检索片段数：{len(state.get('retrievalChunks') or [])}\n"
        )
        existing_chunks = state.get("retrievalChunks") or []
        if existing_chunks:
            summary += "已检索片段摘要：\n" + "\n".join(
                f"- {c.get('title')}: {str(c.get('content'))[:200]}" for c in existing_chunks[:4]
            ) + "\n"
        base = state.get("contextText") or ""
        return summary + "\n【上下文】\n" + base

    def fallback_queries(state: TutoringState) -> list[str]:
        """模型跳过检索时的兜底：非 AC 或追问场景按判题结果检索一次，避免无依据提示。"""
        tutoring = state.get("tutoringContext") or {}
        judge = tutoring.get("judge") or {}
        verdict = str(judge.get("verdict") or "").upper()
        base = FALLBACK_QUERIES.get(verdict)
        if base is None and (state.get("intent") in ("MORE_HINT", "EXPLAIN") or int(state.get("turnNo") or 1) > 1):
            base = FALLBACK_GENERIC_QUERY
        return [base] if base else []

    async def plan(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "plan")
        plan_calls = int(state.get("planCalls", 0)) + 1
        updates["planCalls"] = plan_calls
        if deps.remaining(state) <= 0.2:
            updates.update(fallbackReason="DEADLINE", queries=[])
            return updates
        result = await _call_model(state, "PLAN", prompts.plan_messages(plan_text(state)))
        updates["modelCalls"] = result.get("modelCalls", state.get("modelCalls", 0))
        if result.get("budgetOverrun"):
            updates["budgetOverrun"] = True
        if not result.get("ok"):
            if result.get("budget"):
                updates.update(fallbackReason=result.get("error", "BUDGET_EXHAUSTED"), queries=[])
            else:
                updates.update(errorCode=result.get("error", "AI_INTERNAL_ERROR"), queries=[])
            return updates
        parsed = extract_json(result.get("raw", ""))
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
        updates["queries"] = queries
        can_retrieve = (
            deps.retriever is not None
            and int(state.get("retrievalCount", 0)) < settings.max_retrieval_calls
        )
        if can_retrieve:
            fallback = fallback_queries(state)
            if not isinstance(parsed, dict) or not need or not queries:
                # 模型跳过检索、输出无有效查询或 PLAN 解析失败时，使用按判题结果映射的兜底查询。
                queries = fallback
            updates["queries"] = queries
        if not updates["queries"] or deps.retriever is None or int(state.get("retrievalCount", 0)) >= settings.max_retrieval_calls:
            updates["queries"] = []
        if not updates["queries"]:
            # 不再检索：没有片段时视为跳过检索的降级
            updates["retrievalDegraded"] = not bool(state.get("retrievalChunks"))
        return updates

    async def search_knowledge(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "search_knowledge")
        queries = list(state.get("queries") or [])
        remaining_calls = max(0, settings.max_retrieval_calls - int(state.get("retrievalCount", 0)))
        queries = queries[:remaining_calls]
        chunks: list[dict[str, Any]] = list(state.get("retrievalChunks") or [])
        by_id = {c["chunkId"]: c for c in chunks}
        used = int(state.get("retrievalCount", 0))
        fallback = fallback_queries(state)
        index = 0
        while index < len(queries) and used < settings.max_retrieval_calls:
            query = queries[index]
            index += 1
            started = time.monotonic()
            used += 1
            metrics.inc("ai_retrieval_calls_total")
            try:
                if deps.retriever is None:
                    raise PlatformError("AI_DEPENDENCY_UNAVAILABLE", "no retriever")
                search_result = await deps.retriever.search(
                    query, language="java", index_version=state.get("indexVersion") or None
                )
                deps.recorder.record_tool(
                    run_id=state["runId"], tool_name="search_knowledge",
                    args={"query": query}, status="SUCCEEDED",
                    error_code=None, latency_ms=int((time.monotonic() - started) * 1000),
                )
            except Exception:
                metrics.inc("ai_retrieval_errors_total")
                deps.recorder.record_tool(
                    run_id=state["runId"], tool_name="search_knowledge",
                    args={"query": query}, status="FAILED",
                    error_code="AI_DEPENDENCY_UNAVAILABLE",
                    latency_ms=int((time.monotonic() - started) * 1000),
                )
                continue
            metrics.observe("ai_retrieval_latency_ms", (time.monotonic() - started) * 1000)
            if search_result.degraded:
                metrics.inc("ai_retrieval_degraded_queries_total")
            for chunk in search_result.chunks:
                if chunk.chunk_id in by_id:
                    continue
                by_id[chunk.chunk_id] = {
                    "chunkId": chunk.chunk_id,
                    "documentId": chunk.document_id,
                    "documentVersion": chunk.document_version,
                    "title": chunk.title,
                    "content": chunk.content,
                    "score": chunk.score,
                }
            if not by_id and fallback and fallback[0] != query and fallback[0] not in queries[index:]:
                # 模型生成的查询无命中时，在剩余调用额度内改用确定性兜底查询补检一次，
                # 避免具体题面/算法词导致通用知识卡漏检；不做无限重试。
                if len(queries) < remaining_calls:
                    queries.append(fallback[0])
                elif index < len(queries):
                    queries[index] = fallback[0]
        ordered = sorted(by_id.values(), key=lambda c: float(c.get("score", 0.0)), reverse=True)[: settings.retrieval_max_chunks]
        refs = [
            {
                "documentId": c["documentId"],
                "documentVersion": c["documentVersion"],
                "chunkId": c["chunkId"],
                "score": round(float(c.get("score", 0.0)), 4),
            }
            for c in ordered
        ]
        deps.recorder.record_refs(state["runId"], refs)
        deps.recorder.snapshot(state["runId"], "RETRIEVAL", {"refs": refs})
        # 多查询中某一条无结果/失败但其他查询返回了有效片段时，本轮仍有可靠证据，不算整轮降级；
        # 只有最终没有任何片段（或跳过检索）才置 retrievalDegraded=true。
        degraded = not bool(ordered)
        updates.update(
            retrievalCount=used, retrievalChunks=ordered, retrievalRefs=refs,
            retrievalDegraded=degraded, retrievalDone=True,
            toolCalls=int(state.get("toolCalls", 0)) + (used - int(state.get("retrievalCount", 0))),
            queries=[],
        )
        return updates

    def context_for_compose(state: TutoringState) -> str:
        tutoring = state.get("tutoringContext") or {}
        session = state.get("sessionContext")
        chunks = state.get("retrievalChunks") or []
        degraded = bool(state.get("retrievalDegraded"))
        system_text = prompts.COMPOSE_SYSTEM
        bundle = assemble_context(
            tutoring=tutoring, session=session, counter=deps.counter,
            system_text=system_text, retrieval_chunks=chunks,
            budgets=deps.budgets(), max_input_tokens=settings.max_input_tokens,
        )
        text = bundle.text
        notes = list(bundle.limitations)
        if degraded:
            notes.append("未检索到可靠知识依据")
        if notes:
            text += "\n\n【必须写入 limitations 的说明】" + "；".join(notes)
        text += (
            f"\n\n【输出约束】hintLevel 必须等于 {state.get('allowedHintLevel')}；"
            "不得输出完整程序或可提交答案；citations 只能引用上面列出的检索片段四元组，没有片段时必须为空数组。"
        )
        return text

    async def compose(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "compose")
        try:
            text = context_for_compose(state)
        except PlatformError as exc:
            updates.update(errorCode=exc.code)
            return updates
        deps.recorder.snapshot(state["runId"], "FINAL_PROMPT", {"prompt": text[:60000]})
        updates["contextText"] = text
        result = await _call_model(state, "COMPOSE", prompts.compose_messages(text))
        updates["modelCalls"] = result.get("modelCalls", state.get("modelCalls", 0))
        if result.get("budgetOverrun"):
            updates["budgetOverrun"] = True
        if not result.get("ok"):
            if result.get("budget"):
                updates.update(fallbackReason=result.get("error", "BUDGET_EXHAUSTED"))
            else:
                updates.update(errorCode=result.get("error", "AI_INTERNAL_ERROR"))
            return updates
        raw = result.get("raw", "")
        parsed_result, session_update = _parse_model_output(raw)
        on = {}
        if isinstance(session_update, dict):
            on["historySummary"] = _normalize_summary(
                session_update.get("historySummary"),
                state.get("historySummary"),
                settings.history_summary_max_chars,
            )
        updates.update(modelRaw=raw, templateDegraded=False, repairAttempts=0, parsedCandidate=parsed_result)
        updates.update(on)
        return updates

    async def validate(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "validate")
        raw_text = state.get("modelRaw", "")
        parsed = state.get("parsedCandidate")
        if parsed is None:
            parsed = extract_json(raw_text)
        allowed = {
            (c["documentId"], int(c["documentVersion"]), c["chunkId"])
            for c in (state.get("retrievalChunks") or [])
        }
        def require_degraded_flag(validation):
            # 9.3/12.3：本轮实际检索降级（失败/跳过/无结果）时 retrievalDegraded 必须为 true
            if (
                validation.ok
                and state.get("retrievalDegraded")
                and validation.result is not None
                and not validation.result.get("retrievalDegraded")
            ):
                validation.ok = False
                validation.result = None
                validation.violations = list(validation.violations) + ["RETRIEVAL_DEGRADED_REQUIRED"]
            return validation

        if parsed is None:
            violations = ["SCHEMA:INVALID_JSON"]
            updates.update(result=None, validationViolations=violations, parsedCandidate=None)
            return updates
        if state.get("templateDegraded"):
            # 模板输出不再进入修复/再次降级循环
            validation = require_degraded_flag(
                validate_result(parsed, int(state.get("allowedHintLevel", 1)), allowed)
            )
            if validation.ok:
                updates.update(result=validation.result, validationViolations=[])
            else:
                updates.update(
                    result=None, validationViolations=validation.violations,
                    fallbackReason="OUTPUT_INVALID", errorCode="AI_OUTPUT_INVALID",
                )
            return updates
        validation = require_degraded_flag(
            validate_result(parsed, int(state.get("allowedHintLevel", 1)), allowed)
        )
        citation_invalid = int(state.get("citationInvalidCount", 0)) + validation.citation_invalid
        if validation.citation_invalid:
            metrics.inc("ai_citation_invalid_total", validation.citation_invalid)
        if validation.ok:
            metrics.inc("ai_validation_valid_total")
            updates.update(result=validation.result, validationViolations=[], citationInvalidCount=citation_invalid)
            return updates
        # 虚构引用：修复一次后仍非法则移除非法引用并在 limitations 注明
        only_citation = bool(validation.violations) and all(
            v.startswith("CITATION_INVALID") for v in validation.violations
        )
        if only_citation and int(state.get("repairAttempts", 0)) >= 1:
            sanitized = dict(parsed)
            allowed_list = [c for c in (parsed.get("citations") or []) if isinstance(c, dict) and (
                str(c.get("documentId", "")).strip(), c.get("documentVersion"), str(c.get("chunkId", "")).strip()
            ) in allowed]
            sanitized["citations"] = allowed_list
            base_limitations = str(sanitized.get("limitations") or "").strip()
            note = "已移除无法核实的引用"
            if note not in base_limitations:
                combined = (base_limitations + "；" + note) if base_limitations else note
                sanitized["limitations"] = combined[:300]
            if not str(sanitized.get("limitations") or "").strip():
                sanitized["limitations"] = note
            second = require_degraded_flag(
                validate_result(sanitized, int(state.get("allowedHintLevel", 1)), allowed)
            )
            if second.ok:
                updates.update(
                    result=second.result, validationViolations=[], citationInvalidCount=citation_invalid,
                )
                return updates
            validation = second
        metrics.inc("ai_validation_invalid_total")
        updates.update(
            result=None, validationViolations=validation.violations,
            citationInvalidCount=citation_invalid,
        )
        return updates

    async def repair_output(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "repair_output")
        updates["repairAttempts"] = int(state.get("repairAttempts", 0)) + 1
        updates["repairUsed"] = True
        metrics.inc("ai_format_repair_total")
        if deps.remaining(state) <= 0.2:
            updates.update(fallbackReason="DEADLINE")
            return updates
        raw = state.get("modelRaw", "")
        violations = list(state.get("validationViolations") or [])
        context_text = state.get("contextText", "")
        result = await _call_model(
            state, "REPAIR", prompts.repair_messages(context_text, raw, violations)
        )
        updates["modelCalls"] = result.get("modelCalls", state.get("modelCalls", 0))
        if result.get("budgetOverrun"):
            updates["budgetOverrun"] = True
        if not result.get("ok"):
            if result.get("budget"):
                updates.update(fallbackReason=result.get("error", "BUDGET_EXHAUSTED"))
            else:
                updates.update(errorCode=result.get("error", "AI_INTERNAL_ERROR"))
            return updates
        raw2 = result.get("raw", "")
        parsed_result, session_update = _parse_model_output(raw2)
        updates.update(modelRaw=raw2, parsedCandidate=parsed_result)
        if isinstance(session_update, dict):
            updates["historySummary"] = _normalize_summary(
                session_update.get("historySummary"),
                state.get("historySummary"),
                settings.history_summary_max_chars,
            )
        return updates

    async def bounded_fallback(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "bounded_fallback")
        tutoring = state.get("tutoringContext") or {}
        judge = tutoring.get("judge") or {}
        reason = state.get("fallbackReason") or ("OUTPUT_INVALID" if state.get("validationViolations") else "BUDGET_EXHAUSTED")
        chunks = state.get("retrievalChunks") or []
        retrieval_degraded = bool(state.get("retrievalDegraded")) or not chunks
        metrics.inc("ai_template_degraded_total")
        metrics.inc(f"ai_template_degraded_{str(reason).lower()}_total")
        template = build_template_result(
            allowed_hint_level=int(state.get("allowedHintLevel", 1)),
            intent=str(state.get("intent", "FIRST")),
            verdict=str(judge.get("verdict", "")),
            retrieval_degraded=retrieval_degraded,
            reason=reason,
            extra_notes=list(state.get("limitationsNotes") or []),
        )
        updates.update(
            templateDegraded=True, fallbackReason=reason, retrievalDegraded=retrieval_degraded,
            result=template, validationViolations=[], parsedCandidate=template,
            modelRaw=json.dumps(template, ensure_ascii=False),
        )
        return updates

    async def persist_and_complete(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "persist_and_complete")
        result = state.get("result")
        if not isinstance(result, dict):
            updates.update(errorCode="AI_OUTPUT_INVALID")
            return updates
        history_summary = state.get("historySummary")
        digest = canonical_digest(result, history_summary)
        payload = {
            "runId": state["runId"],
            "runGeneration": int(state["runGeneration"]),
            "expectedSessionVersion": int(state.get("sessionVersion", 0)),
            "result": result,
            "sessionUpdate": {"historySummary": history_summary},
            "resultDigest": digest,
        }
        last_error: Exception | None = None
        for attempt in range(3):
            try:
                response = await _tool_call(
                    deps, state, "complete",
                    {"taskId": state["taskId"], "runId": state["runId"], "runGeneration": state["runGeneration"]},
                    lambda: deps.java.complete(state["taskId"], payload),
                )
                updates.update(
                    persisted=True, completed=True, finalDigest=digest,
                    completeResponse=response,
                )
                metrics.inc("ai_runs_completed_total")
                metrics.inc("ai_runs_succeeded_total")
                if state.get("templateDegraded"):
                    metrics.inc("ai_runs_template_degraded_total")
                if state.get("retrievalDegraded"):
                    metrics.inc("ai_runs_retrieval_degraded_total")
                if state.get("repairUsed"):
                    metrics.inc("ai_runs_repaired_total")
                metrics.observe("ai_run_duration_ms", max(0.0, (_now() - float(state.get("startedAt", _now()))) * 1000))
                deps.recorder.finish(
                    state["runId"], status="SUCCEEDED", finished_at=utcnow(),
                    template_degraded=bool(state.get("templateDegraded")),
                    retrieval_degraded=bool(state.get("retrievalDegraded")),
                    repair_used=bool(state.get("repairUsed")),
                    citation_invalid_count=int(state.get("citationInvalidCount", 0)),
                )
                return updates
            except StaleRunError:
                deps.recorder.finish(state["runId"], status="ABANDONED", finished_at=utcnow(),
                                     error_code="AI_STALE_RUN")
                raise
            except ToolError as exc:
                last_error = exc
                if attempt < 2:
                    continue
        deps.recorder.finish(state["runId"], status="FAILED", finished_at=utcnow(),
                             error_code="AI_DEPENDENCY_UNAVAILABLE")
        if isinstance(last_error, ToolError):
            raise last_error
        raise ToolError("AI_DEPENDENCY_UNAVAILABLE", "complete writeback failed")

    async def record_failure(state: TutoringState) -> dict[str, Any]:
        updates = _begin(deps, state, "record_failure")
        error_code = state.get("errorCode") or "AI_INTERNAL_ERROR"
        payload = {
            "runId": state["runId"],
            "runGeneration": int(state["runGeneration"]),
            "errorCode": error_code,
        }
        try:
            response = await _tool_call(
                deps, state, "fail",
                {"taskId": state["taskId"], "runId": state["runId"], "runGeneration": state["runGeneration"]},
                lambda: deps.java.fail(state["taskId"], payload),
            )
        except StaleRunError:
            deps.recorder.finish(state["runId"], status="ABANDONED", finished_at=utcnow(),
                                 error_code="AI_STALE_RUN")
            raise
        except ToolError:
            deps.recorder.finish(state["runId"], status="FAILED", finished_at=utcnow(),
                                 error_code=error_code)
            raise
        updates.update(persisted=True, completed=True, finalErrorCode=error_code, failResponse=response)
        metrics.inc("ai_runs_completed_total")
        metrics.inc("ai_runs_failed_total")
        metrics.inc(f"ai_run_failure_{str(error_code).lower()}_total")
        metrics.observe("ai_run_duration_ms", max(0.0, (_now() - float(state.get("startedAt", _now()))) * 1000))
        deps.recorder.finish(
            state["runId"],
            status="FAILED",
            finished_at=utcnow(), error_code=error_code,
            template_degraded=bool(state.get("templateDegraded")),
            retrieval_degraded=bool(state.get("retrievalDegraded")),
            repair_used=bool(state.get("repairUsed")),
            citation_invalid_count=int(state.get("citationInvalidCount", 0)),
        )
        return updates

    # ---- 条件边 ----
    def after_prepare(state: TutoringState) -> str:
        return "record_failure" if state.get("errorCode") else "plan"

    def after_plan(state: TutoringState) -> str:
        if state.get("errorCode"):
            return "record_failure"
        if state.get("fallbackReason"):
            return "bounded_fallback"
        if state.get("queries") and int(state.get("planCalls", 0)) < 2:
            return "search_knowledge"
        # 规划阶段结束：进入 compose（由 compose 统一做预留，失败转 fallback）
        return "compose"

    def after_compose(state: TutoringState) -> str:
        if state.get("fallbackReason"):
            return "bounded_fallback"
        if state.get("errorCode"):
            return "record_failure"
        return "validate"

    def after_validate(state: TutoringState) -> str:
        if state.get("result") is not None and not state.get("validationViolations"):
            return "persist_and_complete"
        if state.get("templateDegraded"):
            return "record_failure"
        if int(state.get("repairAttempts", 0)) < settings.max_output_repairs:
            return "repair_output"
        return "bounded_fallback"

    def after_repair(state: TutoringState) -> str:
        if state.get("fallbackReason"):
            return "bounded_fallback"
        if state.get("errorCode"):
            return "record_failure"
        return "validate"

    def after_fallback(state: TutoringState) -> str:
        if state.get("result") is not None and not state.get("validationViolations"):
            return "persist_and_complete"
        return "record_failure"

    graph = StateGraph(TutoringState)
    graph.add_node("prepare", prepare)
    graph.add_node("plan", plan)
    graph.add_node("search_knowledge", search_knowledge)
    graph.add_node("compose", compose)
    graph.add_node("validate", validate)
    graph.add_node("repair_output", repair_output)
    graph.add_node("bounded_fallback", bounded_fallback)
    graph.add_node("persist_and_complete", persist_and_complete)
    graph.add_node("record_failure", record_failure)
    graph.set_entry_point("prepare")
    graph.add_conditional_edges("prepare", after_prepare, {"plan": "plan", "record_failure": "record_failure"})
    graph.add_conditional_edges(
        "plan", after_plan,
        {"search_knowledge": "search_knowledge", "compose": "compose",
         "bounded_fallback": "bounded_fallback", "record_failure": "record_failure"},
    )
    graph.add_edge("search_knowledge", "plan")
    graph.add_conditional_edges(
        "compose", after_compose,
        {"validate": "validate", "bounded_fallback": "bounded_fallback", "record_failure": "record_failure"},
    )
    graph.add_conditional_edges(
        "validate", after_validate,
        {"persist_and_complete": "persist_and_complete", "repair_output": "repair_output",
         "bounded_fallback": "bounded_fallback", "record_failure": "record_failure"},
    )
    graph.add_conditional_edges(
        "repair_output", after_repair,
        {"validate": "validate", "bounded_fallback": "bounded_fallback", "record_failure": "record_failure"},
    )
    graph.add_conditional_edges(
        "bounded_fallback", after_fallback,
        {"persist_and_complete": "persist_and_complete", "record_failure": "record_failure"},
    )
    graph.add_edge("persist_and_complete", END)
    graph.add_edge("record_failure", END)
    return graph.compile()


def initial_state(
    *,
    settings: Settings,
    task_id: str,
    run_id: str,
    run_generation: int,
    session_version: int,
    allowed_hint_level: int,
    turn_no: int,
    intent: str,
    token_budget: int,
    deadline_at: float,
    trace_id: str,
    session_id: str = "",
    index_version: str = "",
) -> TutoringState:
    return {
        "taskId": task_id,
        "runId": run_id,
        "runGeneration": run_generation,
        "sessionId": session_id,
        "sessionVersion": session_version,
        "turnNo": turn_no,
        "intent": intent,
        "allowedHintLevel": allowed_hint_level,
        "currentHintLevel": 0,
        "tokenBudget": token_budget,
        "node": "prepare",
        "iterations": 0,
        "toolCalls": 0,
        "modelCalls": 0,
        "planCalls": 0,
        "retrievalCount": 0,
        "retrievalRefs": [],
        "retrievalChunks": [],
        "retrievalDegraded": False,
        "retrievalDone": False,
        "deadlineAt": deadline_at,
        "startedAt": _now(),
        "limitationsNotes": [],
        "validationViolations": [],
        "repairUsed": False,
        "repairAttempts": 0,
        "citationInvalidCount": 0,
        "templateDegraded": False,
        "fallbackReason": None,
        "result": None,
        "historySummary": None,
        "recentMessages": [],
        "queries": [],
        "errorCode": None,
        "budgetOverrun": False,
        "fatal": False,
        "completed": False,
        "persisted": False,
        "promptVersion": settings.prompt_version,
        "model": settings.model_name,
        "indexVersion": index_version,
        "embeddingModel": settings.embedding_model,
        "traceId": trace_id,
    }
