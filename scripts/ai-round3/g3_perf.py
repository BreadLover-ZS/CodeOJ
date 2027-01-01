"""G3 P1 性能与判题隔离实测（独立栈）。

- 受控模型 + 真实 Java/Python/Embedding/Qdrant 栈测量辅导端到端时延（无积压，串行样本）；
- 同批 AC 判题在 AI 正常 / AI 全故障（Worker、受控模型、Qdrant 全停）下各测量一次，
  比较 100% 判题正确率与 p95 增幅（故障 p95 / 正常 p95 - 1）。
原始时延写入 runDir/g3/p1-latency.json；受控模型结果不能冒充真实模型供应商 P95。
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))

import httpx  # noqa: E402

from export_evidence import export_snapshot  # noqa: E402
from g3_common import AC_CODE, Harness, PYTHON, wait_until  # noqa: E402

JUDGE_SAMPLES = 24
JUDGE_CONCURRENCY = 2
TUTOR_SAMPLES = 8
TUTOR_CONCURRENCY = 1


def p95(values: list[float]) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return ordered[index]


def login_client(h: Harness) -> httpx.Client:
    c = httpx.Client(base_url=h.gw, timeout=30.0)
    r = c.post("/api/user/login", json={"userAccount": h.seed["accountA"], "userPassword": h.seed["password"]})
    if r.status_code != 200 or r.json().get("code") != 0:
        raise RuntimeError("perf login failed")
    return c


def judge_one(h: Harness, code: str) -> dict:
    c = login_client(h)
    try:
        key = f"g3p1-{int(time.time() * 1000)}-{threading.get_ident()}"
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
                    ms = (time.perf_counter() - t0) * 1000
                    return {"ok": True, "ms": ms, "submissionId": sid,
                            "verdict": verdict, "executionStatus": last.get("executionStatus")}
            time.sleep(0.15)
        return {"ok": False, "error": "timeout", "ms": (time.perf_counter() - t0) * 1000}
    finally:
        c.close()


def run_judge_batch(h: Harness, label: str, n: int) -> dict:
    with ThreadPoolExecutor(max_workers=JUDGE_CONCURRENCY) as pool:
        rows = list(pool.map(lambda _: judge_one(h, AC_CODE), range(n)))
    lat = [r["ms"] for r in rows if r.get("ok")]
    passed = [r for r in rows if r.get("ok") and r.get("verdict") == "AC" and r.get("executionStatus") == "COMPLETED"]
    return {
        "label": label, "n": n, "concurrency": JUDGE_CONCURRENCY, "warmup": "2 次 AC 提交（不计入）",
        "rows": rows, "latenciesMs": lat, "timeoutOrFail": n - len(passed),
        "passRate": len(passed) / n if n else 0.0, "p95Ms": p95(lat), "minMs": min(lat) if lat else 0,
        "maxMs": max(lat) if lat else 0, "avgMs": sum(lat) / len(lat) if lat else 0,
    }


def stop_mock(h: Harness) -> None:
    pid = h.state.get("mockPid")
    if pid:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, text=True)
    h.state["mockPid"] = None
    (h.run_dir / "state.json").write_text(json.dumps(h.state, ensure_ascii=False, indent=2), encoding="utf-8")


def start_mock(h: Harness) -> int:
    out = open(h.run_dir / "logs" / "mock-model-p1.out.log", "ab")
    err = open(h.run_dir / "logs" / "mock-model-p1.err.log", "ab")
    proc = subprocess.Popen(
        [str(PYTHON), str(HERE / "mock_model.py"), "--port", str(h.state["mockModelPort"]),
         "--log", str(h.run_dir / "logs" / "mock-model.jsonl")],
        cwd=str(h.run_dir), stdout=out, stderr=err,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS,
    )
    h.state["mockPid"] = proc.pid
    (h.run_dir / "state.json").write_text(json.dumps(h.state, ensure_ascii=False, indent=2), encoding="utf-8")
    def _mock_ready():
        try:
            return httpx.get(f"{h.mock_url}/healthz", timeout=1).status_code == 200
        except Exception:
            return False
    if not wait_until(_mock_ready, timeout=15, interval=0.3):
        raise RuntimeError("mock restart timeout")
    return proc.pid


def qdrant_container(project: str) -> str:
    out = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", f"label=com.docker.compose.project={project}",
         "--format", "{{.ID}}|{{.Names}}"], text=True
    )
    for line in out.splitlines():
        cid, name = line.split("|", 1)
        if "qdrant" in name:
            return cid
    raise RuntimeError("qdrant container not found")


def run_tutor_samples(h: Harness) -> dict:
    rows = []
    # 预热 1 个辅导任务（不计入）
    warm = h.new_task()
    wf = h.wait_task(h.client_a, warm["taskId"], timeout=90)
    warm_ok = wf.get("status") == "SUCCEEDED"
    for _ in range(TUTOR_SAMPLES):
        t0 = time.perf_counter()
        sid = h.submit(h.client_a, AC_CODE)
        h.wait_submission(h.client_a, sid)
        st, body = h.create_task(h.client_a, sid)
        tid = body.get("taskId")
        final = h.wait_task(h.client_a, tid, timeout=100) if tid else {"status": "CREATE_FAILED", "createStatus": st}
        ms = (time.perf_counter() - t0) * 1000
        result = final.get("result") or {}
        rows.append({
            "ok": final.get("status") == "SUCCEEDED", "ms": ms, "taskId": tid,
            "status": final.get("status"), "templateDegraded": result.get("templateDegraded"),
            "retrievalDegraded": result.get("retrievalDegraded"),
            "citationCount": len(result.get("citations") or []),
        })
    lat = [r["ms"] for r in rows if r.get("ok")]
    return {
        "n": TUTOR_SAMPLES, "concurrency": TUTOR_CONCURRENCY, "workerConcurrency": 2,
        "model": "controlled-r3a", "embedding": "from .env (real)", "qdrant": "real",
        "warmupOk": warm_ok, "rows": rows, "latenciesMs": lat,
        "timeoutOrFail": len(rows) - len(lat), "p95Ms": p95(lat),
        "minMs": min(lat) if lat else 0, "maxMs": max(lat) if lat else 0,
        "avgMs": sum(lat) / len(lat) if lat else 0,
        "templateDegraded": sum(1 for r in rows if r.get("templateDegraded")),
        "retrievalDegraded": sum(1 for r in rows if r.get("retrievalDegraded")),
    }


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: g3_perf.py <runDir>")
    run_dir = Path(sys.argv[1])
    h = Harness(run_dir, "p1")
    qdrant = qdrant_container(h.state["project"])
    try:
        h.mock_reset()
        h.start_worker(via_proxy=False)
        # 预热判题 2 次
        for _ in range(2):
            judge_one(h, AC_CODE)
        normal = run_judge_batch(h, "judge-ai-normal", JUDGE_SAMPLES)

        # AI 全故障：停 Worker、受控模型、Qdrant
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
        fault = run_judge_batch(h, "judge-ai-full-fault", JUDGE_SAMPLES)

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
        h.start_worker(via_proxy=False)
        h.reset_user_ai()
        tutor = run_tutor_samples(h)

        increase = (fault["p95Ms"] / normal["p95Ms"] - 1) * 100 if normal["p95Ms"] else 0.0
        h.check(
            "P1-JUDGE-ISOLATION", "AI 全故障下判题 100% 正确且 p95 增幅 ≤5%",
            ai_probe_down and qdrant_down and normal["timeoutOrFail"] == 0 and fault["timeoutOrFail"] == 0
            and normal["passRate"] == 1.0 and fault["passRate"] == 1.0 and increase <= 5.0,
            {"normalP95Ms": normal["p95Ms"], "faultP95Ms": fault["p95Ms"], "increasePct": increase,
             "normalPass": normal["passRate"], "faultPass": fault["passRate"],
             "normalTimeoutFail": normal["timeoutOrFail"], "faultTimeoutFail": fault["timeoutOrFail"],
             "aiProbeDown": ai_probe_down, "qdrantDown": qdrant_down},
        )
        h.check(
            "P1-TUTOR-P95", "无积压受控模型辅导端到端 P95 ≤90 秒且有限终止（真实模型供应商 P95 未测）",
            tutor["timeoutOrFail"] == 0 and tutor["p95Ms"] <= 90000,
            {"p95Ms": tutor["p95Ms"], "maxMs": tutor["maxMs"], "avgMs": tutor["avgMs"],
             "fail": tutor["timeoutOrFail"], "model": tutor["model"], "n": tutor["n"]},
        )
        payload = {
            "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "method": {
                "judgeSamples": JUDGE_SAMPLES, "judgeConcurrency": JUDGE_CONCURRENCY,
                "tutorSamples": TUTOR_SAMPLES, "tutorConcurrency": TUTOR_CONCURRENCY,
                "workerConcurrency": 2, "p95": "nearest-rank ceil(0.95*n)-1",
                "warmup": "judge 2 AC + tutor 1 task", "model": "controlled-r3a",
                "realModelP95": "UNMEASURED_BULK_QUOTA",
            },
            "judgeNormal": normal, "judgeFault": fault,
            "judgeP95IncreasePct": increase, "tutor": tutor,
        }
        out = run_dir / "g3" / "p1-latency.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        export_snapshot(run_dir, "after-p1")
    except Exception as exc:
        h.check("P1", "P1 suite exception", False, {"error": repr(exc)})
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
