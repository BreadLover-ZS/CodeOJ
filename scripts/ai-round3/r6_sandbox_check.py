"""第六轮短时限隔离沙箱复测：AC、TLE、异常退出后的回收与平台错误检查。

直接调用本轮独立栈的 codesandbox /executeCode（使用 state/credentials 中的本轮凭据，不打印）。
运行：python scripts/ai-round3/r6_sandbox_check.py <runDir>
输出：runDir/g3/sandbox-short-check.json
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

import httpx

AC_CODE = 'public class Main { public static void main(String[] a){ System.out.print("1"); } }'
TLE_CODE = 'public class Main { public static void main(String[] a){ while(true){} } }'
HALT_CODE = 'public class Main { public static void main(String[] a){ Runtime.getRuntime().halt(7); } }'


def call(sandbox_url: str, secret: str, code: str, limit_ms: int) -> dict:
    payload = {
        "language": "java", "code": code, "inputList": ["1"], "runTimeLimitMs": limit_ms,
        "executionToken": str(uuid.uuid4()),
        "executionDeadlineEpochMs": int(time.time() * 1000) + 30000,
    }
    t0 = time.perf_counter()
    try:
        r = httpx.post(f"{sandbox_url}/executeCode", headers={"auth": secret}, json=payload, timeout=45)
        ms = round((time.perf_counter() - t0) * 1000)
        try:
            body = r.json()
        except Exception:
            body = {"raw": r.text[:300]}
        return {
            "http": r.status_code, "ms": ms, "outcome": body.get("outcome"),
            "errorCode": body.get("errorCode"), "message": body.get("message"),
            "outputList": body.get("outputList"),
            "verdict": (body.get("judgeInfo") or {}).get("verdict"),
            "judgeInfo": body.get("judgeInfo"),
        }
    except Exception as exc:
        return {"http": None, "ms": round((time.perf_counter() - t0) * 1000), "error": repr(exc)[:300]}


def main() -> None:
    if len(sys.argv) < 2:
        raise SystemExit("usage: r6_sandbox_check.py <runDir>")
    rd = Path(sys.argv[1]).resolve()
    state = json.loads((rd / "state.json").read_text(encoding="utf-8"))
    creds = json.loads((rd / "credentials.json").read_text(encoding="utf-8"))
    url = f"http://127.0.0.1:{state['ports']['SANDBOX_PORT']}"
    secret = creds["sandboxSecret"]
    results: dict = {
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "sandbox": "codeoj-ai-codesandbox:isolated (Docker Desktop Linux container)",
        "runTimeLimitMs": 500,
        "shortAc": [], "tle": [], "exceptionExit": [], "recoveryAcAfterTle": [],
    }
    # 短时限 AC ×6
    for i in range(6):
        row = call(url, secret, AC_CODE, 500)
        row["i"] = i + 1
        results["shortAc"].append(row)
    # 超时 TLE ×2（500ms 窗口）
    for i in range(2):
        row = call(url, secret, TLE_CODE, 500)
        row["i"] = i + 1
        results["tle"].append(row)
    # 异常退出 ×2：Runtime.halt 非零；随后 AC 应正常，证明没有残留占槽/容器
    for i in range(2):
        row = call(url, secret, HALT_CODE, 500)
        row["i"] = i + 1
        results["exceptionExit"].append(row)
        recovery = call(url, secret, AC_CODE, 500)
        recovery["afterException"] = i + 1
        results["recoveryAcAfterTle"].append(recovery)

    ac_ok = all(
        r.get("outcome") == "EXECUTED" and r.get("outputList") == ["1"] and r.get("http") == 200
        for r in results["shortAc"]
    )
    tle_ok = all(
        r.get("outcome") == "TLE" and r.get("errorCode") == "CASE_WALL_TIME_EXCEEDED"
        for r in results["tle"]
    )
    # 异常退出结果可能是 EXECUTED/FAILED/RE 等；关键是不产生 PLATFORM_ERROR 且不阻断后续请求
    exception_no_platform = all(r.get("outcome") != "PLATFORM_ERROR" for r in results["exceptionExit"])
    recovery_ok = all(
        r.get("outcome") == "EXECUTED" and r.get("outputList") == ["1"]
        for r in results["recoveryAcAfterTle"]
    )
    platform_errors = [
        r for bucket in ("shortAc", "tle", "exceptionExit", "recoveryAcAfterTle")
        for r in results[bucket] if r.get("outcome") == "PLATFORM_ERROR"
    ]
    results["summary"] = {
        "shortAcOk": ac_ok, "tleOk": tle_ok, "exceptionNoPlatformError": exception_no_platform,
        "recoveryAcAfterExceptionOk": recovery_ok,
        "platformErrorCount": len(platform_errors),
        "shortAcElapsedMs": [r["ms"] for r in results["shortAc"]],
        "tleElapsedMs": [r["ms"] for r in results["tle"]],
        "recoveryElapsedMs": [r["ms"] for r in results["recoveryAcAfterTle"]],
    }
    results["passed"] = bool(ac_ok and tle_ok and exception_no_platform and recovery_ok and not platform_errors)
    out = rd / "g3" / "sandbox-short-check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(results["summary"], ensure_ascii=False))
    print(f"OUT {out}")
    raise SystemExit(0 if results["passed"] else 1)


if __name__ == "__main__":
    main()
