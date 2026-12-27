"""Round 2: run production Java and Python against isolated test infrastructure."""

import asyncio
import json
import time

import aio_pika
import httpx
from app.bootstrap import verify_broker_dependencies, verify_database
from app.consumer.worker import RabbitConsumer, RedisRedeliveryTracker, TaskConsumer
from app.core.config import Settings
from app.core.errors import ModelError
from app.core.tokens import TokenCounter
from app.observability.logging import metrics
from app.rag.indexer import KnowledgeIndexer
from app.rag.retriever import KnowledgeRetriever
from app.rag.vector_store import QdrantVectorStore
from app.repositories import db
from app.repositories.ledger import LedgerRepository
from app.tools.java_client import JavaToolClient
from sqlalchemy import text
from tests.conftest import ScriptedModel
from tests.unit.test_graph import compose_envelope, make_runner, result_payload
from tests.unit.test_rag import KeywordEmbedder, make_doc, make_verify_queries

API = "/ai/tutoring"
QUESTION = "请具体说明如何检查多组输入"


async def prepare(s, engine, store):
    counter = TokenCounter(s.model_tokenizer)
    emb = KeywordEmbedder()
    doc = make_doc("java-input", "Java 多组输入", "多组输入需要按组读取。")
    idx = KnowledgeIndexer(
        store=store, embedder=emb, counter=counter, alias=s.qdrant_alias, dimension=4
    )
    queries = await make_verify_queries(emb, [("多组输入", doc.document_id)])
    with db.session_scope() as session:
        result = await idx.build([doc], "v1", session=session, verify_queries=queries)
        assert result["ok"], result
    retriever = KnowledgeRetriever(
        store=store, embedder=emb, counter=counter, alias=s.qdrant_alias
    )
    hit = (await retriever.search("多组输入")).chunks[0]
    citation = {
        "documentId": hit.document_id,
        "documentVersion": hit.document_version,
        "chunkId": hit.chunk_id,
        "title": hit.title,
    }
    model = ScriptedModel()
    for level in (1, 2):
        if level == 2:
            model.push(
                ModelError(
                    "AI_MODEL_TIMEOUT", "injected timeout", retryable=True, sent=True
                )
            )
        model.push(json.dumps({"needKnowledge": True, "queries": ["多组输入"]}))
        model.push(json.dumps({"needKnowledge": False, "queries": []}))
        result = result_payload(level, citations=[citation])
        if level == 2:
            result["hint"] = (
                "检查读取两个整数的语句是否在循环中，每读完一组后再判断下一组是否存在。"
            )
        model.push(compose_envelope(result))
    java = JavaToolClient(s.java_base_url, s.ai_inner_auth_secret)
    ledger = LedgerRepository(engine)
    runner = make_runner(s, engine, counter, ledger, model, java, retriever)
    return runner, model, ledger, citation


async def wait_for(check, label, seconds=60):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if value := await check():
            return value
        await asyncio.sleep(0.25)
    raise TimeoutError(f"{label}: {metrics.snapshot()}")


async def verify(client, engine, model, ledger, citation, replay):
    async def request(path, code=200, body=None, **kwargs):
        resp = await client.request(
            "GET" if body is None else "POST", path, json=body, **kwargs
        )
        assert resp.status_code == code, (path, resp.status_code, resp.text[:250])
        return resp.json() if code != 403 else None

    async def ready():
        try:
            return await request("/fixture/submission")
        except httpx.TransportError:
            return False

    original = await wait_for(ready, "Java startup", 100)
    assert (
        original["status"] == 2 and json.loads(original["judgeInfo"])["verdict"] == "WA"
    )
    await request("/inner/ai-tools/tutoring-context", 403, {})
    await request(
        "/inner/ai-tools/tutoring-context",
        403,
        {},
        headers={"X-AI-Inner-Secret": "invalid"},
    )
    tasks = API + "/tasks"
    first = {"submissionId": "5001", "requestKey": "round2-first-0001"}
    other = {"X-Test-Actor": "other"}
    denied = await request(tasks, 404, first, headers=other)
    assert denied["errorCode"] == "AI_NOT_FOUND"
    print("J01 PASS access control")
    created = await request(tasks, 202, first)
    tid = created["taskId"]
    sid = created["sessionId"]
    session = API + "/sessions/" + sid
    assert (await request(tasks, 200, first))["taskId"] == tid
    await request(tasks + "/" + tid, 404, headers=other)
    await request(session, 404, headers=other)
    print("J02 PASS request replay and ownership", tid, sid)

    async def finished(task, level, generations):
        async def poll():
            state = await request(tasks + "/" + task)
            assert state["status"] != "FAILED", state
            if state["status"] != "SUCCEEDED":
                return False
            events = await request("/fixture/events/" + task)
            if len(events) != generations or any(
                e["publishState"] != "SENT" for e in events
            ):
                return False
            with engine.connect() as conn:
                runs = (
                    conn.execute(
                        text(
                            "SELECT status FROM agent_run WHERE taskId=:id ORDER BY runGeneration"
                        ),
                        {"id": task},
                    )
                    .scalars()
                    .all()
                )
            if runs != ["FAILED"] * (generations - 1) + ["SUCCEEDED"]:
                return False
            result = state["result"]
            assert result["hintLevel"] == level and result["citations"] == [citation], (
                result
            )
            assert not result["templateDegraded"] and not result["retrievalDegraded"]
            payloads = [json.loads(e["payload"]) for e in events]
            assert [p["dispatchGeneration"] for p in payloads] == list(
                range(1, generations + 1)
            )
            assert len({p["eventId"] for p in payloads}) == generations
            return events[-1]["payload"]

        return await wait_for(poll, f"task {task}")

    raw = await finished(tid, 1, 1)
    before = await request(session)
    assert before["activeTaskId"] is None and before["currentHintLevel"] == 1
    assert [m["role"] for m in before["messages"]["items"]] == ["ASSISTANT"]
    assert [c.ledgerState for c in ledger.calls(tid)] == ["SETTLED"] * 3
    print("J03 PASS first result, citation and ledger")
    await replay(raw)
    assert await request(session) == before and len(model.calls) == 3
    print("J04 PASS duplicate dispatch rejected by Java")
    follow = {
        "content": QUESTION,
        "intent": "MORE_HINT",
        "expectedSessionVersion": before["version"],
        "requestKey": "round2-next-0002",
    }
    path = session + "/messages"
    stale = dict(follow, expectedSessionVersion=before["version"] - 1)
    assert (await request(path, 409, stale))[
        "errorCode"
    ] == "AI_SESSION_VERSION_CONFLICT"
    next_task = (await request(path, 202, follow))["taskId"]
    assert (await request(path, 200, follow))["taskId"] == next_task
    print("J05 PASS version conflict and follow-up replay", next_task)
    await finished(next_task, 2, 2)
    states = sorted(call.ledgerState for call in ledger.calls(next_task))
    assert states == ["RESERVED", "SETTLED", "SETTLED", "SETTLED"], states
    after = await request(session)
    items = after["messages"]["items"]
    assert after["activeTaskId"] is None and after["currentHintLevel"] == 2
    assert [(m["role"], m["intent"]) for m in items] == [
        ("ASSISTANT", "FIRST"),
        ("USER", "MORE_HINT"),
        ("ASSISTANT", "MORE_HINT"),
    ]
    assert items[1]["content"] == QUESTION
    print("J06 PASS fail, recovery, second generation, L2 and timeout reservation")
    prompts = json.dumps(model.calls, ensure_ascii=False)
    assert (
        QUESTION in prompts
        and "R2_HIDDEN_CASE" not in prompts
        and "R2_PRIVATE_ANSWER" not in prompts
    )
    assert await request("/fixture/submission") == original
    print("J07 PASS context and original submission checks")


async def main():
    s = Settings()
    assert (
        s.mysql_host == "mysql" and s.java_base_url == "http://java:8103/api/question"
    )
    engine = db.init_engine(s.database_url)
    verify_database(s, engine)
    await verify_broker_dependencies(s)
    store = QdrantVectorStore(s.qdrant_url)
    runner, model, ledger, citation = await prepare(s, engine, store)
    tracker = RedisRedeliveryTracker(s.redis_url)
    worker = RabbitConsumer(s, TaskConsumer(runner, tracker, s))
    try:
        await worker.start()
        async with await aio_pika.connect(s.rabbitmq_url) as connection:
            channel = await connection.channel()
            exchange = await channel.get_exchange(s.mq_exchange)

            async def replay(raw):
                key = "ai_claim_rejected_terminal_total"
                previous = metrics.snapshot().get(key, 0)
                await exchange.publish(
                    aio_pika.Message(raw.encode()), routing_key=s.mq_routing_key
                )

                async def rejected():
                    return metrics.snapshot().get(key, 0) > previous

                await wait_for(rejected, "duplicate terminal claim", 15)

            async with httpx.AsyncClient(base_url=s.java_base_url, timeout=8) as client:
                await verify(client, engine, model, ledger, citation, replay)
    finally:
        await worker.stop()
        await tracker.client.aclose()
        store.client.close()
        db.reset_engine()
    print("ROUND2 PASS")


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(main(), timeout=260))
