"""G1（R3A-01~10）真实 OJ + 受控模型纵向闭环检查脚本。

只读取本次运行目录的 state/seed/credentials，不打印凭据；结果写入 runDir/g1-evidence.json。
用法：python scripts/ai-round3/g1_check.py <runDir>
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx
import pymysql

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


class G1:
    def __init__(self, run_dir: Path):
        self.run_dir = run_dir
        self.state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        self.seed = json.loads((run_dir / "seed.json").read_text(encoding="utf-8"))
        self.creds = json.loads((run_dir / "credentials.json").read_text(encoding="utf-8"))
        self.gw = self.state["gatewayUrl"].rstrip("/")
        self.mysql_port = int(self.state["ports"]["MYSQL_PORT"])
        self.evidence: dict = {"checks": [], "ids": {}, "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.client_a = httpx.Client(base_url=self.gw, timeout=30.0)
        self.client_b = httpx.Client(base_url=self.gw, timeout=30.0)
        self.public = httpx.Client(base_url=self.gw, timeout=30.0)

    def close(self) -> None:
        for c in (self.client_a, self.client_b, self.public):
            c.close()

    def check(self, case_id: str, name: str, ok: bool, detail=None) -> None:
        self.evidence["checks"].append({"case": case_id, "name": name, "ok": bool(ok), "detail": detail})
        print(("PASS" if ok else "FAIL"), case_id, name, "" if ok else detail)

    def login(self, client: httpx.Client, account: str) -> int:
        r = client.post("/api/user/login", json={"userAccount": account, "userPassword": self.seed["password"]})
        body = r.json()
        if r.status_code != 200 or body.get("code") != 0:
            raise RuntimeError(f"login failed {account}: {r.status_code} {body}")
        return int(body["data"]["id"])

    def reset_test_user_ai(self, user_id: int) -> None:
        """隔离栈内复跑前清理该测试账号的 AI 记录，避免每小时限流污染重复验收。"""
        conn = self.db()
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

    def submit(self, client: httpx.Client, code: str) -> str:
        key = uuid.uuid4().hex
        r = client.post(
            "/api/question/question_submit/do",
            json={"questionId": int(self.seed["questionId"]), "language": "java", "code": code, "requestKey": key},
            headers={"Idempotency-Key": key},
        )
        if r.status_code != 202 or r.json().get("code") != 0:
            raise RuntimeError(f"submit failed: {r.status_code} {r.text[:300]}")
        return str(r.json()["data"])

    def wait_submission(self, client: httpx.Client, sid: str, timeout: float = 60.0) -> dict:
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            r = client.get(f"/api/submissions/{sid}")
            if r.status_code == 200 and r.json().get("code") == 0:
                last = r.json()["data"]
                verdict = (last.get("judgeInfo") or {}).get("verdict")
                if last.get("executionStatus") in ("COMPLETED", "FAILED", "NEEDS_ATTENTION") or verdict:
                    return last
            time.sleep(0.8)
        raise RuntimeError(f"submission timeout {sid}: {last}")

    def create_task(self, client: httpx.Client, sid: str, key: str) -> tuple[int, dict]:
        r = client.post("/api/question/ai/tutoring/tasks", json={"submissionId": sid, "requestKey": key})
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:300]}
        return r.status_code, body

    def follow_up(self, client: httpx.Client, session_id: str, content: str, intent: str, version: int, key: str) -> tuple[int, dict]:
        r = client.post(
            f"/api/question/ai/tutoring/sessions/{session_id}/messages",
            json={"content": content, "intent": intent, "requestKey": key, "expectedSessionVersion": version},
        )
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:300]}
        return r.status_code, body

    def wait_task(self, client: httpx.Client, task_id: str, timeout: float = 45.0) -> dict:
        deadline = time.time() + timeout
        last = {}
        while time.time() < deadline:
            r = client.get(f"/api/question/ai/tutoring/tasks/{task_id}")
            if r.status_code == 200:
                last = r.json()
                if last.get("status") in ("SUCCEEDED", "FAILED"):
                    return last
            time.sleep(0.7)
        raise RuntimeError(f"task timeout {task_id}: {last}")

    def session(self, client: httpx.Client, session_id: str) -> dict:
        r = client.get(f"/api/question/ai/tutoring/sessions/{session_id}")
        if r.status_code != 200:
            raise RuntimeError(f"session read failed {r.status_code} {r.text[:200]}")
        return r.json()

    def db(self):
        return pymysql.connect(host="127.0.0.1", port=self.mysql_port, user="root",
                               password=self.creds["mysqlRoot"], database="codeoj", charset="utf8mb4",
                               cursorclass=pymysql.cursors.DictCursor)

    def db_scalar(self, sql: str, args=()):
        conn = self.db()
        try:
            with conn.cursor() as cur:
                cur.execute(sql, args)
                return cur.fetchone()
        finally:
            conn.close()

    def mock_control(self, mode: str, reset: bool = False) -> None:
        r = httpx.post(f"http://127.0.0.1:{self.state['mockModelPort']}/control", json={"mode": mode, "resetCalls": reset}, timeout=5)
        if r.status_code != 200:
            raise RuntimeError(f"mock control failed: {r.status_code}")

    def stop_ai(self) -> None:
        pid = int(self.state["aiPid"])
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
        time.sleep(2)

    def start_ai(self) -> int:
        root = Path(__file__).resolve().parents[2]
        ai_root = root / "codeoj-ai-service"
        python = ai_root / ".venv" / "Scripts" / "python.exe"
        ports = self.state["ports"]
        env = os.environ.copy()
        env.update({
            "MYSQL_HOST": "127.0.0.1", "MYSQL_PORT": str(self.mysql_port), "MYSQL_USER": "codeoj_ai",
            "MYSQL_PASSWORD": self.creds["mysqlPassword"], "MYSQL_DATABASE": "codeoj_ai",
            "REDIS_URL": f"redis://:{self.creds['redisPassword']}@127.0.0.1:{ports['REDIS_PORT']}/0",
            "RABBITMQ_URL": f"amqp://codeoj_ai:{self.creds['rabbitPassword']}@127.0.0.1:{ports['RABBITMQ_PORT']}/",
            "QDRANT_URL": f"http://127.0.0.1:{ports['QDRANT_PORT']}", "QDRANT_API_KEY": "",
            "JAVA_BASE_URL": f"http://127.0.0.1:{ports['QUESTION_PORT']}/api/question",
            "MODEL_BASE_URL": f"http://127.0.0.1:{self.state['mockModelPort']}/v1",
            "MODEL_API_KEY": "controlled-local", "MODEL_NAME": "controlled-r3a", "MODEL_TOKENIZER": "deepseek_v4",
            "AI_TUTORING_ENABLED": "true", "AI_INNER_AUTH_SECRET": self.creds["aiSecret"],
            "HOST": "127.0.0.1", "PORT": str(self.state["aiPort"]),
        })
        out = open(self.run_dir / "logs" / "ai-service.restart.out.log", "ab")
        err = open(self.run_dir / "logs" / "ai-service.restart.err.log", "ab")
        proc = subprocess.Popen(
            [str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(self.state["aiPort"])],
            cwd=str(ai_root), env=env, stdout=out, stderr=err,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
        )
        self.state["aiPid"] = proc.pid
        (self.run_dir / "state.json").write_text(json.dumps(self.state, ensure_ascii=False, indent=2), encoding="utf-8")
        deadline = time.time() + 45
        while time.time() < deadline:
            try:
                r = httpx.get(f"http://127.0.0.1:{self.state['aiPort']}/readyz", timeout=3)
                if r.status_code == 200 and "ready" in r.text.lower():
                    return proc.pid
            except Exception:
                pass
            time.sleep(0.8)
        raise RuntimeError("AI service restart timeout")

    def run(self) -> None:
        user_a = self.login(self.client_a, self.seed["accountA"])
        self.login(self.client_b, self.seed["accountB"])
        if os.environ.get("G1_KEEP_DATA", "") != "1":
            self.reset_test_user_ai(user_a)

        # R3A-01 网关与登录
        anon = self.public.get("/api/question/ai/tutoring/sessions")
        me_a = self.client_a.get("/api/user/get/login")
        ok = anon.status_code in (401, 403) or (anon.status_code == 200 and anon.json().get("code") != 0)
        self.check("R3A-01", "未登录访问被拒绝且用户 A 可经网关访问", ok and me_a.status_code == 200 and me_a.json().get("code") == 0,
                   {"anonHttp": anon.status_code, "loginCheck": me_a.status_code})

        # R3A-02 真实提交 WA -> 辅导 -> 回写；保留原提交快照
        wa_sid = self.submit(self.client_a, WA_CODE)
        wa_sub = self.wait_submission(self.client_a, wa_sid)
        self.evidence["ids"].update({"waSubmissionId": wa_sid})
        ok_wa = wa_sub.get("executionStatus") == "COMPLETED" and (wa_sub.get("judgeInfo") or {}).get("verdict") == "WA"
        key_first = uuid.uuid4().hex
        st, created = self.create_task(self.client_a, wa_sid, key_first)
        task_id = created.get("taskId")
        session_id = created.get("sessionId")
        self.evidence["ids"].update({"taskId": task_id, "sessionId": session_id, "firstRequestKey": key_first})
        task = self.wait_task(self.client_a, task_id) if task_id else {}
        result = task.get("result") or {}
        sess = self.session(self.client_a, session_id) if session_id else {}
        sess_items = sess.get("messages", {}).get("items") or []
        ok_task = (st == 202 and task.get("status") == "SUCCEEDED" and result.get("hintLevel") == 1
                   and result.get("retrievalDegraded") is False and len(result.get("citations") or []) >= 1
                   and any(m.get("taskId") == task_id and m.get("role") == "ASSISTANT" and m.get("result") for m in sess_items))
        self.check("R3A-02", "真实 WA 提交到辅导回写完整闭环", ok_wa and ok_task,
                   {"submit": wa_sub.get("judgeInfo"), "createHttp": st, "status": task.get("status"), "citations": result.get("citations")})
        self.evidence["firstRound"] = {"submission": wa_sub, "task": task, "session": sess}

        # R3A-03 创建幂等与冲突
        msg_count_0 = len(self.session(self.client_a, session_id)["messages"]["items"])
        task_count_0 = self.db_scalar("SELECT COUNT(*) AS c FROM ai_tutoring_task WHERE submissionId=%s", (wa_sid,))["c"]
        st_same, same = self.create_task(self.client_a, wa_sid, key_first)
        msg_count_1 = len(self.session(self.client_a, session_id)["messages"]["items"])
        task_count_1 = self.db_scalar("SELECT COUNT(*) AS c FROM ai_tutoring_task WHERE submissionId=%s", (wa_sid,))["c"]
        # 不同内容复用同一 key：用另一个合法提交体
        other_sid = self.submit(self.client_a, WA_CODE)
        self.wait_submission(self.client_a, other_sid)
        st_conf, conflict = self.create_task(self.client_a, other_sid, key_first)
        ok_idem = (st_same == 200 and same.get("taskId") == task_id and same.get("sessionId") == session_id
                   and st_conf == 409 and conflict.get("errorCode") == "AI_REQUEST_KEY_CONFLICT"
                   and msg_count_0 == msg_count_1 and task_count_0 == task_count_1)
        self.check("R3A-03", "同 key 同内容幂等、不同内容冲突且无额外写入", ok_idem,
                   {"sameHttp": st_same, "sameTask": same.get("taskId"), "conflictHttp": st_conf, "conflict": conflict,
                    "messages": [msg_count_0, msg_count_1], "tasks": [task_count_0, task_count_1]})

        # R3A-04 归属与准入
        b_sub = self.client_b.get(f"/api/submissions/{wa_sid}")
        b_task = self.client_b.get(f"/api/question/ai/tutoring/tasks/{task_id}")
        b_sess = self.client_b.get(f"/api/question/ai/tutoring/sessions/{session_id}")
        st_missing, missing = self.create_task(self.client_a, "999999999999999999", uuid.uuid4().hex)
        b_codes = [(r.status_code, r.json().get("code") if r.text.startswith("{") else None) for r in (b_sub, b_task, b_sess)]
        ok_owner = all(s in (404, 403) or c not in (0, None) for s, c in b_codes) and st_missing in (404, 409)
        self.check("R3A-04", "跨用户读取/创建被拒绝，不存在提交被拒绝", ok_owner,
                   {"bStatuses": b_codes, "missing": [st_missing, missing]})

        # R3A-05 多轮与提示级别（EXPLAIN 不升级、MORE_HINT 逐级到 L3 封顶）
        sess = self.session(self.client_a, session_id)
        version = int(sess["version"])
        st_ex, exr = self.follow_up(self.client_a, session_id, "我想先理解一下这轮提示的思路", "EXPLAIN", version, uuid.uuid4().hex)
        ex_task = self.wait_task(self.client_a, exr["taskId"]) if exr.get("taskId") else {}
        sess2 = self.session(self.client_a, session_id)
        ex_level = int(ex_task.get("allowedHintLevel") or 0)
        # MORE_HINT 到 L2
        st_m2, m2 = self.follow_up(self.client_a, session_id, "请再给具体一点的提示", "MORE_HINT", int(sess2["version"]), uuid.uuid4().hex)
        t2 = self.wait_task(self.client_a, m2["taskId"]) if m2.get("taskId") else {}
        sess3 = self.session(self.client_a, session_id)
        st_m3, m3 = self.follow_up(self.client_a, session_id, "再具体一点的提示", "MORE_HINT", int(sess3["version"]), uuid.uuid4().hex)
        t3 = self.wait_task(self.client_a, m3["taskId"]) if m3.get("taskId") else {}
        sess4 = self.session(self.client_a, session_id)
        st_m4, m4 = self.follow_up(self.client_a, session_id, "我已经拿到最高级别，请补一句方向", "MORE_HINT", int(sess4["version"]), uuid.uuid4().hex)
        t4 = self.wait_task(self.client_a, m4["taskId"]) if m4.get("taskId") else {}
        ok_levels = (st_ex == 202 and ex_task.get("status") == "SUCCEEDED" and ex_level == 1
                     and st_m2 == 202 and t2.get("allowedHintLevel") == 2
                     and st_m3 == 202 and t3.get("allowedHintLevel") == 3
                     and st_m4 == 202 and t4.get("allowedHintLevel") == 3)
        self.check("R3A-05a", "EXPLAIN 不升级，MORE_HINT 逐级且 L3 封顶", ok_levels,
                   {"explain": [st_ex, ex_task.get("status"), ex_level], "m2": [st_m2, t2.get("status"), t2.get("allowedHintLevel")],
                    "m3": [st_m3, t3.get("status"), t3.get("allowedHintLevel")], "m4": [st_m4, t4.get("status"), t4.get("allowedHintLevel")]})
        self.evidence["multiTurn"] = {"explain": ex_task, "moreHint2": t2, "moreHint3": t3, "moreHint3Cap": t4}

        # R3A-05b 活跃任务期间并发追问只允许一个任务
        self.mock_control("slow_compose")
        sess_c = self.session(self.client_a, session_id)
        st_c1, c1 = self.follow_up(self.client_a, session_id, "慢响应追问一", "EXPLAIN", int(sess_c["version"]), uuid.uuid4().hex)
        st_c2, c2 = self.follow_up(self.client_a, session_id, "并发追问二", "EXPLAIN", int(c1.get("sessionVersion") or sess_c["version"]), uuid.uuid4().hex)
        ct1 = self.wait_task(self.client_a, c1["taskId"], timeout=40) if c1.get("taskId") else {}
        self.mock_control("normal")
        ok_conc = st_c1 == 202 and st_c2 == 409 and not c2.get("taskId") and ct1.get("status") == "SUCCEEDED"
        self.check("R3A-05b", "活跃任务期间并发追问只允许一个任务", ok_conc,
                   {"first": [st_c1, ct1.get("status")], "second": [st_c2, c2.get("errorCode")]})

        # R3A-06 重复 MQ：重投原 outbox 事件，不应重复写消息或推进级别
        sess_before = self.session(self.client_a, session_id)
        msg_before = len(sess_before["messages"]["items"])
        level_before = sess_before["currentHintLevel"]
        outbox = self.db_scalar("SELECT payload, eventId, dispatchGeneration FROM ai_task_outbox WHERE taskId=%s ORDER BY createdAt DESC LIMIT 1", (task_id,))
        dup_ok = False
        dup_detail = {}
        if outbox:
            mgmt = f"http://127.0.0.1:{self.state['ports']['RABBITMQ_MGMT_PORT']}"
            pub = httpx.post(
                f"{mgmt}/api/exchanges/%2F/codeoj.ai.task/publish",
                auth=("codeoj_ai", self.creds["rabbitPassword"]),
                json={"properties": {"delivery_mode": 2}, "routing_key": "ai.task.dispatch", "payload": outbox["payload"], "payload_encoding": "string"},
                timeout=10,
            )
            time.sleep(3)
            sess_after = self.session(self.client_a, session_id)
            dup_ok = pub.status_code == 200 and len(sess_after["messages"]["items"]) == msg_before and int(sess_after["currentHintLevel"]) == int(level_before)
            dup_detail = {"publish": pub.status_code, "pubBody": pub.text[:120], "eventId": outbox["eventId"],
                          "messages": [msg_before, len(sess_after["messages"]["items"])], "levels": [level_before, sess_after["currentHintLevel"]]}
        self.check("R3A-06", "重复 MQ 事件被拒绝/ACK，无重复消息与级别推进", dup_ok, dup_detail)

        # R3A-07 追问版本冲突与同 key 重放
        sess_now = self.session(self.client_a, session_id)
        st_old, old_body = self.follow_up(self.client_a, session_id, "旧版本追问", "EXPLAIN", 1, uuid.uuid4().hex)
        key_retry = uuid.uuid4().hex
        st_ok, ok_body = self.follow_up(self.client_a, session_id, "读取最新版后继续追问", "EXPLAIN", int(sess_now["version"]), key_retry)
        ok_t = self.wait_task(self.client_a, ok_body["taskId"]) if ok_body.get("taskId") else {}
        st_replay, replay_body = self.follow_up(self.client_a, session_id, "读取最新版后继续追问", "EXPLAIN", int(sess_now["version"]), key_retry)
        ok_ver = (st_old == 409 and old_body.get("errorCode") == "AI_SESSION_VERSION_CONFLICT"
                  and st_ok == 202 and ok_t.get("status") == "SUCCEEDED" and st_replay == 200 and replay_body.get("taskId") == ok_body.get("taskId"))
        self.check("R3A-07", "旧 expectedSessionVersion 返回 409，最新版成功且同 key 重放同任务", ok_ver,
                   {"old": [st_old, old_body.get("errorCode")], "ok": [st_ok, ok_t.get("status")], "replay": [st_replay, replay_body.get("taskId") == ok_body.get("taskId")]})

        # R3A-09 原数据只读：辅导前后原提交代码/判题状态/判题信息不变
        wa_after = self.wait_submission(self.client_a, wa_sid)
        fields = ("code", "executionStatus", "judgeInfo", "questionId", "userId", "language")
        snap_before = {k: wa_sub.get(k) for k in fields}
        snap_after = {k: wa_after.get(k) for k in fields}
        self.check("R3A-09", "辅导前后原提交代码、判题状态与判题信息不变", snap_before == snap_after,
                   {"before": snap_before, "after": snap_after})

        # R3A-10（Python 停止阶段）& R3A-08 历史可用性
        self.stop_ai()
        hist = self.client_a.get(f"/api/question/ai/tutoring/sessions/{session_id}")
        sess_down = self.session(self.client_a, session_id)
        st_new, new_task = self.follow_up(self.client_a, session_id, "服务停止时追问", "EXPLAIN", int(sess_down["version"]), uuid.uuid4().hex)
        st_create_down, create_down = self.create_task(self.client_a, wa_sid, uuid.uuid4().hex)
        # 真实判题在 AI 停止时仍正常：提交 AC 与 WA
        ac_sid_down = self.submit(self.client_a, AC_CODE)
        ac_down = self.wait_submission(self.client_a, ac_sid_down)
        wa_sid_down = self.submit(self.client_a, WA_CODE)
        wa_down = self.wait_submission(self.client_a, wa_sid_down)
        ok_down = (hist.status_code == 200 and st_new == 503 and st_create_down == 503
                   and (ac_down.get("judgeInfo") or {}).get("verdict") == "AC"
                   and (wa_down.get("judgeInfo") or {}).get("verdict") == "WA")
        self.evidence["ids"].update({"acSubmissionIdDown": ac_sid_down, "waSubmissionIdDown": wa_sid_down})
        self.check("R3A-08/R3A-10a", "Python 停止时历史可读、新 AI 任务 503、真实判题仍正常", ok_down,
                   {"history": hist.status_code, "followUp": [st_new, new_task], "create": [st_create_down, create_down],
                    "acDown": ac_down.get("judgeInfo"), "waDown": wa_down.get("judgeInfo")})
        self.start_ai()

        # 重新启动后，真实浏览器/接口再走一次 AC 提交
        ac_sid = self.submit(self.client_a, AC_CODE)
        ac_sub = self.wait_submission(self.client_a, ac_sid)
        self.evidence["ids"].update({"acSubmissionId": ac_sid})
        self.check("R3A-10b", "AI 恢复后真实 AC 判题正常", (ac_sub.get("judgeInfo") or {}).get("verdict") == "AC",
                   {"ac": ac_sub.get("judgeInfo"), "executionStatus": ac_sub.get("executionStatus")})

        # 记录当前账号与会话供浏览器流程使用
        self.evidence["accountA"] = self.seed["accountA"]
        self.evidence["questionId"] = self.seed["questionId"]
        self.evidence["completedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        (self.run_dir / "g1-evidence.json").write_text(json.dumps(self.evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        failed = [c for c in self.evidence["checks"] if not c["ok"]]
        print(f"SUMMARY pass={len(self.evidence['checks']) - len(failed)} fail={len(failed)}")
        if failed:
            raise SystemExit(1)


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: g1_check.py <runDir>")
    g1 = G1(Path(sys.argv[1]).resolve())
    try:
        g1.run()
    finally:
        g1.close()


if __name__ == "__main__":
    main()
