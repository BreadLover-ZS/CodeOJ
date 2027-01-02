"""真实模型端到端性能与判题隔离复测（独立栈）。

- 从用户创建辅导任务（POST /ai/tutoring/tasks）计时，到任务结果可见（终端 SUCCEEDED/FAILED）；
- 使用 .env 中的真实 DeepSeek 模型与真实 Embedding，不计入正式质量门禁；
- 判题隔离：同一 24 条 AC 负载，AI 正常（真实 Worker + Qdrant）与 AI 全故障（停 Worker/Qdrant/受控模型）比较；
- 原始计时写入 runDir/g3/real-p1-latency.json，结束后恢复受控 Worker。
"""
from __future__ import annotations

import json
import math
import os
import subprocess
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
AI_ROOT = ROOT / "codeoj-ai-service"
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(AI_ROOT))

import httpx  # noqa: E402
from export_evidence import export_snapshot  # noqa: E402
from g3_common import AC_CODE, WA_CODE, Harness, wait_until  # noqa: E402

JUDGE_SAMPLES = 24
JUDGE_CONCURRENCY = 2
TUTOR_SAMPLES = 20
TUTOR_CONCURRENCY = 2
TASK_TIMEOUT_SECONDS = 120


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def real_model_env() -> dict[str, str]:
    """只读取模型与 Embedding 配置并注入子进程，不打印、不落盘。"""
    try:
        from dotenv import dotenv_values
    except Exception:
        dotenv_values = None
    names = [
        "MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME", "MODEL_TOKENIZER",
        "MODEL_TIMEOUT_SECONDS", "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY",
        "EMBEDDING_MODEL", "EMBEDDING_DIM", "EMBEDDING_TIMEOUT_SECONDS",
    ]
    env: dict[str, str] = {}
    if dotenv_values is not None:
        values = dotenv_values(AI_ROOT / ".env")
        for name in names:
            value = values.get(name)
            if value is not None and str(value).strip() != "":
                env[name] = str(value)
    else:
        dotenv = AI_ROOT / ".env"
        if dotenv.exists():
            for line in dotenv.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() in names and value.strip():
                    env[key.strip()] = value.strip()
    missing = [k for k in ("MODEL_BASE_URL", "MODEL_API_KEY", "MODEL_NAME") if not env.get(k)]
    if missing:
        raise RuntimeError(f".env 缺少模型配置: {', '.join(missing)}")
    return env


def start_real_worker(h: Harness) -> int:
    return h.start_worker(via_proxy=False, extra_env=real_model_env())


def login_client(h: Harness) -> httpx.Client:
    c = httpx.Client(base_url=h.gw, timeout=30.0)
    r = c.post("/api/user/login", json={"userAccount": h.seed["accountA"], "userPassword": h.seed["password"]})
    if r.status_code != 200 or r.json().get("code") != 0:
        c.close()
        raise RuntimeError(f"login failed: {r.status_code}")
    return c


def judge_one(h: Harness, code: str) -> dict:
    c = login_client(h)
    try:
        key = f"r6real-{uuid.uuid4().hex}"
        t0 = time.perf_counter()
        r = c.post(
            "/api/question/question_submit/do",
            json={"questionId": int(h.seed["questionId"]), "language": "java", "code": code, "requestKey": key},
            headers={"Idempotency-Key": key},
        )
        if r.status_code != 202 or r.json().get("code") != 0:
            return {"ok": False, "error": f"submit {r.status_code}", "ms": (time.perf_counter() - t0) * 1000}
        sid = str(r.json()["data"])
        deadline = time.time() + 60
        last = {}
        while time.time() < deadline:
            q = c.get(f"/api/submissions/{sid}")
            if q.status_code == 200 and q.json().get("code") == 0:
                last = q.json()["data"]
                verdict = (last.get("judgeInfo") or {}).get("verdict")
                if last.get("executionStatus") in ("COMPLETED", "FAILED", "NEEDS_ATTENTION") or verdict:
                    return {
                        "ok": True, "ms": (time.perf_counter() - t0) * 1000, "submissionId": sid,
                        "verdict": verdict, "executionStatus": last.get("executionStatus"),
                    }
            time.sleep(0.15)
        return {"ok": False, "error": "timeout", "ms": (time.perf_counter() - t0) * 1000}
    finally:
        c.close()


def run_judge_batch(h: Harness, label: str, n: int) -> dict:
    with ThreadPoolExecutor(max_workers=JUDGE_CONCURRENCY) as pool:
        rows = list(pool.map(lambda _: judge_one(h, AC_CODE), range(n)))
    lat = [r["ms"] for r in rows if r.get("ok")]
    passed = [
        r for r in rows
        if r.get("ok") and r.get("verdict") == "AC" and r.get("executionStatus") == "COMPLETED"
    ]
    return {
        "label": label, "n": n, "concurrency": JUDGE_CONCURRENCY, "rows": rows,
        "latenciesMs": lat, "timeoutOrFail": n - len(passed),
        "passRate": len(passed) / n if n else 0.0, "p95Ms": p95(lat),
        "minMs": min(lat) if lat else 0, "maxMs": max(lat) if lat else 0,
        "avgMs": sum(lat) / len(lat) if lat else 0,
    }


def stop_mock(h: Harness) -> None:
    pid = h.state.get("mockPid")
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
    h.state["mockPid"] = None
    (h.run_dir / "state.json").write_text(json.dumps(h.state, ensure_ascii=False, indent=2), encoding="utf-8")


def start_mock(h: Harness) -> int:
    out = open(h.run_dir / "logs" / "mock-model-real-p1.out.log", "ab")
    err = open(h.run_dir / "logs" / "mock-model-real-p1.err.log", "ab")
    proc = subprocess.Popen(
        [str(AI_ROOT / ".venv" / "Scripts" / "python.exe"), str(HERE / "mock_model.py"),
         "--port", str(h.state["mockModelPort"]),
         "--log", str((h.run_dir / "logs" / "mock-model.jsonl").resolve())],
        cwd=str(h.run_dir.resolve()), stdout=out, stderr=err,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
    )
    h.state["mockPid"] = proc.pid
    (h.run_dir / "state.json").write_text(json.dumps(h.state, ensure_ascii=False, indent=2), encoding="utf-8")
    ok = wait_until(
        lambda: _mock_health(h),
        timeout=15, interval=0.3,
    )
    if not ok:
        raise RuntimeError("mock restart timeout")
    return proc.pid


def _mock_health(h: Harness) -> bool:
    try:
        return httpx.get(f"{h.mock_url}/healthz", timeout=1).status_code == 200
    except Exception:
        return False


def qdrant_container(project: str) -> str:
    out = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
         "--format", "{{.ID}}|{{.Names}}"], text=True,
    )
    for line in out.splitlines():
        cid, name = line.split("|", 1)
        if "qdrant" in name:
            return cid
    raise RuntimeError("qdrant container not found")


def real_task_one(h: Harness) -> dict:
    c = login_client(h)
    try:
        sid = h.submit(c, WA_CODE)
        sub = h.wait_submission(c, sid, timeout=60)
        verdict = (sub.get("judgeInfo") or {}).get("verdict")
        t0 = time.perf_counter()
        key = uuid.uuid4().hex
        cr = c.post("/api/question/ai/tutoring/tasks", json={"submissionId": sid, "requestKey": key})
        body = cr.json() if cr.content else {}
        tid = body.get("taskId")
        if not tid:
            return {"ok": False, "ms": (time.perf_counter() - t0) * 1000, "verdict": verdict,
                    "error": f"create status={cr.status_code} body={str(body)[:160]}"}
        deadline = time.time() + TASK_TIMEOUT_SECONDS
        task = {}
        while time.time() < deadline:
            tr = c.get(f"/api/question/ai/tutoring/tasks/{tid}")
            if tr.status_code == 200:
                task = tr.json()
                if task.get("status") in ("SUCCEEDED", "FAILED"):
                    break
            time.sleep(0.35)
        elapsed_ms = (time.perf_counter() - t0) * 1000
        result = task.get("result") or {}
        ok = task.get("status") == "SUCCEEDED"
        return {
            "ok": ok, "ms": elapsed_ms, "taskId": tid, "submissionId": sid,
            "verdict": verdict, "status": task.get("status"), "errorCode": task.get("errorCode"),
            "hintLevel": result.get("hintLevel"), "templateDegraded": result.get("templateDegraded"),
            "retrievalDegraded": result.get("retrievalDegraded"),
            "citationCount": len(result.get("citations") or []),
        }
    except Exception as exc:
        return {"ok": False, "ms": 0.0, "error": repr(exc)[:300]}
    finally:
        c.close()


def run_real_tasks(h: Harness) -> dict:
    warmup = real_task_one(h)
    with ThreadPoolExecutor(max_workers=TUTOR_CONCURRENCY) as pool:
        rows = list(pool.map(lambda _: real_task_one(h), range(TUTOR_SAMPLES)))
    lat = [r["ms"] for r in rows if r.get("ok")]
    failed = [r for r in rows if not r.get("ok")]
    return {
        "n": TUTOR_SAMPLES, "concurrency": TUTOR_CONCURRENCY, "timeoutSeconds": TASK_TIMEOUT_SECONDS,
        "model": "deepseek-flash (.env)", "embedding": "qwen3.7-text-embedding-flash (.env)",
        "timing": "POST /api/question/ai/tutoring/tasks 前开始计时，到任务状态 SUCCEEDED/FAILED 且结果可读",
        "warmup": warmup, "rows": rows, "latenciesMs": lat,
        "successCount": len(lat), "failureCount": len(failed),
        "failureRate": len(failed) / TUTOR_SAMPLES if TUTOR_SAMPLES else 0.0,
        "failedSamples": failed[:5], "timeoutOrFail": len(failed), "p95Ms": p95(lat),
        "minMs": min(lat) if lat else 0, "maxMs": max(lat) if lat else 0,
        "avgMs": sum(lat) / len(lat) if lat else 0,
        "templateDegraded": sum(1 for r in rows if r.get("templateDegraded")),
        "retrievalDegraded": sum(1 for r in rows if r.get("retrievalDegraded")),
        "citationAverage": (sum(r.get("citationCount", 0) for r in rows) / len(rows)) if rows else 0,
    }


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: g3_real_perf.py <runDir>")
    run_dir = Path(sys.argv[1]).resolve()
    h = Harness(run_dir, "realp1")
    qdrant = qdrant_container(h.state["project"])
    try:
        h.reset_user_ai()
        h.mock_reset()
        start_real_worker(h)

        # 判题隔离：AI 正常（真实 Worker + 真实 Qdrant）
        for _ in range(2):
            judge_one(h, AC_CODE)
        normal = run_judge_batch(h, "judge-real-ai-normal", JUDGE_SAMPLES)

        # AI 全故障：停 Worker、Qdrant、受控模型（判题继续工作）
        h.stop_worker()
        stop_mock(h)
        subprocess.run(["docker", "stop", qdrant], check=True, capture_output=True, text=True)
        ai_probe_down = False
        try:
            r = httpx.get(f"{h.ai_url}/readyz", timeout=1)
            ai_probe_down = r.status_code != 200
        except Exception:
            ai_probe_down = True
        qdrant_down = False
        try:
            r = httpx.get(f"http://127.0.0.1:{h.state['ports']['QDRANT_PORT']}/readyz", timeout=1)
            qdrant_down = r.status_code != 200
        except Exception:
            qdrant_down = True
        fault = run_judge_batch(h, "judge-real-ai-full-fault", JUDGE_SAMPLES)

        # 恢复 AI 全部组件
        subprocess.run(["docker", "start", qdrant], check=True, capture_output=True, text=True)

        def _qdrant_ready():
            try:
                return httpx.get(f"http://127.0.0.1:{h.state['ports']['QDRANT_PORT']}/readyz", timeout=2).status_code == 200
            except Exception:
                return False

        wait_until(_qdrant_ready, timeout=30, interval=0.5)
        start_mock(h)
        h.mock_reset()
        start_real_worker(h)
        h.reset_user_ai()

        # 真实模型端到端任务
        tutor = run_real_tasks(h)

        increase = (fault["p95Ms"] / normal["p95Ms"] - 1) * 100 if normal["p95Ms"] else 0.0
        h.check(
            "REAL-P1-JUDGE-ISOLATION",
            "AI 全故障下判题 100% 正确且 p95 增幅 ≤5%（真实 Worker/Qdrant 故障注入）",
            ai_probe_down and qdrant_down and normal["timeoutOrFail"] == 0 and fault["timeoutOrFail"] == 0
            and normal["passRate"] == 1.0 and fault["passRate"] == 1.0 and increase <= 5.0,
            {"normalP95Ms": normal["p95Ms"], "faultP95Ms": fault["p95Ms"], "increasePct": increase,
             "normalPass": normal["passRate"], "faultPass": fault["passRate"],
             "aiProbeDown": ai_probe_down, "qdrantDown": qdrant_down},
        )
        h.check(
            "REAL-P1-TUTOR-P95",
            "真实模型端到端创建任务到结果可见 P95 ≤90 秒且有限终止",
            tutor["timeoutOrFail"] == 0 and tutor["p95Ms"] <= 90000,
            {"n": tutor["n"], "concurrency": tutor["concurrency"], "fail": tutor["timeoutOrFail"],
             "failureRate": tutor["failureRate"], "p95Ms": tutor["p95Ms"], "maxMs": tutor["maxMs"],
             "avgMs": tutor["avgMs"]},
        )
        payload = {
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "formal": False,
            "note": "工程实测；数据集仍 PENDING_HUMAN_REVIEW，不代表正式发布门禁。",
            "method": {
                "judgeSamples": JUDGE_SAMPLES, "judgeConcurrency": JUDGE_CONCURRENCY,
                "tutorSamples": TUTOR_SAMPLES, "tutorConcurrency": TUTOR_CONCURRENCY,
                "workerConcurrency": 2, "p95": "nearest-rank ceil(0.95*n)-1",
                "judgeWarmup": "2 AC", "tutorWarmup": "1 个不计入的真实任务",
                "faultInjection": "停 Worker、Qdrant 容器、受控模型进程",
                "model": "deepseek-flash (.env)", "embedding": "qwen3.7-text-embedding-flash (.env)",
            },
            "judgeNormal": normal, "judgeFault": fault,
            "judgeP95IncreasePct": increase, "tutor": tutor,
        }
        out = run_dir / "g3" / "real-p1-latency.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        export_snapshot(run_dir, "after-real-p1")
    except Exception as exc:
        h.check("REAL-P1", "真实模型性能与判题隔离异常", False, {"error": repr(exc)})
    finally:
        try:
            subprocess.run(["docker", "start", qdrant], capture_output=True, text=True)
        except Exception:
            pass
        try:
            if not h.state.get("mockPid"):
                start_mock(h)
        except Exception:
            pass
        try:
            # 恢复到受控 Worker，便于后续故障/浏览器测试
            h.mock_reset()
            h.start_worker(via_proxy=False)
        except Exception:
            pass
        code = h.finish()
        h.close()
        if code != 0:
            sys.exit(code)


if __name__ == "__main__":
    main()
