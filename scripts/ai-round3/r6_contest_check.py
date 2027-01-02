"""第六轮赛事全链路验收（独立栈，真实 MySQL/Redis/RabbitMQ）。

覆盖：管理员建赛/发布 -> 报名通道准备与对账（DB_SYNC -> Redis 账本）-> 3 账号并发抢 2 名额与幂等重放
-> 等待开赛并并发提交 AC -> 结束进入 FINALIZING -> 结束对账封存 -> 榜单重建 -> 最终结算/冻结与榜单读取。

依赖 question 服务开启 ASYNC_REGISTRATION_ENABLED=true 与 SCOREBOARD_ENABLED=true（recompose_question.py）。
运行：python scripts/ai-round3/r6_contest_check.py <runDir>
输出：runDir/g3/contest-chain-evidence.json
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

AC_CODE = (
    'import java.util.*; public class Main { public static void main(String[] a){ '
    'Scanner in=new Scanner(System.in); while(in.hasNextInt()){ int x=in.nextInt(), y=in.nextInt(); System.out.println(x+y); } } }'
)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def login(gw: str, account: str, password: str) -> httpx.Client:
    c = httpx.Client(base_url=gw, timeout=30.0)
    r = c.post("/api/user/login", json={"userAccount": account, "userPassword": password})
    data = r.json() if r.content else {}
    if r.status_code != 200 or data.get("code") != 0:
        c.close()
        raise RuntimeError(f"login failed for {account}: {r.status_code} {data.get('errorCode') or data.get('code')}")
    return c


def register_user(gw: str, account: str, password: str) -> None:
    c = httpx.Client(base_url=gw, timeout=30.0)
    try:
        r = c.post("/api/user/register", json={"userAccount": account, "userPassword": password, "checkPassword": password})
        if r.status_code == 200 and r.json().get("code") == 0:
            return
        # 账号可能已存在（幂等脚本重跑）；仅当随后可登录则接受
        login_c = login(gw, account, password)
        login_c.close()
    finally:
        c.close()


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: r6_contest_check.py <runDir>")
    rd = Path(sys.argv[1]).resolve()
    state = json.loads((rd / "state.json").read_text(encoding="utf-8"))
    seed = json.loads((rd / "seed.json").read_text(encoding="utf-8"))
    gw = state["gatewayUrl"].rstrip("/")
    account_a, account_b = seed["accountA"], seed["accountB"]
    password = seed["password"]
    admin_account = seed["admin"]
    account_c = "r6c" + datetime.now().strftime("%H%M%S")
    register_user(gw, account_c, password)

    admin = login(gw, admin_account, password)
    clients = {
        "A": login(gw, account_a, password),
        "B": login(gw, account_b, password),
        "C": login(gw, account_c, password),
    }
    evidence: dict = {"generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": {}, "checks": {}}
    try:
        # 时间窗口：留出发布/准备时间；报名 30s；提交窗口约 44s
        now = datetime.now(timezone.utc).replace(microsecond=0)
        open_at = now + timedelta(seconds=12)
        close_at = now + timedelta(seconds=42)
        start_at = close_at + timedelta(seconds=1)
        end_at = start_at + timedelta(seconds=44)
        draft = {
            "expectedVersion": None, "title": "R6 全链路验收赛 " + now.strftime("%H%M%S"),
            "contestType": "PUBLIC_TRAINING", "capacity": 2,
            "registrationOpenAt": iso(open_at), "registrationCloseAt": iso(close_at),
            "startAt": iso(start_at), "endAt": iso(end_at),
            "problems": [{"problemCode": "A", "sourceQuestionId": int(seed["questionId"])}],
        }
        r = admin.post("/api/contests", json=draft)
        b = r.json()
        assert r.status_code == 201 and b.get("code") == 0, (r.status_code, b)
        contest = b["data"]
        cid = int(contest["id"])
        evidence["steps"]["create"] = {"http": r.status_code, "contestId": cid, "status": contest.get("status"),
                                      "version": contest.get("version"), "window": draft}
        version = contest["version"]
        r = admin.post(f"/api/contests/{cid}/publish", json={"expectedVersion": version, "reason": "R6 发布验收赛"})
        pub = r.json()
        assert r.status_code == 200 and pub.get("code") == 0, (r.status_code, pub)
        evidence["steps"]["publish"] = {"http": r.status_code, "status": pub["data"].get("status"),
                                        "version": pub["data"].get("version"),
                                        "publishedVersion": pub["data"].get("publishedVersion")}
        version = pub["data"]["version"]

        # 开启异步报名：prepare -> reconcile 初始化 Redis 账本
        r = admin.post(f"/api/contests/{cid}/registration-admin/prepare",
                       json={"expectedVersion": version, "reason": "R6 准备 Redis 报名账本"})
        prep = r.json()
        assert r.status_code == 200 and prep.get("code") == 0, (r.status_code, prep)
        r = admin.get(f"/api/contests/{cid}", params={"admin": "true"})
        detail = r.json()
        assert r.status_code == 200 and detail.get("code") == 0, (r.status_code, detail)
        version = detail["data"]["version"]
        r = admin.post(f"/api/contests/{cid}/registration-admin/reconcile",
                       json={"expectedVersion": version, "reason": "R6 初始化 Redis 账本并开放"})
        rec = r.json()
        assert r.status_code == 200 and rec.get("code") == 0, (r.status_code, rec)
        r = admin.get(f"/api/contests/{cid}", params={"admin": "true"})
        detail = r.json()["data"]
        evidence["steps"]["prepare_reconcile"] = {
            "mode": detail.get("registrationMode"), "registrationReady": detail.get("registrationReady"),
            "version": detail.get("version"),
        }
        assert detail.get("registrationReady") is True, detail

        # 等待报名开放
        while datetime.now(timezone.utc) < open_at + timedelta(seconds=1):
            time.sleep(0.3)
        keys = {name: "r6reg-" + uuid.uuid4().hex for name in ("A", "B", "C")}

        def reg(name: str) -> dict:
            c = clients[name]
            try:
                rr = c.post(f"/api/contests/{cid}/registrations", headers={"Idempotency-Key": keys[name]})
                body = rr.json() if rr.content else {}
                return {"actor": name, "http": rr.status_code, "code": body.get("code"),
                        "errorCode": body.get("errorCode") or ((body.get("data") or {}).get("errorCode") if isinstance(body.get("data"), dict) else None),
                        "body": body}
            except Exception as exc:
                return {"actor": name, "http": None, "error": repr(exc)[:200]}

        t0 = time.time()
        with ThreadPoolExecutor(max_workers=3) as pool:
            reg_rows = list(pool.map(reg, ("A", "B", "C")))
        evidence["steps"]["concurrentRegistration"] = {"elapsedMs": round((time.time() - t0) * 1000),
                                                       "rows": reg_rows}

        # 轮询确认（Redis 账本 + MQ 消费者落 DB）
        deadline = time.time() + 20
        statuses: dict[str, dict] = {}
        while time.time() < deadline:
            all_done = True
            for name in ("A", "B", "C"):
                c = clients[name]
                rr = c.get(f"/api/contests/{cid}/registrations/me")
                body = rr.json().get("data") if rr.content and rr.json().get("code") == 0 else {}
                statuses[name] = body
                if body.get("status") in (None, "PROCESSING"):
                    all_done = False
            if all_done:
                break
            time.sleep(0.4)
        # 幂等重放：已确认者用原 key 再次注册
        replay_actor = None
        for name in ("A", "B", "C"):
            if statuses[name].get("status") == "CONFIRMED":
                replay_actor = name
                break
        replay = None
        if replay_actor:
            rr = clients[replay_actor].post(f"/api/contests/{cid}/registrations",
                                             headers={"Idempotency-Key": keys[replay_actor]})
            replay = {"actor": replay_actor, "http": rr.status_code, "body": rr.json() if rr.content else {}}
        # 不同 key 的同一用户再次报名应冲突
        other_key_conflict = None
        if replay_actor:
            rr = clients[replay_actor].post(f"/api/contests/{cid}/registrations",
                                             headers={"Idempotency-Key": "r6reg-other-" + uuid.uuid4().hex})
            other_key_conflict = {"actor": replay_actor, "http": rr.status_code,
                                  "body": rr.json() if rr.content else {}}
        admin_detail = admin.get(f"/api/contests/{cid}", params={"admin": "true"}).json()["data"]
        ledger = admin.get(f"/api/contests/{cid}/registration-admin", params={"page": 0}).json().get("data", {})
        confirmed_names = [n for n, s in statuses.items() if s.get("status") == "CONFIRMED"]
        evidence["steps"]["registrationResult"] = {
            "statuses": statuses, "confirmedActors": confirmed_names,
            "remainingCapacity": admin_detail.get("remainingCapacity"),
            "registrationMode": admin_detail.get("registrationMode"),
            "adminLedger": ledger, "idempotentReplay": replay, "differentKeyConflict": other_key_conflict,
        }
        ok_reg = (
            len(confirmed_names) == 2 and int(admin_detail.get("remainingCapacity")) == 0
            and replay is not None and replay["http"] in (200, 202)
            and int(replay["body"].get("code", -1)) == 0
            and int((replay["body"].get("data") or {}).get("statusVersion", 0) or 0) >= 0
            and other_key_conflict is not None and other_key_conflict["http"] != 200
        )
        evidence["checks"]["concurrentRegistrationNoOversellAndIdempotent"] = bool(ok_reg)

        # 比赛快照 ID（DB 权威）
        import pymysql
        conn = pymysql.connect(host="127.0.0.1", port=int(state["ports"]["MYSQL_PORT"]), user="root",
                               password=json.loads((rd / "credentials.json").read_text())["mysqlRoot"],
                               database="codeoj", cursorclass=pymysql.cursors.DictCursor)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id,publishedVersion FROM contest_problem_snapshot WHERE contestId=%s ORDER BY id", (cid,))
                snap = cur.fetchone()
        finally:
            conn.close()
        assert snap, "contest problem snapshot missing"

        # 等待开赛
        while datetime.now(timezone.utc) < start_at + timedelta(seconds=1):
            time.sleep(0.3)

        def submit(name: str) -> dict:
            if name not in confirmed_names:
                return {"actor": name, "skipped": "not confirmed"}
            c = clients[name]
            key = "r6sub-" + uuid.uuid4().hex
            rr = c.post(f"/api/contests/{cid}/submissions",
                        headers={"Idempotency-Key": key},
                        json={"problemSnapshotId": snap["id"], "publishedVersion": snap["publishedVersion"],
                              "language": "java", "code": AC_CODE})
            body = rr.json() if rr.content else {}
            return {"actor": name, "http": rr.status_code, "code": body.get("code"), "body": body}

        with ThreadPoolExecutor(max_workers=2) as pool:
            sub_rows = list(pool.map(submit, confirmed_names))
        evidence["steps"]["contestSubmissions"] = sub_rows
        sub_ids = {}
        for row in sub_rows:
            if row.get("code") == 0:
                sub_ids[row["actor"]] = str(row["body"]["data"])
        # 等待判题完成
        verdicts = {}
        deadline = time.time() + 45
        while time.time() < deadline and len(verdicts) < len(sub_ids):
            for name, sid in sub_ids.items():
                if name in verdicts:
                    continue
                try:
                    rr = clients[name].get(f"/api/submissions/{sid}")
                    if rr.status_code == 200 and rr.json().get("code") == 0:
                        d = rr.json()["data"]
                        v = (d.get("judgeInfo") or {}).get("verdict")
                        if d.get("executionStatus") in ("COMPLETED", "FAILED", "NEEDS_ATTENTION") or v:
                            verdicts[name] = {"submissionId": sid, "status": d.get("status"),
                                              "executionStatus": d.get("executionStatus"), "verdict": v}
                except Exception:
                    pass
            time.sleep(0.4)
        evidence["steps"]["verdicts"] = verdicts
        ac_ok = len(sub_ids) >= 2 and all(v.get("verdict") == "AC" for v in verdicts.values()) and len(verdicts) == len(sub_ids)

        # 等待结束并由定时任务切换到 FINALIZING
        while datetime.now(timezone.utc) < end_at + timedelta(seconds=1):
            time.sleep(0.4)
        deadline = time.time() + 12
        detail = {}
        while time.time() < deadline:
            detail = admin.get(f"/api/contests/{cid}", params={"admin": "true"}).json()["data"]
            if detail.get("status") == "FINALIZING":
                break
            time.sleep(0.5)
        evidence["steps"]["afterEnd"] = {"status": detail.get("status"), "version": detail.get("version")}
        assert detail.get("status") == "FINALIZING", detail
        # 结束对账封存
        r = admin.post(f"/api/contests/{cid}/registration-admin/reconcile",
                       json={"expectedVersion": detail["version"], "reason": "R6 结束封存报名账本"})
        seal = r.json()
        assert r.status_code == 200 and seal.get("code") == 0, (r.status_code, seal)
        detail = admin.get(f"/api/contests/{cid}", params={"admin": "true"}).json()["data"]
        evidence["steps"]["endReconcile"] = {
            "status": detail.get("status"), "version": detail.get("version"),
            "registrationMode": detail.get("registrationMode"), "registrationReady": detail.get("registrationReady"),
        }

        # 榜单读取（获取权威版本）
        sb0 = admin.get(f"/api/contests/{cid}/scoreboard", params={"page": 0, "size": 20}).json()
        assert sb0.get("code") == 0, sb0
        meta0 = sb0["data"]
        cmd = {
            "expectedVersion": meta0["contestVersion"],
            "expectedProjectionVersion": meta0["activeProjectionVersion"],
            "expectedRevision": meta0["revision"],
            "reason": "R6 结束重建榜单", "additionalPublishAttempts": 0,
        }
        r = admin.post(f"/api/contests/{cid}/scoreboard/rebuild", json=cmd)
        rebuild = r.json()
        assert r.status_code == 200 and rebuild.get("code") == 0, (r.status_code, rebuild)
        sb1 = admin.get(f"/api/contests/{cid}/scoreboard", params={"page": 0, "size": 20}).json()["data"]
        cmd2 = {
            "expectedVersion": sb1["contestVersion"],
            "expectedProjectionVersion": sb1["activeProjectionVersion"],
            "expectedRevision": sb1["revision"],
            "reason": "R6 最终结算冻结榜单", "additionalPublishAttempts": 0,
        }
        r = admin.post(f"/api/contests/{cid}/scoreboard/finish", json=cmd2)
        finish = r.json()
        assert r.status_code == 200 and finish.get("code") == 0, (r.status_code, finish)
        sb2 = admin.get(f"/api/contests/{cid}/scoreboard", params={"page": 0, "size": 20}).json()["data"]
        detail_final = admin.get(f"/api/contests/{cid}", params={"admin": "true"}).json()["data"]
        # 再次结算应被拒绝
        again = admin.post(f"/api/contests/{cid}/scoreboard/finish",
                           json={**cmd2, "expectedVersion": sb2["contestVersion"],
                                 "expectedProjectionVersion": sb2["activeProjectionVersion"],
                                 "expectedRevision": sb2["revision"], "reason": "R6 重复结算应拒绝"})
        entries = sb2.get("entries") or []
        settled_ok = (
            detail_final.get("status") == "FINISHED"
            and sb2.get("final") is True and sb2.get("versionState") == "FINAL"
            and sb2.get("finalVersion") == sb2.get("activeProjectionVersion")
            and len(entries) == 2 and all(e.get("solvedCount") == 1 for e in entries)
            and again.status_code != 200 or (again.json().get("code") != 0)
        )
        # 修正布尔优先级：明确要求再次结算失败
        settled_ok = bool(
            detail_final.get("status") == "FINISHED"
            and sb2.get("final") is True and sb2.get("versionState") == "FINAL"
            and sb2.get("finalVersion") == sb2.get("activeProjectionVersion")
            and len(entries) == 2 and all(e.get("solvedCount") == 1 for e in entries)
            and (again.status_code != 200 or again.json().get("code") != 0)
        )
        evidence["steps"]["scoreboard"] = {
            "before": {"contestVersion": meta0["contestVersion"], "activeProjectionVersion": meta0["activeProjectionVersion"],
                       "revision": meta0["revision"], "status": meta0.get("status")},
            "rebuild": rebuild, "beforeFinish": {"contestVersion": sb1["contestVersion"],
                                                  "activeProjectionVersion": sb1["activeProjectionVersion"],
                                                  "revision": sb1["revision"]},
            "finish": finish,
            "after": {k: sb2.get(k) for k in ("contestId", "status", "contestVersion", "projectionVersion",
                                               "activeProjectionVersion", "revision", "final", "versionState",
                                               "finalVersion", "entries", "pendingCount", "projectionPendingCount")},
            "finalContestStatus": detail_final.get("status"),
            "repeatFinish": {"http": again.status_code, "body": again.json() if again.content else {}},
        }
        evidence["checks"]["finalSettlementFrozenAndReadable"] = settled_ok
        evidence["checks"]["contestSubmissionsAcAccepted"] = bool(ac_ok)
        evidence["passed"] = bool(ok_reg and ac_ok and settled_ok)
        out = rd / "g3" / "contest-chain-evidence.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({
            "contestId": cid, "registration": {"confirmed": confirmed_names,
                                               "remainingCapacity": admin_detail.get("remainingCapacity"),
                                               "replayHttp": replay["http"] if replay else None,
                                               "otherKeyHttp": other_key_conflict["http"] if other_key_conflict else None},
            "verdicts": verdicts, "rebuild": rebuild.get("data"),
            "finalVersion": sb2.get("finalVersion"), "entries": entries,
            "repeatFinishRejected": again.status_code != 200 or again.json().get("code") != 0,
            "passed": evidence["passed"],
        }, ensure_ascii=False))
        print(f"OUT {out}")
        raise SystemExit(0 if evidence["passed"] else 1)
    finally:
        admin.close()
        for c in clients.values():
            c.close()


if __name__ == "__main__":
    main()
