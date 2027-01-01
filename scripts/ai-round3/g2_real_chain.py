"""G2 真实模型 + 真实 Embedding 小样本闭环冒烟（只用于工程调试，不代表已人工审核发布集）。

临时把 Python AI Worker 从受控模型切换到 .env 中的真实 DeepSeek / 阿里云百炼 Embedding，
用账号 B 提交一笔真实 WA 并创建辅导任务；结束后恢复受控模型 Worker 并写回 state.json。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pymysql

WA_CODE = """import java.util.*;
public class Main { public static void main(String[] args) { Scanner in = new Scanner(System.in); int a = in.nextInt(), b = in.nextInt(); System.out.println(a - b); } }
"""


def kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
    time.sleep(2)


def wait_ready(port: int, timeout: float = 60.0) -> None:
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/readyz", timeout=4)
            last = (r.status_code, r.text[:120])
            if r.status_code == 200:
                return
        except Exception as exc:
            last = str(exc)[:120]
        time.sleep(1)
    raise RuntimeError(f"AI readyz timeout: {last}")


def start_worker(run: Path, state: dict, creds: dict, *, real: bool) -> int:
    root = Path(__file__).resolve().parents[2]
    ai_root = root / "codeoj-ai-service"
    python = ai_root / ".venv" / "Scripts" / "python.exe"
    ports = state["ports"]
    env = os.environ.copy()
    env.update({
        "MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": str(ports["MYSQL_PORT"]), "MYSQL_USER": "codeoj_ai",
        "MYSQL_PASSWORD": creds["mysqlPassword"], "MYSQL_DATABASE": "codeoj_ai",
        "REDIS_URL": f"redis://:{creds['redisPassword']}@127.0.0.1:{ports['REDIS_PORT']}/0",
        "RABBITMQ_URL": f"amqp://codeoj_ai:{creds['rabbitPassword']}@127.0.0.1:{ports['RABBITMQ_PORT']}/",
        "QDRANT_URL": f"http://127.0.0.1:{ports['QDRANT_PORT']}", "QDRANT_API_KEY": "",
        "JAVA_BASE_URL": f"http://127.0.0.1:{ports['QUESTION_PORT']}/api/question",
        "AI_TUTORING_ENABLED": "true", "AI_INNER_AUTH_SECRET": creds["aiSecret"],
        "HOST": "127.0.0.1", "PORT": str(state["aiPort"]),
    })
    if not real:
        env.update({
            "MODEL_BASE_URL": f"http://127.0.0.1:{state['mockModelPort']}/v1",
            "MODEL_API_KEY": "controlled-local", "MODEL_NAME": "controlled-r3a",
            "MODEL_TOKENIZER": "deepseek_v4",
        })
    else:
        # 移除可能继承的外部覆盖，让 Settings 从 .env 读取真实模型与 Embedding 配置
        for key in ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME", "EMBEDDING_BASE_URL",
                    "EMBEDDING_API_KEY", "EMBEDDING_MODEL", "EMBEDDING_DIM"):
            env.pop(key, None)
    suffix = "real" if real else "controlled"
    out = open(run / "logs" / f"ai-service.{suffix}.out.log", "ab")
    err = open(run / "logs" / f"ai-service.{suffix}.err.log", "ab")
    proc = subprocess.Popen(
        [str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(state["aiPort"])],
        cwd=str(ai_root), env=env, stdout=out, stderr=err,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
    )
    state["aiPid"] = proc.pid
    (run / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    wait_ready(state["aiPort"])
    return proc.pid


def reset_user_ai(run: Path, state: dict, creds: dict, user_id: int) -> None:
    conn = pymysql.connect(host="127.0.0.1", port=int(state["ports"]["MYSQL_PORT"]), user="root",
                           password=creds["mysqlRoot"], database="codeoj", charset="utf8mb4")
    try:
        with conn.cursor() as cur:
            cur.execute("SET FOREIGN_KEY_CHECKS=0")
            task_ids = "SELECT taskId FROM ai_tutoring_task WHERE userId=%s"
            session_ids = "SELECT sessionId FROM ai_tutoring_session WHERE userId=%s"
            cur.execute(f"DELETE FROM ai_task_audit WHERE taskId IN ({task_ids})", (user_id,))
            cur.execute(f"DELETE FROM ai_task_outbox WHERE taskId IN ({task_ids})", (user_id,))
            cur.execute(f"DELETE FROM ai_tutoring_message WHERE sessionId IN ({session_ids})", (user_id,))
            cur.execute("DELETE FROM ai_tutoring_task WHERE userId=%s", (user_id,))
            cur.execute("DELETE FROM ai_tutoring_session WHERE userId=%s", (user_id,))
            cur.execute("SET FOREIGN_KEY_CHECKS=1")
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    run = Path(sys.argv[1]).resolve()
    state = json.loads((run / "state.json").read_text(encoding="utf-8"))
    seed = json.loads((run / "seed.json").read_text(encoding="utf-8"))
    creds = json.loads((run / "credentials.json").read_text(encoding="utf-8"))
    gw = state["gatewayUrl"].rstrip("/")
    c = httpx.Client(base_url=gw, timeout=30)

    def submit_and_wait(code: str) -> tuple[str, dict]:
        key = uuid.uuid4().hex
        r = c.post("/api/question/question_submit/do",
                   json={"questionId": int(seed["questionId"]), "language": "java", "code": code, "requestKey": key},
                   headers={"Idempotency-Key": key})
        assert r.status_code == 202 and r.json().get("code") == 0, r.text[:300]
        sid = str(r.json()["data"])
        deadline = time.time() + 60
        last = {}
        while time.time() < deadline:
            rr = c.get(f"/api/submissions/{sid}")
            if rr.status_code == 200 and rr.json().get("code") == 0:
                last = rr.json()["data"]
                if ((last.get("judgeInfo") or {}).get("verdict")
                        or last.get("executionStatus") in ("COMPLETED", "FAILED", "NEEDS_ATTENTION")):
                    return sid, last
            time.sleep(0.8)
        raise RuntimeError(f"judge timeout {sid} {last}")

    evidence: dict = {"mode": "real-model+real-embedding", "note": "engineering smoke, dataset not human-approved"}
    real_pid = None
    try:
        login = c.post("/api/user/login", json={"userAccount": seed["accountB"], "userPassword": seed["password"]}).json()
        assert login.get("code") == 0
        user_b = int(login["data"]["id"])
        reset_user_ai(run, state, creds, user_b)
        wal_sid, wa = submit_and_wait(WA_CODE)
        evidence["submission"] = {"id": wal_sid, "verdict": (wa.get("judgeInfo") or {}).get("verdict"),
                                  "executionStatus": wa.get("executionStatus"), "judgeInfo": wa.get("judgeInfo")}

        old_pid = int(state.get("aiPid") or 0)
        if old_pid:
            kill_tree(old_pid)
        real_pid = start_worker(run, state, creds, real=True)
        evidence["worker"] = "real(.env deepseek-flash + qwen3.7-text-embedding-flash)"

        key = uuid.uuid4().hex
        t0 = time.perf_counter()
        cr = c.post("/api/question/ai/tutoring/tasks", json={"submissionId": wal_sid, "requestKey": key})
        body = cr.json()
        evidence["create"] = {"http": cr.status_code, "taskId": body.get("taskId"), "sessionId": body.get("sessionId")}
        task = {}
        deadline = time.time() + 90
        tid = body.get("taskId")
        if tid:
            while time.time() < deadline:
                tr = c.get(f"/api/question/ai/tutoring/tasks/{tid}")
                if tr.status_code == 200:
                    task = tr.json()
                    if task.get("status") in ("SUCCEEDED", "FAILED"):
                        break
                time.sleep(1)
        elapsed = round(time.perf_counter() - t0, 2)
        res = task.get("result") or {}
        evidence["task"] = {"taskId": tid, "status": task.get("status"), "elapsedSeconds": elapsed,
                            "allowedHintLevel": task.get("allowedHintLevel"),
                            "hintLevel": res.get("hintLevel"), "retrievalDegraded": res.get("retrievalDegraded"),
                            "templateDegraded": res.get("templateDegraded"),
                            "citationCount": len(res.get("citations") or []),
                            "citations": res.get("citations"),
                            "errorCode": task.get("errorCode"), "userMessage": task.get("userMessage"),
                            "resultKeys": sorted(res.keys())}
        ok = (evidence["submission"]["verdict"] == "WA" and cr.status_code == 202
              and task.get("status") == "SUCCEEDED" and res.get("hintLevel") == 1
              and res.get("retrievalDegraded") is False and len(res.get("citations") or []) >= 1)
        evidence["ok"] = bool(ok)
        out_dir = run / "g2"
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "real-chain-evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(evidence, ensure_ascii=False, indent=2))
    finally:
        # 恢复受控模型 Worker
        try:
            pid = int(state.get("aiPid") or 0)
            if pid and pid != int(state.get("mockPid") or 0):
                kill_tree(pid)
            start_worker(run, state, creds, real=False)
        except Exception as exc:
            print("RESTORE FAILED", exc)
        c.close()
    if not evidence.get("ok"):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
