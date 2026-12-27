"""Isolated Docker exercise for the Python worker, with scripted Java/LLM/embedding."""
import asyncio
import json
from uuid import uuid4

import aio_pika
from sqlalchemy import text

from app.bootstrap import verify_broker_dependencies, verify_database
from app.consumer.worker import RabbitConsumer, RedisRedeliveryTracker, TaskConsumer
from app.core.config import Settings
from app.core.errors import ToolError
from app.core.timeutil import iso_z, utcnow
from app.core.tokens import TokenCounter
from app.observability.logging import metrics
from app.rag.indexer import KnowledgeIndexer
from app.rag.retriever import KnowledgeRetriever
from app.rag.vector_store import QdrantVectorStore
from app.repositories import db
from app.repositories.ledger import LedgerRepository
from tests.conftest import ScriptedModel
from tests.unit.test_graph import FakeJava, compose_envelope, make_runner, result_payload
from tests.unit.test_rag import KeywordEmbedder, make_doc, make_verify_queries


class JavaStub(FakeJava):
    async def claim(self, *args):
        if not self.claim_calls:
            self.claim_calls.append(args)
            raise ToolError("AI_TOOL_TIMEOUT", "simulated first request timeout")
        if self.complete_calls:
            return {"claimed": False, "reason": "TERMINAL"}
        return await super().claim(*args)


async def prepare(s, engine, store):
    counter = TokenCounter(s.model_tokenizer)
    emb = KeywordEmbedder()
    doc = make_doc("java-input", "Java 多组输入", "多组输入需要按组读取。")
    idx = KnowledgeIndexer(store=store, embedder=emb, counter=counter, alias=s.qdrant_alias, dimension=4)
    queries = await make_verify_queries(emb, [("多组输入", doc.document_id)])
    with db.session_scope() as session:
        result = await idx.build([doc], "v1", session=session, verify_queries=queries)
        assert result["ok"], result
    retriever = KnowledgeRetriever(store=store, embedder=emb, counter=counter, alias=s.qdrant_alias)
    hit = (await retriever.search("多组输入")).chunks[0]
    citation = dict(documentId=hit.document_id, documentVersion=hit.document_version,
                    chunkId=hit.chunk_id, title=hit.title)
    model = ScriptedModel()
    model.push(json.dumps(dict(needKnowledge=True, queries=["多组输入"])))
    model.push(json.dumps(dict(needKnowledge=False, queries=[])))
    model.push(compose_envelope(result_payload(citations=[citation])))
    java = JavaStub(s)
    java.claim_response["runId"] = str(uuid4())
    ledger = LedgerRepository(engine)
    runner = make_runner(s, engine, counter, ledger, model, java, retriever)
    return runner, java, ledger, citation


async def wait_metric(name, count):
    for _ in range(300):
        if metrics.snapshot().get(name, 0) >= count:
            return
        await asyncio.sleep(0.1)
    raise AssertionError((name, metrics.snapshot()))


async def main():
    s = Settings()
    assert s.mysql_host == "mysql" and s.qdrant_url == "http://vector:6333"
    engine = db.init_engine(s.database_url)
    verify_database(s, engine)
    await verify_broker_dependencies(s)
    store = QdrantVectorStore(s.qdrant_url)
    runner, java, ledger, citation = await prepare(s, engine, store)
    print("PASS: MySQL migration and Qdrant index/search")
    tracker = RedisRedeliveryTracker(s.redis_url)
    worker = RabbitConsumer(s, TaskConsumer(runner, tracker, s))
    event, task = str(uuid4()), str(uuid4())
    java.tutoring["taskId"] = task
    body = json.dumps(dict(protocolVersion=1, eventType="AI_TASK_DISPATCH", taskId=task,
                           eventId=event, dispatchGeneration=1, traceId=event,
                           publishedAt=iso_z(utcnow()))).encode()
    try:
        await worker.start()
        async with await aio_pika.connect(s.rabbitmq_url) as connection:
            channel = await connection.channel()
            exchange = await channel.get_exchange(s.mq_exchange)
            for count in [1, 2]:
                await exchange.publish(aio_pika.Message(body), routing_key=s.mq_routing_key)
                await wait_metric("ai_mq_acked_total", count)
            assert await tracker.client.get("ai:redelivery:" + event) == "1"
            assert len(java.complete_calls) == 1 and not java.fail_calls
            result = java.complete_calls[0]["result"]
            assert result["citations"] == [citation] and not result["templateDegraded"]
            assert [call.ledgerState for call in ledger.calls(task)] == ["SETTLED"] * 3
            with engine.connect() as conn:
                assert conn.execute(text("SELECT status FROM agent_run WHERE taskId=:t"), {"t": task}).scalar_one() == "SUCCEEDED"
            print("PASS: retry, Redis counter, duplicate delivery, single completion and ledger")
            await exchange.publish(aio_pika.Message(b"invalid-json"), routing_key=s.mq_routing_key)
            dlq = await channel.get_queue(s.mq_dlq)
            async with dlq.iterator() as messages:
                bad = await asyncio.wait_for(messages.__anext__(), timeout=10)
                assert bad.body == b"invalid-json"
                await bad.ack()
            print("PASS: malformed event routed to DLQ")
    finally:
        await worker.stop()
        await tracker.client.aclose()
        store.client.close()
        db.reset_engine()
    print("PASS: worker integration")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=100))
