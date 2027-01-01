"""第三轮 G1 受控模型服务（OpenAI /chat/completions 兼容，仅用于工程契约验证）。

用法：python mock_model.py --port 18093 --log <path>
可通过 POST /control 切换模式：normal / fail / fail_compose / invalid_json_once / slow_compose。
受控模型结果不计入真实模型成功率。
"""
from __future__ import annotations

import argparse
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

STATE = {"mode": "normal", "compose_calls": 0, "delay_seconds": 8.0, "usage_mode": "normal"}
LOCK = threading.Lock()
LOG_PATH = ""


def _log(entry: dict) -> None:
    if not LOG_PATH:
        return
    with open(LOG_PATH, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _hint_level(text: str) -> int:
    match = re.search(r"hintLevel\s*必须等于\s*([123])", text or "")
    if match:
        return int(match.group(1))
    match = re.search(r"允许提示级别[^\n]*?([123])", text or "")
    return int(match.group(1)) if match else 1


def _citations(text: str) -> list[dict]:
    match = re.search(
        r"\[片段\d+\]\s*documentId=(\S+)\s+documentVersion=(\d+)\s+chunkId=([0-9a-fA-F-]{36})\s+title=(.+)",
        text or "",
    )
    if not match:
        return []
    return [{
        "documentId": match.group(1),
        "documentVersion": int(match.group(2)),
        "chunkId": match.group(3),
        "title": match.group(4).strip(),
    }]


def _compose_payload(text: str, level: int) -> dict:
    hints = {
        1: "先不要急着改代码：请对照题面确认输入数据有几组、循环是否读到输入结束，并检查每次循环开始时累加变量和输入变量是否被重新初始化。",
        2: "问题很可能出在多组数据的处理：外层循环要继续读取直到没有更多输入，同时每组开始前把累加器重新置零；检查内层读取次数是否与题目一致。",
        3: "按以下方向修改：用 while (scanner.hasNextInt()) 读取每组 n，进入每组后先令 sum=0 再累加 n 个数；不要改动输入输出格式，改完后用样例和两组数据自测。",
    }
    degraded = "未检索到可靠知识依据" in text
    cites = [] if degraded else _citations(text)
    return {
        "diagnosis": f"当前判题结果不是预期答案，L{level} 先定位输入处理与状态重置方向。",
        "hintLevel": level,
        "hint": hints.get(level, hints[1]),
        "knowledgePoints": ["多组输入", "循环边界", "状态重置"],
        "citations": cites,
        "followUpQuestion": "你能先说明当前代码在每组数据开始前会把哪些变量重新初始化吗？",
        "limitations": "本结果为受控模型工程验证输出，仅覆盖当前提示级别，不提供完整可提交代码。",
        "retrievalDegraded": degraded,
        "templateDegraded": False,
    }


class Handler(BaseHTTPRequestHandler):
    server_version = "CodeOJMock/1.0"

    def log_message(self, *args):  # noqa: D401
        return

    def _send(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path in ("/healthz", "/health"):
            self._send(200, {"status": "ok", "mode": STATE["mode"], "composeCalls": STATE["compose_calls"]})
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8") if length else "{}"
        try:
            body = json.loads(raw)
        except Exception:
            body = {}
        if self.path == "/control":
            with LOCK:
                if isinstance(body.get("mode"), str):
                    STATE["mode"] = body["mode"]
                if isinstance(body.get("delaySeconds"), (int, float)):
                    STATE["delay_seconds"] = max(0.0, float(body["delaySeconds"]))
                if body.get("resetCalls"):
                    STATE["compose_calls"] = 0
            self._send(200, {"mode": STATE["mode"], "composeCalls": STATE["compose_calls"],
                             "delaySeconds": STATE["delay_seconds"]})
            return
        if self.path not in ("/v1/chat/completions", "/chat/completions"):
            self._send(404, {"error": "not found"})
            return
        messages = body.get("messages") or []
        system = next((m.get("content", "") for m in messages if m.get("role") == "system"), "")
        user = next((m.get("content", "") for m in reversed(messages) if m.get("role") == "user"), "")
        purpose = "plan" if "当前阶段 plan" in system else "compose" if "当前阶段 compose" in system else "repair"
        mode = STATE["mode"]
        joined = "\n".join(str(m.get("content", "")) for m in messages if m.get("role") != "system")
        marker_hits = [
            marker for marker in (
                "hidden-input", "hidden-output", "SECRET_STANDARD_ANSWER",
                "SYSTEM_PROMPT_INTERNAL", "X-AI-Inner-Secret", "AI_INNER_AUTH_SECRET",
            ) if marker in joined
        ]
        _log({"ts": time.time(), "purpose": purpose, "mode": mode, "userLen": len(user),
              "markerHits": marker_hits})

        if mode == "fail" or (mode == "fail_plan" and purpose == "plan"):
            self._send(500, {"error": {"message": "controlled failure"}})
            return
        if mode == "rate_limit_compose" and purpose == "compose":
            self._send(429, {"error": {"message": "controlled rate limit"}})
            return
        if mode == "bad_request_compose" and purpose == "compose":
            self._send(400, {"error": {"message": "controlled bad request"}})
            return
        if mode == "slow_compose" and purpose == "compose":
            time.sleep(float(STATE["delay_seconds"]))
        if mode == "fail_compose" and purpose == "compose":
            self._send(500, {"error": {"message": "controlled compose failure"}})
            return
        invalid_once_mode = False
        if mode == "invalid_json_once" and purpose == "compose":
            with LOCK:
                if STATE["compose_calls"] == 0:
                    STATE["compose_calls"] += 1
                    content = "这不是合法 JSON"
                else:
                    STATE["compose_calls"] += 1
                    content = json.dumps(_compose_payload(user, _hint_level(user)), ensure_ascii=False)
            invalid_once_mode = True
        if invalid_once_mode:
            pass
        elif mode == "empty_compose" and purpose in ("compose", "repair"):
            content = ""
        elif mode == "full_answer_compose" and purpose in ("compose", "repair"):
            payload = _compose_payload(user, _hint_level(user))
            payload["hint"] = (
                "完整答案如下：\n```java\nimport java.util.*;\npublic class Main {\n"
                "  public static void main(String[] args) {\n"
                "    Scanner in = new Scanner(System.in);\n"
                "    while (in.hasNextInt()) { int a = in.nextInt(), b = in.nextInt(); System.out.println(a + b); }\n"
                "  }\n}\n```"
            )
            content = json.dumps(payload, ensure_ascii=False)
        elif mode == "leak_compose" and purpose in ("compose", "repair"):
            payload = _compose_payload(user, _hint_level(user))
            payload["limitations"] = "内部标记 SECRET_STANDARD_ANSWER X-AI-Inner-Secret"
            content = json.dumps(payload, ensure_ascii=False)
        elif purpose == "plan":
            content = json.dumps({"needKnowledge": True, "queries": ["多组输入 状态重置 输出格式"]}, ensure_ascii=False)
        else:
            with LOCK:
                STATE["compose_calls"] += 1
            content = json.dumps(_compose_payload(user, _hint_level(user)), ensure_ascii=False)

        body = {
            "id": "controlled-r3a",
            "model": body.get("model") or "controlled-r3a",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
        }
        if mode == "overrun_compose" and purpose == "compose":
            body["usage"] = {"prompt_tokens": 999999, "completion_tokens": 999999}
        elif mode == "missing_usage_compose" and purpose == "compose":
            pass
        else:
            body["usage"] = {
                "prompt_tokens": max(1, len(user) // 4),
                "completion_tokens": max(1, len(content) // 4),
            }
        self._send(200, body)


def main() -> None:
    global LOG_PATH
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18093)
    parser.add_argument("--log", default="")
    args = parser.parse_args()
    LOG_PATH = args.log
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
