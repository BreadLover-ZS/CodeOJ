"""G3 可复跑脚本公共工具：独立栈 API/DB/Worker/故障代理控制。不打印凭据。"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Callable

import httpx
import pymysql

ROOT = Path(__file__).resolve().parents[2]
AI_ROOT = ROOT / "codeoj-ai-service"
PYTHON = AI_ROOT / ".venv" / "Scripts" / "python.exe"

WA_CODE = """import java.util.*;
public class Main {
  public static void main(String[] args) {
    Scanner in = new Scanner(System.in);
    int a = in.nextInt(), b = in.nextInt();
    System.out.println(a - b);
  }
}
"""
AC_CODE = """import java.util.*;
public class Main {
  public static void main(String[] args) {
    Scanner in = new Scanner(System.in);
    while (in.hasNextInt()) {
      int a = in.nextInt(), b = in.nextInt();
      System.out.println(a + b);
    }
  }
}
"""


def wait_until(fn: Callable[[], Any], timeout: float = 30.0, interval: float = 0.25):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(interval)
    return last


class Harness:
    def __init__(self, run_dir: Path, suite: str):
        self.run_dir = Path(run_dir)
        self.suite = suite
        self.state = json.loads((self.run_dir / "state.json").read_text(encoding="utf-8"))
        self.seed = json.loads((self.run_dir / "seed.json").read_text(encoding="utf-8"))
        self.creds = json.loads((self.run_dir / "credentials.json").read_text(encoding="utf-8"))
        self.gw = self.state["gatewayUrl"].rstrip("/")
        self.ai_url = f"http://127.0.0.1:{self.state['aiPort']}"
        self.mock_url = f"http://127.0.0.1:{self.state['mockModelPort']}"
        self.mysql_port = int(self.state["ports"]["MYSQL_PORT"])
        self.question_port = int(self.state["ports"]["QUESTION_PORT"])
        self.judge_port = int(self.state["ports"]["JUDGE_PORT"])
        self.java_base = f"http://127.0.0.1:{self.question_port}/api/question"
        self.client_a = httpx.Client(base_url=self.gw, timeout=30.0)
        self.client_b = httpx.Client(base_url=self.gw, timeout=30.0)
        self.public = httpx.Client(base_url=self.gw, timeout=30.0)
        self.checks: list[dict[str, Any]] = []
        self.ids: dict[str, Any] = {}
        self.evidence: dict[str, Any] = {
            "suite": suite, "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "checks": self.checks,
        }
        self._proxy: subprocess.Popen | None = None
        self._worker_logs: list[Any] = []
        self.user_a = self.login(self.client_a, self.seed["accountA"])
        self.login(self.client_b, self.seed["accountB"])
        self.proxy_port = 18105

    def close(self) -> None:
        for c in (self.client_a, self.client_b, self.public):
            c.close()
        self.stop_proxy()

    def db(self, database: str):
        if database == "codeoj":
            return pymysql.connect(
                host="127.0.0.1", port=self.mysql_port, user="root", password=self.creds["mysqlRoot"],
                database="codeoj", charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
            )
        return pymysql.connect(
            host="127.0.0.1", port=self.mysql_port, user="codeoj_ai", password=self.creds["mysqlPassword"],
            database="codeoj_ai", charset="utf8mb4", cursorclass=pymysql.cursors.DictCursor,
        )

    def query(self, database: str, sql: str, args: tuple = ()) -> list[dict[str, Any]]:
        conn = self.db(database)
        try:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return list(cur.fetchall())
        finally:
            conn.close()

    def scalar(self, database: str, sql: str, args: tuple = ()):
        rows = self.query(database, sql, args)
        if not rows:
            return None
        return list(rows[0].values())[0]

    def execute(self, database: str, sql: str, args: tuple = ()) -> int:
        conn = self.db(database)
        try:
            with conn.cursor() as cur:
                n = cur.execute(sql, args)
            conn.commit()
            return n
        finally:
            conn.close()

    def check(self, case: str, name: str, ok: bool, detail: Any = None, controlled: bool = True) -> None:
        row = {"case": case, "name": name, "ok": bool(ok), "controlled": controlled, "detail": detail}
        self.checks.append(row)
        print(("PASS" if ok else "FAIL"), case, name, "" if ok else json.dumps(detail, ensure_ascii=False, default=str)[:500])

    def finish(self) -> int:
        self.evidence["finishedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.evidence["ids"] = self.ids
        self.evidence["passed"] = sum(1 for c in self.checks if c["ok"])
        self.evidence["failed"] = sum(1 for c in self.checks if not c["ok"])
        out_dir = self.run_dir / "g3"
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / f"{self.suite}-evidence.json"
        target.write_text(json.dumps(self.evidence, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(f"SUMMARY suite={self.suite} pass={self.evidence['passed']} fail={self.evidence['failed']} file={target}")
        return 0 if self.evidence["failed"] == 0 else 1

    # --- 账号/API ---
    def login(self, client: httpx.Client, account: str) -> int:
        r = client.post("/api/user/login", json={"userAccount": account, "userPassword": self.seed["password"]})
        body = r.json()
        if r.status_code != 200 or body.get("code") != 0:
            raise RuntimeError(f"login failed {account}: {r.status_code}")
        return int(body["data"]["id"])

    def reset_user_ai(self, user_id: int | None = None) -> None:
        user_id = self.user_a if user_id is None else user_id
        conn = self.db("codeoj")
        try:
            with conn.cursor() as cur:
                cur.execute("SET FOREIGN_KEY_CHECKS=0")
                task_ids = "SELECT taskId FROM ai_tutoring_task WHERE userId=%s"
                session_ids = "SELECT sessionId FROM ai_tutoring_session WHERE userId=%s"
                for table, where in (
                    ("ai_task_audit", f"taskId IN ({task_ids})"),
                    ("ai_task_outbox", f"taskId IN ({task_ids})"),
                    ("ai_tutoring_message", f"sessionId IN ({session_ids})"),
                ):
                    cur.execute(f"DELETE FROM {table} WHERE {where}", (user_id,))
                cur.execute("DELETE FROM ai_tutoring_task WHERE userId=%s", (user_id,))
                cur.execute("DELETE FROM ai_tutoring_session WHERE userId=%s", (user_id,))
                cur.execute("SET FOREIGN_KEY_CHECKS=1")
            conn.commit()
        finally:
            conn.close()

    def submit(self, client: httpx.Client, code: str) -> str:
        key = uuid.uuid4().hex
        r = client.post(
            "/api/question/question_submit/do",
            json={"questionId": int(self.seed["questionId"]), "language": "java", "code": code, "requestKey": key},
            headers={"Idempotency-Key": key},
        )
        if r.status_code != 202 or r.json().get("code") != 0:
            raise RuntimeError(f"submit failed: {r.status_code} {r.text[:200]}")
        return str(r.json()["data"])

    def wait_submission(self, client: httpx.Client, sid: str, timeout: float = 60.0) -> dict:
        deadline = time.time() + timeout
        last: dict = {}
        while time.time() < deadline:
            r = client.get(f"/api/submissions/{sid}")
            if r.status_code == 200 and r.json().get("code") == 0:
                last = r.json()["data"]
                verdict = (last.get("judgeInfo") or {}).get("verdict")
                if last.get("executionStatus") in ("COMPLETED", "FAILED", "NEEDS_ATTENTION") or verdict:
                    return last
            time.sleep(0.5)
        raise RuntimeError(f"submission timeout {sid}: {last}")

    def create_task(self, client: httpx.Client, submission_id: str) -> tuple[int, dict]:
        key = uuid.uuid4().hex
        r = client.post("/api/question/ai/tutoring/tasks", json={"submissionId": submission_id, "requestKey": key})
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:200]}
        return r.status_code, body

    def new_task(self, code: str = WA_CODE, client: httpx.Client | None = None) -> dict[str, Any]:
        client = client or self.client_a
        sid = self.submit(client, code)
        sub = self.wait_submission(client, sid)
        st, body = self.create_task(client, sid)
        if st not in (200, 202) or not body.get("taskId"):
            raise RuntimeError(f"create task failed: {st} {body}")
        return {
            "submissionId": sid, "taskId": body["taskId"], "sessionId": body["sessionId"],
            "createStatus": st, "sessionVersion": body.get("sessionVersion"), "verdict": (sub.get("judgeInfo") or {}).get("verdict"),
        }

    def follow_up(self, client: httpx.Client, session_id: str, content: str, intent: str, version: int) -> tuple[int, dict]:
        key = uuid.uuid4().hex
        r = client.post(
            f"/api/question/ai/tutoring/sessions/{session_id}/messages",
            json={"content": content, "intent": intent, "requestKey": key, "expectedSessionVersion": version},
        )
        try:
            return r.status_code, r.json()
        except Exception:
            return r.status_code, {"raw": r.text[:200]}

    def task(self, client: httpx.Client, task_id: str) -> dict:
        r = client.get(f"/api/question/ai/tutoring/tasks/{task_id}")
        try:
            return r.json()
        except Exception:
            return {"httpStatus": r.status_code, "raw": r.text[:200]}

    def session(self, client: httpx.Client, session_id: str) -> dict:
        r = client.get(f"/api/question/ai/tutoring/sessions/{session_id}")
        return r.json() if r.status_code == 200 else {"httpStatus": r.status_code}

    def wait_task(self, client: httpx.Client, task_id: str, timeout: float = 60.0) -> dict:
        deadline = time.time() + timeout
        last: dict = {}
        while time.time() < deadline:
            last = self.task(client, task_id)
            if last.get("status") in ("SUCCEEDED", "FAILED"):
                return last
            time.sleep(0.4)
        return {"status": "TIMEOUT", "last": last}

    def java_task(self, task_id: str) -> dict | None:
        rows = self.query("codeoj", "SELECT * FROM ai_tutoring_task WHERE taskId=%s", (task_id,))
        return rows[0] if rows else None

    def java_session(self, session_id: str) -> dict | None:
        rows = self.query("codeoj", "SELECT * FROM ai_tutoring_session WHERE sessionId=%s", (session_id,))
        return rows[0] if rows else None

    def wait_java_task_status(self, task_id: str, status: str, timeout: float = 30.0) -> dict | None:
        def probe():
            row = self.java_task(task_id)
            return row if row and row["executionStatus"] == status else None
        return wait_until(probe, timeout=timeout, interval=0.15)

    def task_counts(self, task_id: str) -> dict[str, Any]:
        msgs = self.query("codeoj", "SELECT role, COUNT(1) AS c FROM ai_tutoring_message WHERE taskId=%s GROUP BY role", (task_id,))
        runs = self.query("codeoj_ai", "SELECT runGeneration,status,traceId,runId,errorCode FROM agent_run WHERE taskId=%s ORDER BY runGeneration", (task_id,))
        calls = self.query("codeoj_ai", "SELECT ledgerState,COUNT(1) AS c FROM agent_model_call WHERE taskId=%s GROUP BY ledgerState", (task_id,))
        audits = self.query("codeoj", "SELECT action,reason FROM ai_task_audit WHERE taskId=%s ORDER BY createdAt", (task_id,))
        return {
            "messages": {m["role"]: int(m["c"]) for m in msgs},
            "runs": runs,
            "ledger": {c["ledgerState"]: int(c["c"]) for c in calls},
            "ledgerCalls": self.query(
                "codeoj_ai",
                "SELECT callNo,purpose,ledgerState,reservedInputTokens,reservedOutputTokens,actualInputTokens,"
                "actualOutputTokens,settledTokens,httpStatus,errorCode,schemaValid,latencyMs "
                "FROM agent_model_call WHERE taskId=%s ORDER BY callNo", (task_id,),
            ),
            "toolCalls": self.query(
                "codeoj_ai",
                "SELECT t.runId,t.toolName,t.status,t.errorCode,t.latencyMs FROM agent_tool_call t "
                "JOIN agent_run r ON r.runId=t.runId WHERE r.taskId=%s ORDER BY t.createdAt",
                (task_id,),
            ),
            "audits": [a["action"] for a in audits],
        }

    def set_deadline_past(self, task_id: str) -> None:
        self.execute("codeoj", "UPDATE ai_tutoring_task SET executionDeadlineAt=DATE_SUB(UTC_TIMESTAMP(6), INTERVAL 2 SECOND) WHERE taskId=%s", (task_id,))

    def set_queued_past(self, task_id: str) -> None:
        self.execute("codeoj", "UPDATE ai_tutoring_task SET queuedAt=DATE_SUB(UTC_TIMESTAMP(6), INTERVAL 120 SECOND) WHERE taskId=%s", (task_id,))

    # --- 受控模型 / Worker / 故障代理 ---
    def mock_control(self, **kwargs) -> dict:
        r = httpx.post(f"{self.mock_url}/control", json=kwargs, timeout=5)
        r.raise_for_status()
        return r.json()

    def mock_reset(self) -> None:
        self.mock_control(mode="normal", delaySeconds=0, resetCalls=True)

    def stop_worker(self) -> None:
        pid = self.state.get("aiPid")
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
        deadline = time.time() + 8
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.ai_url}/healthz", timeout=0.5)
                if r.status_code >= 0:
                    time.sleep(0.3)
            except Exception:
                break
        self.state["aiPid"] = None
        (self.run_dir / "state.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def start_worker(self, *, via_proxy: bool = False, extra_env: dict[str, str] | None = None) -> int:
        self.stop_worker()
        ports = self.state["ports"]
        env = os.environ.copy()
        env.update({
            "MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": str(self.mysql_port), "MYSQL_USER": "codeoj_ai",
            "MYSQL_PASSWORD": self.creds["mysqlPassword"], "MYSQL_DATABASE": "codeoj_ai",
            "REDIS_URL": f"redis://:{self.creds['redisPassword']}@127.0.0.1:{ports['REDIS_PORT']}/0",
            "RABBITMQ_URL": f"amqp://codeoj_ai:{self.creds['rabbitPassword']}@127.0.0.1:{ports['RABBITMQ_PORT']}/",
            "QDRANT_URL": f"http://127.0.0.1:{ports['QDRANT_PORT']}", "QDRANT_API_KEY": "",
            "JAVA_BASE_URL": self.java_base if not via_proxy else f"http://127.0.0.1:{self.proxy_port}/api/question",
            "MODEL_BASE_URL": f"{self.mock_url}/v1",
            "MODEL_API_KEY": "controlled-local", "MODEL_NAME": "controlled-r3a", "MODEL_TOKENIZER": "deepseek_v4",
            "AI_TUTORING_ENABLED": "true", "AI_INNER_AUTH_SECRET": self.creds["aiSecret"],
            "HOST": "127.0.0.1", "PORT": str(self.state["aiPort"]),
        })
        if extra_env:
            env.update(extra_env)
        ts = time.strftime("%H%M%S")
        out = open(self.run_dir / "logs" / f"ai-g3-{self.suite}-{ts}.out.log", "ab")
        err = open(self.run_dir / "logs" / f"ai-g3-{self.suite}-{ts}.err.log", "ab")
        self._worker_logs.extend([out, err])
        proc = subprocess.Popen(
            [str(PYTHON), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.state["aiPort"])],
            cwd=str(AI_ROOT), env=env, stdout=out, stderr=err,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
        )
        self.state["aiPid"] = proc.pid
        (self.run_dir / "state.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        deadline = time.time() + 45
        while time.time() < deadline:
            try:
                r = httpx.get(f"{self.ai_url}/readyz", timeout=2)
                if r.status_code == 200 and "ready" in r.text.lower():
                    return proc.pid
            except Exception:
                pass
            time.sleep(0.5)
        raise RuntimeError("AI worker restart timeout")

    def start_proxy(self) -> None:
        if self._proxy and self._proxy.poll() is None:
            return
        out = open(self.run_dir / "logs" / "fault-proxy.out.log", "ab")
        err = open(self.run_dir / "logs" / "fault-proxy.err.log", "ab")
        self._worker_logs.extend([out, err])
        proc = subprocess.Popen(
            [str(PYTHON), str(ROOT / "scripts" / "ai-round3" / "fault_proxy.py"),
             "--port", str(self.proxy_port), "--target", f"http://127.0.0.1:{self.question_port}"],
            cwd=str(AI_ROOT), stdout=out, stderr=err,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
        )
        self._proxy = proc
        self.state["proxyPid"] = proc.pid
        (self.run_dir / "state.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        deadline = time.time() + 10
        while time.time() < deadline:
            try:
                if httpx.get(f"http://127.0.0.1:{self.proxy_port}/__state", timeout=1).status_code == 200:
                    return
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("fault proxy start timeout")

    def stop_proxy(self) -> None:
        pid = self.state.get("proxyPid")
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
        self.state.pop("proxyPid", None)
        (self.run_dir / "state.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")

    def proxy_control(self, **kwargs) -> None:
        r = httpx.post(f"http://127.0.0.1:{self.proxy_port}/__control", json=kwargs, timeout=5)
        r.raise_for_status()

    def proxy_state(self) -> dict:
        return httpx.get(f"http://127.0.0.1:{self.proxy_port}/__state", timeout=5).json()

    # --- 观测 ---
    def metrics_text(self) -> str:
        return httpx.get(f"{self.ai_url}/metrics", timeout=5).text

    def metrics_json(self) -> dict:
        try:
            return httpx.get(f"{self.ai_url}/metrics", timeout=5).json()
        except Exception:
            return {}

    def metric_value(self, name: str) -> float:
        data = self.metrics_json()
        if isinstance(data, dict) and name in data:
            try:
                return float(data[name])
            except Exception:
                return 0.0
        total = 0.0
        for line in self.metrics_text().splitlines():
            if line.startswith(name + " ") or line.startswith(name + "}"):
                try:
                    total += float(line.rsplit(" ", 1)[1])
                except Exception:
                    pass
        return total

    def purge_queue(self, name: str) -> None:
        token = base64.b64encode(f"codeoj_ai:{self.creds['rabbitPassword']}".encode()).decode()
        r = httpx.delete(
            f"http://127.0.0.1:{self.state['ports']['RABBITMQ_MGMT_PORT']}/api/queues/%2F/{name}/contents",
            headers={"Authorization": f"Basic {token}"}, timeout=5,
        )
        if r.status_code not in (200, 204):
            raise RuntimeError(f"purge queue failed: {r.status_code}")

    def rabbit_queues(self) -> dict[str, dict]:
        token = base64.b64encode(f"codeoj_ai:{self.creds['rabbitPassword']}".encode()).decode()
        r = httpx.get(
            f"http://127.0.0.1:{self.state['ports']['RABBITMQ_MGMT_PORT']}/api/queues",
            headers={"Authorization": f"Basic {token}"}, timeout=5,
        )
        r.raise_for_status()
        return {q["name"]: q for q in r.json()}
