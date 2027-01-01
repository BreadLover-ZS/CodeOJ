"""从独立测试栈导出去敏取证快照（G3/G1 共用）。

关联 Java 权威任务事件/消息计数与 Python AI 库 run/trace/代次/账本，不导出用户代码、
模型原文、密钥或隐藏用例，不修改任何数据。用法：
  python scripts/ai-round3/export_evidence.py <runDir> --label after-g1
  python scripts/ai-round3/export_evidence.py <runDir> --label f3 --task-ids id1 id2
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pymysql


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _connect(port: int, user: str, password: str, database: str):
    return pymysql.connect(
        host="127.0.0.1", port=port, user=user, password=password, database=database,
        charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
    )


def _rows(conn, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
    with conn.cursor() as cur:
        cur.execute(sql, args)
        return list(cur.fetchall())


def export_snapshot(run_dir: Path, label: str, task_ids: list[str] | None = None) -> Path:
    state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
    creds = json.loads((run_dir / "credentials.json").read_text(encoding="utf-8"))
    mysql_port = int(state["ports"]["MYSQL_PORT"])
    java_db = _connect(mysql_port, "root", creds["mysqlRoot"], "codeoj")
    ai_db = _connect(mysql_port, "codeoj_ai", creds["mysqlPassword"], "codeoj_ai")
    try:
        if task_ids:
            placeholders = ",".join(["%s"] * len(task_ids))
            tasks = _rows(
                java_db,
                f"SELECT * FROM ai_tutoring_task WHERE taskId IN ({placeholders}) ORDER BY createdAt",
                tuple(task_ids),
            )
        else:
            tasks = _rows(
                java_db,
                "SELECT * FROM ai_tutoring_task ORDER BY createdAt DESC LIMIT 500",
            )

        items: list[dict[str, Any]] = []
        for task in tasks:
            task_id = task["taskId"]
            session = _rows(
                java_db,
                "SELECT sessionId,userId,questionId,submissionId,activeTaskId,currentHintLevel,"
                "version,status,updatedAt FROM ai_tutoring_session WHERE sessionId=%s",
                (task["sessionId"],),
            )
            messages = _rows(
                java_db,
                "SELECT messageId,role,sequenceNo,createdAt,taskId FROM ai_tutoring_message "
                "WHERE taskId=%s ORDER BY sequenceNo",
                (task_id,),
            )
            audits = _rows(
                java_db,
                "SELECT action,reason,beforeVersion,afterVersion,createdAt FROM ai_task_audit "
                "WHERE taskId=%s ORDER BY createdAt,id",
                (task_id,),
            )
            outbox = _rows(
                java_db,
                "SELECT eventId,dispatchGeneration,publishState,attempts,lastError,createdAt,nextRetryAt "
                "FROM ai_task_outbox WHERE taskId=%s ORDER BY dispatchGeneration",
                (task_id,),
            )
            runs = _rows(
                ai_db,
                "SELECT runId,taskId,runGeneration,sessionId,graphNode,status,promptVersion,model,"
                "indexVersion,allowedHintLevel,sessionVersion,citationInvalidCount,templateDegraded,"
                "retrievalDegraded,repairUsed,errorCode,traceId,startedAt,deadlineAt,finishedAt "
                "FROM agent_run WHERE taskId=%s ORDER BY runGeneration,startedAt",
                (task_id,),
            )
            run_items = []
            for run in runs:
                calls = _rows(
                    ai_db,
                    "SELECT callNo,purpose,model,ledgerState,estimationMode,reservedInputTokens,"
                    "reservedOutputTokens,actualInputTokens,actualOutputTokens,settledTokens,httpStatus,"
                    "errorCode,schemaValid,latencyMs,startedAt,settledAt FROM agent_model_call "
                    "WHERE runId=%s ORDER BY callNo",
                    (run["runId"],),
                )
                tool_calls = _rows(
                    ai_db,
                    "SELECT callNo,toolName,status,errorCode,latencyMs,createdAt FROM agent_tool_call "
                    "WHERE runId=%s ORDER BY callNo",
                    (run["runId"],),
                )
                snapshots = _rows(
                    ai_db,
                    "SELECT kind,createdAt,expiresAt FROM agent_context_snapshot WHERE runId=%s",
                    (run["runId"],),
                )
                ledger_totals: dict[str, int] = {}
                for call in calls:
                    state_name = str(call["ledgerState"])
                    ledger_totals[state_name] = ledger_totals.get(state_name, 0) + 1
                run_items.append({
                    **{k: _iso(v) if k.endswith("At") else v for k, v in run.items()},
                    "ledgerStates": ledger_totals,
                    "ledgerCalls": [
                        {k: _iso(v) if k.endswith("At") else v for k, v in c.items()}
                        for c in calls
                    ],
                    "toolCalls": [
                        {k: _iso(v) if k.endswith("At") else v for k, v in c.items()}
                        for c in tool_calls
                    ],
                    "snapshotKinds": [s["kind"] for s in snapshots],
                })
            items.append({
                "taskId": task_id,
                "java": {
                    "sessionId": task["sessionId"],
                    "submissionId": str(task["submissionId"]),
                    "turnNo": task["turnNo"],
                    "intent": task["intent"],
                    "allowedHintLevel": task["allowedHintLevel"],
                    "executionStatus": task["executionStatus"],
                    "dispatchGeneration": task["dispatchGeneration"],
                    "runGeneration": task["runGeneration"],
                    "attempts": task["attempts"],
                    "activeRunId": task["activeRunId"],
                    "lastError": task["lastError"],
                    "tokenBudget": task["tokenBudget"],
                    "queuedAt": _iso(task["queuedAt"]),
                    "executionDeadlineAt": _iso(task["executionDeadlineAt"]),
                    "recoveryDeadlineAt": _iso(task["recoveryDeadlineAt"]),
                    "createdAt": _iso(task["createdAt"]),
                    "updatedAt": _iso(task["updatedAt"]),
                    "messageCounts": {
                        role: sum(1 for m in messages if m["role"] == role)
                        for role in sorted({str(m["role"]) for m in messages})
                    },
                    "messageSequence": [
                        {"role": m["role"], "sequenceNo": m["sequenceNo"], "taskId": m["taskId"],
                         "createdAt": _iso(m["createdAt"])}
                        for m in messages
                    ],
                    "auditActions": [a["action"] for a in audits],
                    "audit": [
                        {"action": a["action"], "reason": a["reason"],
                         "beforeVersion": a["beforeVersion"], "afterVersion": a["afterVersion"],
                         "createdAt": _iso(a["createdAt"])}
                        for a in audits
                    ],
                    "outbox": [
                        {**{k: _iso(v) if k.endswith("At") else v for k, v in o.items()}}
                        for o in outbox
                    ],
                },
                "session": session[0] if session else None,
                "pythonRuns": run_items,
                "traceIds": sorted({r["traceId"] for r in run_items if r.get("traceId")}),
                "runIds": [r["runId"] for r in run_items],
            })

        snapshot = {
            "schema": "codeoj-ai-evidence-v1",
            "label": label,
            "exportedAt": datetime.now(timezone.utc).isoformat(),
            "runDir": str(run_dir),
            "counts": {
                "tasks": len(items),
                "runs": sum(len(i["pythonRuns"]) for i in items),
                "modelCalls": sum(len(r["ledgerCalls"]) for i in items for r in i["pythonRuns"]),
            },
            "tasks": items,
        }
    finally:
        java_db.close()
        ai_db.close()

    snap_dir = run_dir / "evidence-snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    target = snap_dir / f"{label}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    target.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    latest = snap_dir / f"{label}-latest.json"
    latest.write_bytes(target.read_bytes())
    return target


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run_dir")
    parser.add_argument("--label", default="snapshot")
    parser.add_argument("--task-ids", nargs="*")
    args = parser.parse_args()
    out = export_snapshot(Path(args.run_dir), args.label, args.task_ids)
    print(out)


if __name__ == "__main__":
    main()
