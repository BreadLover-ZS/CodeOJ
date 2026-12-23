"""8.4 MQ 消息解码、ACK/NACK/Reject 与重投上限。"""

from __future__ import annotations

import json

import pytest

from app.agent.runner import DispatchMessage, Outcome
from app.consumer import worker as worker_module
from app.consumer.worker import InMemoryRedeliveryTracker, TaskConsumer, decode_dispatch_message
from app.core.errors import MessageDecodeError

VALID = {
    "protocolVersion": 1,
    "eventType": "AI_TASK_DISPATCH",
    "taskId": "task-01HYXXXXXX",
    "eventId": "evt-01HYXXXXXX",
    "dispatchGeneration": 1,
    "traceId": "trace-01HYXXXXXX",
    "publishedAt": "2026-12-23T08:00:00.000Z",
}


def test_decode_valid_and_invalid_messages():
    message = decode_dispatch_message(json.dumps(VALID))
    assert message.task_id == "task-01HYXXXXXX"
    assert message.dispatch_generation == 1

    for mutate in (
        lambda d: d.update(protocolVersion=2),
        lambda d: d.update(eventType="OTHER"),
        lambda d: d.pop("taskId"),
        lambda d: d.update(dispatchGeneration=0),
        lambda d: d.update(traceId=""),
        lambda d: d.pop("publishedAt"),
    ):
        data = dict(VALID)
        mutate(data)
        with pytest.raises(MessageDecodeError):
            decode_dispatch_message(json.dumps(data))
    with pytest.raises(MessageDecodeError):
        decode_dispatch_message("not json")
    with pytest.raises(MessageDecodeError):
        decode_dispatch_message(b"x" * 3000)
    with pytest.raises(MessageDecodeError):
        decode_dispatch_message(b"\xff\xfe")


class StubRunner:
    def __init__(self, outcomes: list[Outcome]):
        self.outcomes = list(outcomes)
        self.messages: list[DispatchMessage] = []

    async def handle_message(self, message: DispatchMessage) -> Outcome:
        self.messages.append(message)
        return self.outcomes.pop(0)


@pytest.mark.asyncio
async def test_consumer_disposition_rules(settings, monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(worker_module.asyncio, "sleep", no_sleep)
    settings.max_redeliveries = 2
    tracker = InMemoryRedeliveryTracker()

    # 坏消息直接 Reject，不调用 runner
    runner = StubRunner([])
    consumer = TaskConsumer(runner, tracker, settings)
    rejected = await consumer.process_raw("{bad json")
    assert rejected.action == "reject" and rejected.reason.startswith("DECODE_ERROR")
    assert runner.messages == []

    # ACK
    runner = StubRunner([Outcome("ack", reason="CLAIM_FALSE:STALE_EVENT")])
    consumer = TaskConsumer(runner, tracker, settings)
    acked = await consumer.process_raw(json.dumps(VALID))
    assert acked.action == "ack"
    assert runner.messages[0].event_id == "evt-01HYXXXXXX"
    assert tracker.counts == {}

    # 第一次 NACK：计数 1 < 2 → 退避后 requeue
    runner = StubRunner([Outcome("nack", reason="AI_CONTEXT_UNAVAILABLE"), Outcome("nack", reason="AI_CONTEXT_UNAVAILABLE")])
    consumer = TaskConsumer(runner, tracker, settings)
    first = await consumer.process_raw(json.dumps(VALID))
    assert first.action == "nack"
    assert tracker.counts["evt-01HYXXXXXX"] == 1
    # 第二次达到上限 → 不再 requeue，Reject 进 DLQ
    second = await consumer.process_raw(json.dumps(VALID))
    assert second.action == "reject" and second.reason == "REDELIVERY_EXCEEDED"
    assert tracker.counts["evt-01HYXXXXXX"] == 2

    # 不同 eventId 独立计数
    other = dict(VALID, eventId="evt-other")
    runner = StubRunner([Outcome("ack")])
    consumer = TaskConsumer(runner, tracker, settings)
    assert (await consumer.process_raw(json.dumps(other))).action == "ack"


@pytest.mark.asyncio
async def test_consumer_converts_runner_exception_to_bounded_nack(settings, monkeypatch):
    async def no_sleep(_seconds):
        return None

    monkeypatch.setattr(worker_module.asyncio, "sleep", no_sleep)
    settings.max_redeliveries = 3

    class CrashingRunner:
        async def handle_message(self, message):
            raise RuntimeError("boom")

    consumer = TaskConsumer(CrashingRunner(), InMemoryRedeliveryTracker(), settings)
    outcome = await consumer.process_raw(json.dumps(VALID))
    assert outcome.action == "nack"
    assert outcome.reason == "AI_INTERNAL_ERROR"
