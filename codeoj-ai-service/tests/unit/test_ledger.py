"""8.6 Token 账本预留—结算不变量。"""

from __future__ import annotations

from app.repositories.ledger import LedgerRepository


def _reserve(ledger: LedgerRepository, task: str = "task-1", reserved_in: int = 8000, reserved_out: int = 2000,
             budget: int = 120000, call_no: int = 1, run_id: str = "run-1"):
    return ledger.reserve(
        task_id=task, run_id=run_id, call_no=call_no, purpose="COMPOSE", model="fake-model",
        reserved_input=reserved_in, reserved_output=reserved_out, token_budget=budget,
        estimation_mode="TOKENIZER",
    )


def test_reserve_checks_and_persists_reserved_before_call(ledger):
    reservation = _reserve(ledger)
    assert reservation is not None
    usage = ledger.usage("task-1")
    assert usage.reserved_tokens == 10000
    assert usage.total_tokens == 10000
    calls = ledger.calls("task-1")
    assert len(calls) == 1
    assert calls[0].ledgerState == "RESERVED"
    assert calls[0].reservedInputTokens == 8000
    assert calls[0].reservedOutputTokens == 2000


def test_reserve_rejects_when_budget_exhausted(ledger):
    assert _reserve(ledger, reserved_in=8000, reserved_out=2000, budget=10000, call_no=1) is not None
    assert _reserve(ledger, reserved_in=1, reserved_out=1, budget=10000, call_no=2, run_id="run-2") is None
    assert len(ledger.calls("task-1")) == 1


def test_settlement_takes_max_of_actual_and_reserved(ledger):
    reservation = _reserve(ledger, reserved_in=8000, reserved_out=2000)
    settlement = ledger.settle(reservation.call_id, actual_input=5000, actual_output=1000, usage_present=True)
    assert settlement.settled_tokens == 10000  # max(6000, 10000)，不返还差额
    assert settlement.actual_total == 6000
    assert settlement.overrun is False
    call = ledger.calls("task-1")[0]
    assert call.ledgerState == "SETTLED"
    assert call.actualInputTokens == 5000
    assert call.settledTokens == 10000


def test_missing_usage_settles_at_reserved_amount(ledger):
    reservation = _reserve(ledger)
    settlement = ledger.settle(reservation.call_id, actual_input=None, actual_output=None, usage_present=False)
    assert settlement.settled_tokens == 10000
    assert ledger.usage("task-1").settled_tokens == 10000


def test_unknown_outcome_reservation_is_never_released_and_inherited_by_new_run(ledger):
    first = _reserve(ledger, run_id="run-1", call_no=1)
    ledger.note_unknown(first.call_id, error_code="AI_MODEL_TIMEOUT")
    assert ledger.usage("task-1").reserved_tokens == 10000
    # 新 run 继承保守记账：预算足够时新预留需扣除旧 run 的 RESERVED
    second = _reserve(ledger, run_id="run-2", call_no=1, reserved_in=1000, reserved_out=500, budget=10500)
    assert second is None  # 10000 + 1500 > 10500
    third = _reserve(ledger, run_id="run-2", call_no=2, reserved_in=1000, reserved_out=500, budget=11500)
    assert third is not None
    assert ledger.usage("task-1").total_tokens == 11500


def test_only_not_sent_request_can_be_aborted(ledger):
    reservation = _reserve(ledger)
    assert ledger.abort(reservation.call_id) is True
    assert ledger.usage("task-1").total_tokens == 0
    # 已结算的不能被 abort
    settled = _reserve(ledger, call_no=2)
    ledger.settle(settled.call_id, actual_input=1, actual_output=1, usage_present=True)
    assert ledger.abort(settled.call_id) is False
    assert ledger.usage("task-1").settled_tokens == 10000


def test_actual_over_reservation_records_overrun_and_freezes_future_calls(ledger):
    reservation = _reserve(ledger, reserved_in=8000, reserved_out=2000, budget=15000)
    settlement = ledger.settle(reservation.call_id, actual_input=9000, actual_output=1001, usage_present=True)
    assert settlement.overrun is True
    assert settlement.settled_tokens == 10001
    usage = ledger.usage("task-1")
    assert usage.settled_tokens == 10001
    # 只要出现实际 > 预留，即使剩余预算仍够，也必须冻结该 task 后续所有预留（8.6）
    assert _reserve(ledger, call_no=2, reserved_in=4000, reserved_out=1000, budget=15000) is None
    assert _reserve(ledger, call_no=3, reserved_in=1000, reserved_out=500, budget=15000) is None
    assert [c.ledgerState for c in ledger.calls("task-1")] == ["SETTLED"]


def test_overrun_freezes_even_when_actual_is_below_budget(ledger):
    reservation = _reserve(ledger, reserved_in=8000, reserved_out=2000, budget=15000)
    settlement = ledger.settle(reservation.call_id, actual_input=8000, actual_output=2001, usage_present=True)
    assert settlement.overrun is True
    # 实际 10001 仍小于预算 15000，但已触发 overrun，新 run 的预留必须被拒绝
    assert _reserve(ledger, call_no=1, reserved_in=100, reserved_out=100, budget=15000) is None


def test_reservation_is_atomic_under_concurrent_reserves(engine, ledger):
    import concurrent.futures

    def attempt(index: int):
        return ledger.reserve(
            task_id="task-concurrent", run_id=f"run-{index}", call_no=1, purpose="COMPOSE",
            model="fake-model", reserved_input=4000, reserved_output=1000, token_budget=10000,
            estimation_mode="TOKENIZER",
        )

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(attempt, range(4)))
    granted = [r for r in results if r is not None]
    assert len(granted) == 2  # 每次 5000，预算 10000，最多两笔
    assert ledger.usage("task-concurrent").total_tokens == 10000
