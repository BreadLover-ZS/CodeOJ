"""R3A-10 AI 开关关闭场景检查（需先把 question 服务的 AI_TUTORING_ENABLED 置为 false）。

验证：新任务返回 503 AI_DISABLED、幂等重放仍 200、真实 WA/AC 提交与判题正常。
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

import httpx

WA_CODE = """import java.util.*;
public class Main { public static void main(String[] args) { Scanner in = new Scanner(System.in); int a = in.nextInt(), b = in.nextInt(); System.out.println(a - b); } }
"""
AC_CODE = """import java.util.*;
public class Main { public static void main(String[] args) { Scanner in = new Scanner(System.in); while (in.hasNextInt()) { int a = in.nextInt(), b = in.nextInt(); System.out.println(a + b); } } }
"""


def main() -> None:
    run = Path(sys.argv[1]).resolve()
    state = json.loads((run / "state.json").read_text(encoding="utf-8"))
    seed = json.loads((run / "seed.json").read_text(encoding="utf-8"))
    g1 = json.loads((run / "g1-evidence.json").read_text(encoding="utf-8"))
    target_file = run / "r3a10-target.json"
    ids = json.loads(target_file.read_text(encoding="utf-8")) if target_file.exists() else g1["ids"]
    gw = state["gatewayUrl"].rstrip("/")
    c = httpx.Client(base_url=gw, timeout=30)

    def submit(code: str) -> str:
        key = uuid.uuid4().hex
        r = c.post("/api/question/question_submit/do",
                   json={"questionId": int(seed["questionId"]), "language": "java", "code": code, "requestKey": key},
                   headers={"Idempotency-Key": key})
        assert r.status_code == 202 and r.json().get("code") == 0, r.text[:300]
        return str(r.json()["data"])

    def wait(sid: str) -> dict:
        deadline = time.time() + 60
        last = {}
        while time.time() < deadline:
            r = c.get(f"/api/submissions/{sid}")
            if r.status_code == 200 and r.json().get("code") == 0:
                last = r.json()["data"]
                verdict = (last.get("judgeInfo") or {}).get("verdict")
                if last.get("executionStatus") in ("COMPLETED", "FAILED", "NEEDS_ATTENTION") or verdict:
                    return last
            time.sleep(0.8)
        raise RuntimeError(f"timeout {sid} {last}")

    login = c.post("/api/user/login", json={"userAccount": seed["accountA"], "userPassword": seed["password"]}).json()
    assert login.get("code") == 0

    wa_sid = submit(WA_CODE)
    wa = wait(wa_sid)
    new_key = uuid.uuid4().hex
    r_new = c.post("/api/question/ai/tutoring/tasks", json={"submissionId": wa_sid, "requestKey": new_key})
    new_body = r_new.json()

    # 幂等重放：开关关闭时仍返回原任务 200
    r_replay = c.post("/api/question/ai/tutoring/tasks",
                      json={"submissionId": str(ids["waSubmissionId"]), "requestKey": ids["firstRequestKey"]})
    replay_body = r_replay.json()

    # 已有会话追问同样 503
    sess = c.get(f"/api/question/ai/tutoring/sessions/{ids['sessionId']}").json()
    r_follow = c.post(f"/api/question/ai/tutoring/sessions/{ids['sessionId']}/messages",
                      json={"content": "开关关闭时追问", "intent": "EXPLAIN", "requestKey": uuid.uuid4().hex,
                            "expectedSessionVersion": int(sess["version"])})
    follow_body = r_follow.json()

    ac_sid = submit(AC_CODE)
    ac = wait(ac_sid)

    evidence = {
        "case": "R3A-10",
        "scenario": "AI_TUTORING_ENABLED=false",
        "wa": {"submissionId": wa_sid, "executionStatus": wa.get("executionStatus"), "judgeInfo": wa.get("judgeInfo")},
        "ac": {"submissionId": ac_sid, "executionStatus": ac.get("executionStatus"), "judgeInfo": ac.get("judgeInfo")},
        "create": {"http": r_new.status_code, "body": new_body},
        "replay": {"http": r_replay.status_code, "body": replay_body},
        "followUp": {"http": r_follow.status_code, "body": follow_body},
    }
    ok = ((wa.get("judgeInfo") or {}).get("verdict") == "WA"
          and (ac.get("judgeInfo") or {}).get("verdict") == "AC"
          and r_new.status_code == 503 and new_body.get("errorCode") == "AI_DISABLED"
          and r_replay.status_code == 200 and replay_body.get("taskId") == ids["taskId"]
          and r_follow.status_code == 503 and follow_body.get("errorCode") == "AI_DISABLED")
    evidence["ok"] = bool(ok)
    (run / "r3a10-toggle-evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"ok": ok, "create": [r_new.status_code, new_body.get("errorCode")],
                      "replay": [r_replay.status_code, replay_body.get("taskId") == ids["taskId"]],
                      "followUp": [r_follow.status_code, follow_body.get("errorCode")],
                      "wa": (wa.get("judgeInfo") or {}).get("verdict"), "ac": (ac.get("judgeInfo") or {}).get("verdict")},
                     ensure_ascii=False))
    c.close()
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
