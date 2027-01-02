"""按本轮独立栈凭据重建 question 容器并注入临时环境覆盖（不改 compose.yaml / .env）。

用法:
  python scripts/ai-round3/recompose_question.py <runDir> KEY=VALUE [KEY=VALUE ...]

仅用于独立测试栈的开关/开关恢复验证；凭据只在子进程环境中传递，不打印、不落盘。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: recompose_question.py <runDir> [KEY=VALUE ...]")
    rd = Path(sys.argv[1]).resolve()
    state = json.loads((rd / "state.json").read_text(encoding="utf-8"))
    creds = json.loads((rd / "credentials.json").read_text(encoding="utf-8"))
    ports = state["ports"]
    root = Path(__file__).resolve().parents[2]
    compose = Path(__file__).resolve().parent / "compose.yaml"
    overrides: dict[str, str] = {}
    for item in sys.argv[2:]:
        if "=" not in item:
            raise SystemExit(f"bad override {item!r}, expected KEY=VALUE")
        k, v = item.split("=", 1)
        overrides[k.strip()] = v.strip()
    override_file = rd / "question-override.yaml"
    lines = ["services:", "  question:", "    environment:"]
    for k, v in overrides.items():
        escaped = v.replace('"', '\\"')
        lines.append(f'      {k}: "{escaped}"')
    override_file.write_text("\n".join(lines) + "\n", encoding="utf-8")

    env = os.environ.copy()
    env.update({
        "MYSQL_ROOT_PASSWORD": creds["mysqlRoot"],
        "MYSQL_PASSWORD": creds["mysqlPassword"],
        "REDIS_PASSWORD": creds["redisPassword"],
        "RABBITMQ_PASSWORD": creds["rabbitPassword"],
        "INNER_AUTH_SECRET": creds["innerSecret"],
        "AI_INNER_AUTH_SECRET": creds["aiSecret"],
        "SANDBOX_AUTH_SECRET": creds["sandboxSecret"],
        "ISOLATION_IMAGE": (os.environ.get("ISOLATION_IMAGE") or "").strip(),
        "AI_SERVICE_URL": f"http://host.docker.internal:{state['aiPort']}",
    })
    # 缺少 ISOLATION_IMAGE 时从现有容器读取（避免 compose 变量报错）
    if not env["ISOLATION_IMAGE"]:
        cid = subprocess.check_output(
            ["docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={state['project']}",
             "--filter", "label=com.docker.compose.service=question"], text=True,
        ).strip()
        if cid:
            out = subprocess.check_output(["docker", "inspect", cid, "--format", "{{range .Config.Env}}{{println .}}{{end}}"], text=True)
            for line in out.splitlines():
                if line.startswith("CODESANDBOX_ISOLATION_IMAGE="):
                    env["ISOLATION_IMAGE"] = line.split("=", 1)[1]
        if not env["ISOLATION_IMAGE"]:
            env["ISOLATION_IMAGE"] = subprocess.check_output(
                ["docker", "image", "inspect", "codeoj-isolation:local", "--format", "{{.Id}}"], text=True
            ).strip()
    for key in ("MYSQL_PORT", "REDIS_PORT", "RABBITMQ_PORT", "RABBITMQ_MGMT_PORT", "NACOS_PORT", "QDRANT_PORT",
                "GATEWAY_PORT", "USER_PORT", "QUESTION_PORT", "JUDGE_PORT", "SANDBOX_PORT", "FRONTEND_PORT"):
        env[key] = str(ports[key])

    subprocess.run(
        ["docker", "compose", "-p", state["project"], "-f", str(compose), "-f", str(override_file),
         "up", "-d", "--no-deps", "--force-recreate", "question"],
        env=env, check=True,
    )
    print("question recreated with overrides:", ",".join(overrides) or "(base)")


if __name__ == "__main__":
    main()
