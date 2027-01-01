"""G3 故障代理：位于 Python Worker 与 Java question 服务之间，受控注入延迟/响应丢失并记录计数。

用法：python fault_proxy.py --port 18105 --target http://127.0.0.1:18103
控制：POST /__control {"delayBeforeMs": {"tutoring-context": 15000}, "delayAfterMs": {...},
                    "dropResponseOnce": ["/complete"], "reset": true}
查询：GET /__state
"""
from __future__ import annotations

import argparse
import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx

TARGET = ""
STATE = {
    "delayBeforeMs": {},
    "delayAfterMs": {},
    "dropResponseOnce": [],
    "requests": [],
}
LOCK = threading.Lock()


def _match(path: str, patterns: dict) -> float:
    for key, value in patterns.items():
        if key in path:
            try:
                return max(0.0, float(value)) / 1000.0
            except Exception:
                return 0.0
    return 0.0


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CodeOJFaultProxy/1.0"

    def log_message(self, *args):
        return

    def _send_json(self, code: int, body: dict) -> None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802
        if self.path == "/__state":
            with LOCK:
                self._send_json(200, dict(STATE))
            return
        self._send_json(404, {"error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        if self.path == "/__control":
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except Exception:
                self._send_json(400, {"error": "bad json"})
                return
            with LOCK:
                if body.get("reset"):
                    STATE["delayBeforeMs"] = {}
                    STATE["delayAfterMs"] = {}
                    STATE["dropResponseOnce"] = []
                    STATE["requests"] = []
                if isinstance(body.get("delayBeforeMs"), dict):
                    STATE["delayBeforeMs"] = body["delayBeforeMs"]
                if isinstance(body.get("delayAfterMs"), dict):
                    STATE["delayAfterMs"] = body["delayAfterMs"]
                if isinstance(body.get("dropResponseOnce"), list):
                    STATE["dropResponseOnce"] = list(body["dropResponseOnce"])
            self._send_json(200, {"ok": True})
            return

        with LOCK:
            before = _match(self.path, STATE["delayBeforeMs"])
            after = _match(self.path, STATE["delayAfterMs"])
            drop = False
            for i, pattern in enumerate(STATE["dropResponseOnce"]):
                if pattern in self.path:
                    drop = True
                    STATE["dropResponseOnce"].pop(i)
                    break
            STATE["requests"].append({"ts": time.time(), "path": self.path, "drop": drop})
        if before:
            time.sleep(before)

        headers = {}
        for name in ("Content-Type", "Authorization", "X-AI-Inner-Secret", "Accept"):
            if self.headers.get(name):
                headers[name] = self.headers.get(name)
        try:
            response = httpx.post(
                f"{TARGET.rstrip('/')}{self.path}", content=raw, headers=headers, timeout=60.0
            )
        except Exception as exc:
            self._send_json(502, {"error": f"proxy upstream error: {exc}"})
            return

        if after:
            time.sleep(after)
        if drop:
            # 模拟 Worker 收不到响应：上游已处理，但连接被直接关闭。
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            return
        body = response.content
        self.send_response(response.status_code)
        content_type = response.headers.get("content-type") or "application/json; charset=utf-8"
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main() -> None:
    global TARGET
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18105)
    parser.add_argument("--target", required=True)
    args = parser.parse_args()
    TARGET = args.target
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
