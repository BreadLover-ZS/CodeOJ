"""8.4 MQ 消费与确认规则：ACK / 有界退避 NACK / Reject→DLQ + Redis 重投计数。"""

from __future__ import annotations

import asyncio
import logging
import random
from typing import Any, Protocol

from app.agent.runner import Outcome, TutoringRunner, decode_dispatch_message
from app.core.config import Settings
from app.core.errors import MessageDecodeError
from app.observability.logging import metrics

logger = logging.getLogger("codeoj.ai.consumer")


class RedeliveryTracker(Protocol):
    async def incr(self, event_id: str) -> int: ...


class InMemoryRedeliveryTracker:
    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def incr(self, event_id: str) -> int:
        self.counts[event_id] = self.counts.get(event_id, 0) + 1
        return self.counts[event_id]


class RedisRedeliveryTracker:
    def __init__(self, redis_url: str, ttl_seconds: int = 3600):
        import redis.asyncio as aioredis

        self.client = aioredis.from_url(redis_url, decode_responses=True)
        self.ttl_seconds = ttl_seconds

    async def incr(self, event_id: str) -> int:
        key = f"ai:redelivery:{event_id}"
        count = int(await self.client.incr(key))
        if count == 1:
            await self.client.expire(key, self.ttl_seconds)
        return count


def _backoff_seconds(count: int) -> float:
    base = min(2.0 ** max(0, count - 1) * 0.2, 5.0)
    return base + random.uniform(0, 0.2)


class TaskConsumer:
    """把一条 MQ 投递转换为消息处置动作；不直接依赖 aio_pika，便于单元测试。"""

    def __init__(self, runner: TutoringRunner, tracker: RedeliveryTracker, settings: Settings):
        self.runner = runner
        self.tracker = tracker
        self.settings = settings

    async def process_raw(self, raw: bytes | str) -> Outcome:
        """处理消息体（尚未 ack）；返回 ack/nack/reject，nack 前按规则计数并退避。"""
        try:
            message = decode_dispatch_message(raw)
        except MessageDecodeError as exc:
            metrics.inc("ai_mq_rejected_total")
            metrics.inc("ai_mq_decode_rejected_total")
            return Outcome("reject", reason=f"DECODE_ERROR:{exc}")
        try:
            outcome = await self.runner.handle_message(message)
        except Exception:
            logger.exception("consumer handler crashed")
            outcome = Outcome("nack", reason="AI_INTERNAL_ERROR")
        if outcome.action == "nack":
            count = await self.tracker.incr(message.event_id)
            metrics.inc("ai_mq_nacked_total")
            metrics.inc(f"ai_mq_nack_{str(outcome.reason).lower()}_total")
            if count >= self.settings.max_redeliveries:
                metrics.inc("ai_mq_rejected_total")
                metrics.inc("ai_mq_dlq_total")
                return Outcome("reject", reason="REDELIVERY_EXCEEDED")
            metrics.inc("ai_mq_redelivery_total")
            await asyncio.sleep(_backoff_seconds(count))
            return Outcome("nack", reason=outcome.reason)
        if outcome.action == "ack":
            metrics.inc("ai_mq_acked_total")
        elif outcome.action == "reject":
            metrics.inc("ai_mq_rejected_total")
        return outcome


class RabbitConsumer:
    """aio_pika 消费者：手动 ACK、QoS=Worker 并发、DLX/DLQ 声明与重投保护。"""

    def __init__(self, settings: Settings, consumer: TaskConsumer):
        self.settings = settings
        self.consumer = consumer
        self._semaphore = asyncio.Semaphore(max(1, settings.worker_concurrency))
        self._connection: Any = None
        self._channel: Any = None

    async def start(self) -> None:
        import aio_pika

        s = self.settings
        self._connection = await aio_pika.connect_robust(s.rabbitmq_url)
        self._channel = await self._connection.channel(publisher_confirms=True)
        await self._channel.set_qos(prefetch_count=max(1, s.worker_concurrency))
        exchange = await self._channel.declare_exchange(s.mq_exchange, aio_pika.ExchangeType.DIRECT, durable=True)
        dlx = await self._channel.declare_exchange(s.mq_dlx, aio_pika.ExchangeType.DIRECT, durable=True)
        dlq = await self._channel.declare_queue(s.mq_dlq, durable=True)
        await dlq.bind(dlx, routing_key=s.mq_dlq_routing_key)
        queue = await self._channel.declare_queue(
            s.mq_queue,
            durable=True,
            arguments={
                "x-dead-letter-exchange": s.mq_dlx,
                "x-dead-letter-routing-key": s.mq_dlq_routing_key,
            },
        )
        await queue.bind(exchange, routing_key=s.mq_routing_key)

        async def on_message(message: Any) -> None:
            async with self._semaphore:
                outcome = await self.consumer.process_raw(message.body)
                if outcome.action == "ack":
                    await message.ack()
                elif outcome.action == "nack":
                    await message.nack(requeue=True)
                else:
                    logger.warning("rejecting ai task message: %s", outcome.reason)
                    await message.reject(requeue=False)

        await queue.consume(on_message)

    async def stop(self) -> None:
        if self._connection is not None:
            await self._connection.close()
