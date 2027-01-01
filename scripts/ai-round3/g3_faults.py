"""G3 F1/F2/F3 故障注入实测脚本。

用法（在 codeoj-ai-service 或仓库根目录均可）：
  python scripts/ai-round3/g3_faults.py <runDir> f1 f2 f3
受控注入的故障均来自本地 mock_model / fault_proxy / 进程停止 / DB 时钟推进，
不代表供应商真实故障；结果只写入本轮私有目录。
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "codeoj-ai-service"))

from export_evidence import export_snapshot  # noqa: E402
from g3_common import Harness, wait_until  # noqa: E402


def restore_defaults(h: Harness) -> None:
    h.mock_reset()
    h.stop_proxy()
    h.start_worker(via_proxy=False)


def run_f1(h: Harness) -> None:
    h.start_proxy()
    h.start_worker(via_proxy=True)

    # 1) Java 工具超时：首轮 tutoring-context 延迟超过 JAVA_TOOL_TIMEOUT_SECONDS=3s
    h.proxy_control(reset=True, delayBeforeMs={"tutoring-context": 6000})
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f1_tool_timeout_task"] = tid
    seen = wait_until(
        lambda: any("tutoring-context" in r["path"] for r in h.proxy_state()["requests"]),
        timeout=15, interval=0.1,
    )
    h.proxy_control(delayBeforeMs={})
    final = h.wait_task(h.client_a, tid, timeout=45)
    row = h.java_task(tid) or {}
    counts = h.task_counts(tid)
    failed_tool = [c for c in counts["toolCalls"] if c["toolName"] == "get_tutoring_context" and c["status"] != "SUCCEEDED"]
    run1 = next((r for r in counts["runs"] if r["runGeneration"] == 1), None)
    h.check(
        "F1-JAVA-TOOL-TIMEOUT", "Java 工具超时后有限重试并恢复成功，无重复助手消息",
        bool(seen) and final.get("status") == "SUCCEEDED" and row.get("attempts") == 2
        and counts["messages"].get("ASSISTANT") == 1
        and bool(failed_tool) and run1 is not None and run1.get("errorCode") == "AI_TOOL_TIMEOUT",
        {"final": final.get("status"), "attempts": row.get("attempts"), "messages": counts["messages"],
         "failedTool": failed_tool[:2], "run1": run1},
    )

    # 2) claim 响应丢失：Java 已置 RUNNING，Worker 未收到 runId；短到期后恢复扫描收敛
    h.proxy_control(reset=True, dropResponseOnce=["/claim"])
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f1_claim_lost_task"] = tid
    running = h.wait_java_task_status(tid, "RUNNING", timeout=15)
    seen_claims = wait_until(
        lambda: sum(1 for r in h.proxy_state()["requests"] if r["path"].endswith("/claim") and "ai-tasks" in r["path"]) >= 2,
        timeout=8, interval=0.2,
    )
    pre_counts = h.task_counts(tid)
    h.set_deadline_past(tid)
    final = h.wait_task(h.client_a, tid, timeout=45)
    row = h.java_task(tid) or {}
    counts = h.task_counts(tid)
    h.check(
        "F1-CLAIM-RESPONSE-LOST", "claim 响应丢失后由恢复扫描重派发，首轮无模型调用且最终成功",
        bool(running) and bool(seen_claims) and final.get("status") == "SUCCEEDED"
        and row.get("attempts") == 2 and row.get("runGeneration") == 2
        and counts["messages"].get("ASSISTANT") == 1
        and len(pre_counts["runs"]) == 0 and not pre_counts["ledgerCalls"],
        {"attempts": row.get("attempts"), "runGeneration": row.get("runGeneration"),
         "preRuns": len(pre_counts["runs"]), "preCalls": len(pre_counts["ledgerCalls"]),
         "messages": counts["messages"]},
    )

    # 3) complete 回写响应丢失：首次已写成功，重试幂等 replayed，不产生第二条助手消息
    h.proxy_control(reset=True, dropResponseOnce=["/complete"])
    t = h.new_task()
    tid = t["taskId"]
    sid = t["sessionId"]
    h.ids["f1_complete_lost_task"] = tid
    h.ids["f1_complete_lost_session"] = sid
    final = h.wait_task(h.client_a, tid, timeout=45)
    counts = h.task_counts(tid)
    complete_calls = [c for c in counts["toolCalls"] if c["toolName"] == "complete"]
    term_audits = [a for a in counts["audits"] if a == "TERMINAL"]
    h.check(
        "F1-COMPLETE-RESPONSE-LOST", "complete 响应丢失后幂等重试成功，无重复助手消息/重复终态",
        final.get("status") == "SUCCEEDED" and counts["messages"].get("ASSISTANT") == 1
        and len(complete_calls) >= 2 and len(term_audits) == 1
        and any(c["status"] != "SUCCEEDED" for c in complete_calls),
        {"messages": counts["messages"], "completeCalls": complete_calls, "terminalAudits": len(term_audits)},
    )

    # 4) 旧 run 迟到 complete/fail：在新 run 成功后发送旧 runId/代次写回
    sess = h.session(h.client_a, sid)
    old_version = int(sess.get("version") or 1)
    h.proxy_control(reset=True, delayBeforeMs={"tutoring-context": 12000})
    st, body = h.follow_up(h.client_a, sid, "请再给我一点提示", "MORE_HINT", old_version)
    tid2 = body.get("taskId") if isinstance(body, dict) else None
    h.ids["f1_stale_late_task"] = tid2
    running2 = h.wait_java_task_status(tid2, "RUNNING", timeout=15) if tid2 else None
    wait_until(lambda: any("tutoring-context" in r["path"] for r in h.proxy_state()["requests"]) and
               sum(1 for r in h.proxy_state()["requests"] if "tutoring-context" in r["path"]) >= 2, timeout=10, interval=0.1)
    old_run_id = running2["activeRunId"] if running2 else None
    old_gen = int(running2["runGeneration"]) if running2 else 0
    h.stop_worker()
    h.set_deadline_past(tid2)
    h.proxy_control(delayBeforeMs={})
    h.start_worker(via_proxy=False)
    final2 = h.wait_task(h.client_a, tid2, timeout=45)
    sess_after = h.session(h.client_a, sid)
    before_counts = h.task_counts(tid2)
    hint_before = sess_after.get("currentHintLevel")
    late_complete = {
        "runId": old_run_id, "runGeneration": old_gen, "expectedSessionVersion": old_version,
        "result": {"diagnosis": "旧 run 迟到结果", "hintLevel": 1, "hint": "旧提示", "knowledgePoints": [],
                   "citations": [], "followUpQuestion": "", "limitations": "迟到",
                   "retrievalDegraded": False, "templateDegraded": False},
        "sessionUpdate": {}, "resultDigest": "0" * 64,
    }
    headers = {"X-AI-Inner-Secret": h.creds["aiSecret"], "Content-Type": "application/json"}
    r_complete = httpx_post(f"{h.java_base}/inner/ai-runs/{tid2}/complete", late_complete, headers)
    r_fail = httpx_post(f"{h.java_base}/inner/ai-runs/{tid2}/fail",
                        {"runId": old_run_id, "runGeneration": old_gen, "errorCode": "AI_MODEL_TIMEOUT"}, headers)
    sess_final = h.session(h.client_a, sid)
    after_counts = h.task_counts(tid2)
    h.check(
        "F1-STALE-OLD-RUN", "旧 run 迟到 complete/fail 均 409 AI_STALE_RUN，不回退级别/不新增消息",
        st == 202 and running2 is not None and final2.get("status") == "SUCCEEDED"
        and r_complete.status_code == 409 and r_complete.json().get("errorCode") == "AI_STALE_RUN"
        and r_fail.status_code == 409 and r_fail.json().get("errorCode") == "AI_STALE_RUN"
        and sess_final.get("currentHintLevel") == hint_before
        and after_counts["messages"].get("ASSISTANT") == 1
        and after_counts["messages"] == before_counts["messages"]
        and (h.java_task(tid2) or {}).get("executionStatus") == "SUCCEEDED",
        {"create": st, "final": final2.get("status"), "oldRunId": old_run_id, "oldGen": old_gen,
         "completeStatus": r_complete.status_code, "completeBody": r_complete.text[:120],
         "failStatus": r_fail.status_code, "failBody": r_fail.text[:120],
         "hintBefore": hint_before, "hintAfter": sess_final.get("currentHintLevel"),
         "messages": after_counts["messages"]},
    )

    # 5) 消息进入 DLQ：Worker 持续无法连接 Java claim，5 次重投后 Reject 入 DLQ；QUEUED 超时重派发
    h.stop_proxy()
    h.purge_queue("codeoj.ai.task.dlq")
    h.start_worker(via_proxy=False, extra_env={"JAVA_BASE_URL": "http://127.0.0.1:19998/api/question"})
    t = h.new_task()
    tid = t["taskId"]
    sid = t["sessionId"]
    h.ids["f1_dlq_task"] = tid
    h.ids["f1_dlq_session"] = sid
    dlq_wait = wait_until(
        lambda: h.rabbit_queues().get("codeoj.ai.task.dlq", {}).get("messages", 0) >= 1
        and h.metric_value("ai_mq_dlq_total") >= 1,
        timeout=30, interval=0.4,
    )
    row = h.java_task(tid) or {}
    session_before = h.java_session(sid) or {}
    after_dlq = h.metric_value("ai_mq_dlq_total")
    queued_before = row.get("executionStatus") == "QUEUED" and session_before.get("activeTaskId") == tid
    h.set_queued_past(tid)
    h.start_worker(via_proxy=False)
    final = h.wait_task(h.client_a, tid, timeout=45)
    sess = h.java_session(sid) or {}
    counts = h.task_counts(tid)
    session_view = h.session(h.client_a, sid)
    # 继续追问，确认 activeTaskId 释放后可创建下一轮任务
    version = int(session_view.get("version") or 1)
    follow_st, follow_body = h.follow_up(h.client_a, sid, "为什么第一组数据没有重置？", "EXPLAIN", version)
    h.check(
        "F1-DLQ-RECOVERY", "消息入 DLQ 后 QUEUED 由恢复扫描重派发成功，activeTaskId 释放且可继续追问",
        bool(dlq_wait) and after_dlq >= 1 and queued_before
        and final.get("status") == "SUCCEEDED" and counts["messages"].get("ASSISTANT") == 1
        and sess.get("activeTaskId") is None
        and follow_st == 202 and bool(follow_body.get("taskId")),
        {"dlqMessages": h.rabbit_queues().get("codeoj.ai.task.dlq", {}).get("messages"),
         "dlqMetric": after_dlq, "queuedBeforeRecover": queued_before,
         "activeBefore": session_before.get("activeTaskId"), "final": final.get("status"),
         "attempts": (h.java_task(tid) or {}).get("attempts"),
         "activeTaskIdAfter": sess.get("activeTaskId"), "followStatus": follow_st},
    )


def httpx_post(url: str, payload: dict, headers: dict):
    import httpx
    return httpx.post(url, json=payload, headers=headers, timeout=15)


def run_f2(h: Harness) -> None:
    h.start_worker(via_proxy=False)

    # 1) 模型调用前崩溃：claim 成功、tutoring-context 阻塞期间杀 Worker
    h.start_proxy()
    h.proxy_control(reset=True, delayBeforeMs={"tutoring-context": 12000})
    h.start_worker(via_proxy=True)
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f2_before_model_task"] = tid
    running = h.wait_java_task_status(tid, "RUNNING", timeout=15)
    wait_until(lambda: any("tutoring-context" in r["path"] for r in h.proxy_state()["requests"]), timeout=10, interval=0.1)
    old_run = running["activeRunId"] if running else None
    h.stop_worker()
    old_calls = h.query("codeoj_ai", "SELECT COUNT(1) AS c FROM agent_model_call WHERE taskId=%s", (tid,))
    h.set_deadline_past(tid)
    h.proxy_control(delayBeforeMs={})
    h.start_worker(via_proxy=False)
    final = h.wait_task(h.client_a, tid, timeout=45)
    counts = h.task_counts(tid)
    old_run_calls = h.query("codeoj_ai", "SELECT COUNT(1) AS c FROM agent_model_call WHERE runId=%s", (old_run,))
    h.check(
        "F2-CRASH-BEFORE-MODEL", "模型调用前 Worker 崩溃：无幽灵模型调用，恢复后任务成功",
        running is not None and final.get("status") == "SUCCEEDED"
        and int(old_calls[0]["c"]) == 0 and int(old_run_calls[0]["c"]) == 0
        and counts["messages"].get("ASSISTANT") == 1 and (h.java_task(tid) or {}).get("attempts") == 2,
        {"oldRunId": old_run, "callsBefore": old_calls, "oldRunCalls": old_run_calls,
         "final": final.get("status"), "messages": counts["messages"]},
    )

    # 2) 模型调用后、用量落库前崩溃：compose 请求挂起时杀 Worker
    h.mock_control(mode="slow_compose", delaySeconds=6, resetCalls=True)
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f2_after_model_task"] = tid
    reserved = wait_until(
        lambda: h.query(
            "codeoj_ai",
            "SELECT id,ledgerState,settledAt,reservedInputTokens,reservedOutputTokens FROM agent_model_call "
            "WHERE taskId=%s AND purpose='COMPOSE'", (tid,),
        ), timeout=25, interval=0.15,
    )
    h.stop_worker()
    calls_after_kill = h.query(
        "codeoj_ai",
        "SELECT purpose,ledgerState,settledTokens,reservedInputTokens,reservedOutputTokens "
        "FROM agent_model_call WHERE taskId=%s ORDER BY callNo", (tid,),
    )
    h.mock_reset()
    h.set_deadline_past(tid)
    h.start_worker(via_proxy=False)
    final = h.wait_task(h.client_a, tid, timeout=50)
    counts = h.task_counts(tid)
    first_compose = next((c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE" and c["ledgerState"] == "RESERVED"), None)
    h.check(
        "F2-CRASH-AFTER-MODEL", "模型调用后用量落库前崩溃：不确定用量保持 RESERVED，不重复生效",
        bool(reserved) and final.get("status") == "SUCCEEDED"
        and first_compose is not None and first_compose.get("settledTokens") is None
        and counts["messages"].get("ASSISTANT") == 1
        and any(c["purpose"] == "COMPOSE" and c["ledgerState"] == "SETTLED" for c in counts["ledgerCalls"]),
        {"callsAtKill": calls_after_kill, "final": final.get("status"),
         "firstCompose": first_compose, "ledger": counts["ledger"], "messages": counts["messages"]},
    )

    # 3) 完成回写后 ACK 前崩溃：代理延迟 complete 响应，Java 已成功时杀 Worker；重投识别 TERMINAL
    h.start_proxy()
    h.proxy_control(reset=True, delayAfterMs={"/complete": 15000})
    h.start_worker(via_proxy=True)
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f2_after_writeback_task"] = tid
    done_row = h.wait_java_task_status(tid, "SUCCEEDED", timeout=25)
    h.stop_worker()
    before_msgs = h.query("codeoj", "SELECT role,COUNT(1) AS c FROM ai_tutoring_message WHERE taskId=%s GROUP BY role", (tid,))
    h.proxy_control(delayAfterMs={})
    h.start_worker(via_proxy=False)
    time.sleep(6)
    after_msgs = h.query("codeoj", "SELECT role,COUNT(1) AS c FROM ai_tutoring_message WHERE taskId=%s GROUP BY role", (tid,))
    audits = h.query("codeoj", "SELECT action,COUNT(1) AS c FROM ai_task_audit WHERE taskId=%s GROUP BY action", (tid,))
    runs = h.query("codeoj_ai", "SELECT runId,runGeneration,status,errorCode FROM agent_run WHERE taskId=%s", (tid,))
    queue = h.rabbit_queues().get("codeoj.ai.task.dispatch", {})
    h.check(
        "F2-CRASH-AFTER-WRITEBACK", "回写后 ACK 前崩溃：重投识别终态，不重复写助手消息",
        done_row is not None and (h.java_task(tid) or {}).get("executionStatus") == "SUCCEEDED"
        and before_msgs == after_msgs and sum(int(m["c"]) for m in after_msgs if m["role"] == "ASSISTANT") == 1
        and len(runs) == 1 and sum(int(a["c"]) for a in audits if a["action"] == "TERMINAL") == 1,
        {"javaStatus": (h.java_task(tid) or {}).get("executionStatus"), "messages": after_msgs,
         "runs": runs, "terminalCount": sum(int(a["c"]) for a in audits if a["action"] == "TERMINAL"),
         "queueUnacked": queue.get("messages_unacknowledged"), "queueReady": queue.get("messages_ready")},
    )
    h.stop_proxy()


def run_f3(h: Harness) -> None:
    h.start_worker(via_proxy=False)

    def fail_case(case: str, mode: str, expected_error: str, *, delay: float = 0.0,
                  extra_env: dict | None = None, timeout: float = 100.0):
        h.mock_control(mode=mode, delaySeconds=delay, resetCalls=True)
        h.start_worker(via_proxy=False, extra_env=extra_env)
        t = h.new_task()
        tid = t["taskId"]
        h.ids[case] = tid
        final = h.wait_task(h.client_a, tid, timeout=timeout)
        counts = h.task_counts(tid)
        row = h.java_task(tid) or {}
        h.mock_reset()
        return tid, final, counts, row

    # 超时
    tid, final, counts, row = fail_case(
        "f3_timeout", "slow_compose", "AI_MODEL_TIMEOUT", delay=3.0,
        extra_env={"MODEL_TIMEOUT_SECONDS": "2"},
    )
    composes = [c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE"]
    h.check(
        "F3-MODEL-TIMEOUT", "模型超时：每次尝试独立预留并保持 RESERVED，有限重试后 FAILED",
        final.get("status") == "FAILED" and final.get("errorCode") == "AI_MODEL_TIMEOUT"
        and row.get("attempts") == 3 and len(composes) == 6
        and all(c["ledgerState"] == "RESERVED" and c["errorCode"] == "AI_MODEL_TIMEOUT" for c in composes),
        {"final": final.get("status"), "error": final.get("errorCode"), "attempts": row.get("attempts"),
         "composeCalls": len(composes), "states": [c["ledgerState"] for c in composes]},
    )

    # 连接失败（请求未发出 -> ABORTED，释放预留）
    tid, final, counts, row = fail_case(
        "f3_connect", "normal", "AI_MODEL_UNAVAILABLE",
        extra_env={"MODEL_BASE_URL": "http://127.0.0.1:19998/v1"},
    )
    h.check(
        "F3-MODEL-CONNECT-FAILED", "连接失败：请求未发出的每次尝试标记 ABORTED，有限重试后 FAILED",
        final.get("status") == "FAILED" and final.get("errorCode") == "AI_MODEL_UNAVAILABLE"
        and row.get("attempts") == 3 and counts["ledger"] == {"ABORTED": 6},
        {"final": final.get("status"), "error": final.get("errorCode"), "attempts": row.get("attempts"),
         "ledger": counts["ledger"]},
    )

    # 429
    tid, final, counts, row = fail_case("f3_429", "rate_limit_compose", "AI_MODEL_RATE_LIMITED")
    composes = [c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE"]
    h.check(
        "F3-MODEL-429", "受控 429：有限重试、每次尝试独立 RESERVED，3 次执行后 FAILED",
        final.get("status") == "FAILED" and final.get("errorCode") == "AI_MODEL_RATE_LIMITED"
        and row.get("attempts") == 3 and len(composes) == 6
        and all(c["ledgerState"] == "RESERVED" and c["errorCode"] == "AI_MODEL_RATE_LIMITED" for c in composes),
        {"final": final.get("status"), "error": final.get("errorCode"), "attempts": row.get("attempts"),
         "composeCalls": len(composes)},
    )

    # 5xx
    tid, final, counts, row = fail_case("f3_5xx", "fail_compose", "AI_MODEL_UNAVAILABLE")
    composes = [c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE"]
    h.check(
        "F3-MODEL-5XX", "受控 5xx：有限重试、每次尝试独立 RESERVED，3 次执行后 FAILED",
        final.get("status") == "FAILED" and final.get("errorCode") == "AI_MODEL_UNAVAILABLE"
        and row.get("attempts") == 3 and len(composes) == 6
        and all(c["ledgerState"] == "RESERVED" and c["errorCode"] == "AI_MODEL_UNAVAILABLE" for c in composes),
        {"final": final.get("status"), "error": final.get("errorCode"), "attempts": row.get("attempts"),
         "composeCalls": len(composes)},
    )

    # 空内容：结构化校验判为非法 JSON，触发一次格式修复并成功
    tid, final, counts, row = fail_case("f3_empty", "empty_compose", "")
    run1 = next((r for r in counts["runs"] if r["status"] == "SUCCEEDED"), None)
    compose = [c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE"]
    repair = [c for c in counts["ledgerCalls"] if c["purpose"] == "REPAIR"]
    h.check(
        "F3-EMPTY-CONTENT", "空内容：首次 schema 非法，经 1 次格式修复仍非法，转受限模板且任务成功",
        final.get("status") == "SUCCEEDED" and len(compose) == 1 and not compose[0]["schemaValid"]
        and len(repair) == 1 and not repair[0]["schemaValid"]
        and run1 is not None and run1.get("status") == "SUCCEEDED"
        and (final.get("result") or {}).get("templateDegraded") is True,
        {"final": final.get("status"), "templateDegraded": (final.get("result") or {}).get("templateDegraded"),
         "compose": compose, "repair": repair, "runs": counts["runs"]},
    )

    # usage 缺失：保留预留全额结算
    tid, final, counts, row = fail_case("f3_missing_usage", "missing_usage_compose", "")
    compose = [c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE"]
    h.check(
        "F3-MISSING-USAGE", "模型返回缺 usage：按预留全额 SETTLED 且 actual 为空",
        final.get("status") == "SUCCEEDED" and len(compose) == 1
        and compose[0]["ledgerState"] == "SETTLED" and compose[0]["actualInputTokens"] is None
        and compose[0]["settledTokens"] == compose[0]["reservedInputTokens"] + compose[0]["reservedOutputTokens"],
        {"final": final.get("status"), "compose": compose},
    )

    # 预算不足：低预算任务不产生任何模型调用，走受限模板
    h.mock_reset()
    h.start_proxy()
    h.proxy_control(reset=True, delayBeforeMs={"/claim": 800})
    h.start_worker(via_proxy=True)
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f3_budget_insufficient"] = tid
    updated = h.execute(
        "codeoj",
        "UPDATE ai_tutoring_task SET tokenBudget=100 WHERE taskId=%s AND executionStatus='QUEUED'", (tid,),
    )
    final = h.wait_task(h.client_a, tid, timeout=30)
    counts = h.task_counts(tid)
    run = counts["runs"][0] if counts["runs"] else {}
    h.proxy_control(delayBeforeMs={})
    h.stop_proxy()
    h.start_worker(via_proxy=False)
    result = final.get("result") or {}
    h.check(
        "F3-BUDGET-INSUFFICIENT", "预算不足：零模型调用、受限模板降级且任务成功",
        updated == 1 and final.get("status") == "SUCCEEDED" and result.get("templateDegraded") is True
        and len(counts["ledgerCalls"]) == 0 and run.get("status") == "SUCCEEDED",
        {"updated": updated, "final": final.get("status"), "templateDegraded": result.get("templateDegraded"),
         "calls": len(counts["ledgerCalls"]), "run": run},
    )

    # 实际用量超预留：按实际结算并冻结该 task 后续预约定
    h.mock_control(mode="overrun_compose", resetCalls=True)
    t = h.new_task()
    tid = t["taskId"]
    h.ids["f3_overrun"] = tid
    final = h.wait_task(h.client_a, tid, timeout=30)
    counts = h.task_counts(tid)
    run = counts["runs"][0] if counts["runs"] else {}
    compose = [c for c in counts["ledgerCalls"] if c["purpose"] == "COMPOSE"]
    result = final.get("result") or {}
    reserve_after = None
    try:
        from sqlalchemy import create_engine
        from app.repositories.ledger import LedgerRepository
        engine = create_engine(
            f"mysql+pymysql://codeoj_ai:{h.creds['mysqlPassword']}@127.0.0.1:{h.mysql_port}/codeoj_ai?charset=utf8mb4"
        )
        try:
            reserve_after = LedgerRepository(engine).reserve(
                task_id=tid, run_id=str(uuid.uuid4()), call_no=99, purpose="COMPOSE",
                model="controlled-r3a", reserved_input=1, reserved_output=1, token_budget=120000,
                estimation_mode="TOKENIZER",
            )
        finally:
            engine.dispose()
    except Exception as exc:  # 记录以便报告，不吞失败
        reserve_after = f"ERROR:{exc}"
    h.mock_reset()
    compose_idx = next((i for i, c in enumerate(counts["ledgerCalls"]) if c["purpose"] == "COMPOSE"), -1)
    h.check(
        "F3-OVERRUN", "实际用量超预留：SETTLED 记账为实际用量，模板降级且该 task 后续预留被冻结",
        final.get("status") == "SUCCEEDED" and result.get("templateDegraded") is True
        and len(compose) == 1 and compose[0]["ledgerState"] == "SETTLED"
        and compose[0]["settledTokens"] == 1999998
        and compose[0]["settledTokens"] > compose[0]["reservedInputTokens"] + compose[0]["reservedOutputTokens"]
        and compose_idx == len(counts["ledgerCalls"]) - 1 and reserve_after is None,
        {"final": final.get("status"), "templateDegraded": result.get("templateDegraded"),
         "compose": compose, "calls": len(counts["ledgerCalls"]), "composeIdx": compose_idx,
         "reserveAfter": reserve_after},
    )


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: g3_faults.py <runDir> [f1 f2 f3]")
    run_dir = Path(sys.argv[1])
    suites = sys.argv[2:] or ["f1", "f2", "f3"]
    funcs = {"f1": run_f1, "f2": run_f2, "f3": run_f3}
    for index, name in enumerate(suites):
        h = Harness(run_dir, name)
        try:
            if index > 0:
                export_snapshot(run_dir, f"after-{suites[index - 1]}")
            h.reset_user_ai()
            funcs[name](h)
        except Exception as exc:  # 保留证据并标记失败
            h.check(name.upper(), f"{name} suite exception", False, {"error": repr(exc)})
        finally:
            try:
                export_snapshot(run_dir, f"after-{name}")
            except Exception as exc:
                h.check(name.upper(), "evidence export failed", False, {"error": repr(exc)})
            try:
                h.mock_reset()
                h.stop_proxy()
                h.start_worker(via_proxy=False)
            except Exception:
                pass
            code = h.finish()
            h.close()
        if code != 0:
            sys.exit(code)


if __name__ == "__main__":
    main()
