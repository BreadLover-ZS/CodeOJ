"""G0 种子数据：注册两个普通用户、一个管理员，并创建多组 A+B 题目。"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import httpx
import pymysql

GATEWAY = os.environ["GATEWAY_URL"].rstrip("/")
PASSWORD = "Round3Pass!2026"
SUFFIX = os.environ.get("RUN_SUFFIX", "000000")
RUN_DIR = Path(os.environ["RUN_DIR"])
ACCOUNT_A = f"r3a{SUFFIX}"
ACCOUNT_B = f"r3b{SUFFIX}"
ACCOUNT_ADMIN = f"r3admin{SUFFIX}"


def wait_gateway(client: httpx.Client) -> None:
    deadline = time.time() + 120
    last = None
    while time.time() < deadline:
        try:
            resp = client.post(f"{GATEWAY}/api/question/list/page/vo", json={"current": 1, "pageSize": 1})
            if resp.status_code < 500:
                return
            last = f"http {resp.status_code}"
        except Exception as exc:  # noqa: BLE001
            last = repr(exc)
        time.sleep(1)
    raise SystemExit(f"gateway not ready: {last}")


def register_and_login(client: httpx.Client, account: str) -> None:
    reg = client.post(f"{GATEWAY}/api/user/register", json={
        "userAccount": account, "userPassword": PASSWORD, "checkPassword": PASSWORD,
    })
    body = reg.json()
    if reg.status_code >= 400 or body.get("code") not in (0, 20000):
        # 已存在也允许继续登录
        if "重复" not in str(body.get("message", "")) and "exist" not in str(body.get("message", "")).lower():
            raise SystemExit(f"register failed for {account}: {reg.status_code} {body}")
    login = client.post(f"{GATEWAY}/api/user/login", json={"userAccount": account, "userPassword": PASSWORD})
    payload = login.json()
    if login.status_code >= 400 or payload.get("code") not in (0, 20000):
        raise SystemExit(f"login failed for {account}: {login.status_code} {payload}")


def main() -> None:
    with httpx.Client(timeout=15.0) as client:
        wait_gateway(client)
        for account in (ACCOUNT_A, ACCOUNT_B, ACCOUNT_ADMIN):
            register_and_login(client, account)

        # 将管理员账号角色升级为 admin
        conn = pymysql.connect(
            host=os.environ["MYSQL_HOST"], port=int(os.environ["MYSQL_PORT"]),
            user="root", password=os.environ["MYSQL_ROOT_PASSWORD"], database="codeoj", charset="utf8mb4",
        )
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE user SET userRole='admin' WHERE userAccount=%s", (ACCOUNT_ADMIN,))
                conn.commit()
        finally:
            conn.close()

        # 重新登录获取最新角色
        with httpx.Client(timeout=15.0) as admin_client:
            register_and_login(admin_client, ACCOUNT_ADMIN)
            question = {
                "title": "多组 A+B（读到 EOF）",
                "content": "输入若干组整数，每组两个整数 a、b（每行一组），对每组输出 a+b。读到输入结束为止。",
                "tags": ["入门", "输入输出"],
                "answer": "循环读取直到输入结束，逐行输出 a+b。",
                "judgeCase": [
                    {"input": "1 2\n3 4\n", "output": "3\n7\n"},
                    {"input": "10 20\n", "output": "30\n"},
                ],
                "judgeConfig": {"timeLimit": 1000, "memoryLimit": 100000, "stackLimit": 100000},
            }
            resp = admin_client.post(f"{GATEWAY}/api/question/add", json=question)
            body = resp.json()
            if resp.status_code >= 400 or body.get("code") not in (0, 20000) or not body.get("data"):
                raise SystemExit(f"add question failed: {resp.status_code} {body}")
            question_id = str(body["data"])

    seed = {
        "accountA": ACCOUNT_A, "accountB": ACCOUNT_B, "admin": ACCOUNT_ADMIN,
        "password": PASSWORD, "questionId": question_id,
    }
    (RUN_DIR / "seed.json").write_text(json.dumps(seed, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"accountA": ACCOUNT_A, "accountB": ACCOUNT_B, "questionId": question_id}, ensure_ascii=False))


if __name__ == "__main__":
    main()

