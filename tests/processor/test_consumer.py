import asyncio
from uuid import uuid4

import pytest

from medical_iot.gateway.local import redis_client
from medical_iot.gateway.streams import StreamBuffer
from medical_iot.processor.consumer import Consumer
from medical_iot.processor.store import Store
from medical_iot.registry.local import database_url
from tests.processor.test_store import record, registered  # noqa: F401

pytestmark = pytest.mark.processor


def test_reclaim_after_database_commit_before_redis_ack(registered):  # noqa: F811
    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        stream = prefix + "ingress:v1"
        store = Store(database_url(owner=True))
        first = Consumer(client, store, stream=stream, consumer="first", lease_ms=0)
        second = Consumer(client, store, stream=stream, consumer="second", lease_ms=0)
        try:
            await first.initialize()
            await StreamBuffer(client, prefix=prefix).append("ingress:v1", record(registered))
            item = await first.next()
            await first.persist(item)
            # Simulate the worker dying after SQL commit, before Redis acknowledgement.
            replay = await second.next()
            assert replay[0] == item[0]
            assert await first.retire(item[0]) == 0  # Old owner is fenced.
            await second.handle(replay)
            assert await client.xlen(stream) == 0
            assert int(await client.get(stream + ":bytes")) == 0
            with store.connect() as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (registered,)
                    ).fetchone()["count"]
                    == 1
                )
        finally:
            await client.delete(stream, stream + ":bytes")
            await client.aclose()

    asyncio.run(scenario())


def test_cleanup_respects_other_consumer_group(registered):  # noqa: F811
    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        stream = prefix + "ingress:v1"
        consumer = Consumer(client, Store(database_url(owner=True)), stream=stream)
        try:
            await consumer.initialize()
            await client.xgroup_create(stream, "audit", "0")
            await StreamBuffer(client, prefix=prefix).append("ingress:v1", record(registered))
            item = await consumer.next()
            await consumer.handle(item)
            assert await client.xlen(stream) == 1
            await client.xreadgroup("audit", "other", {stream: ">"}, count=1)
            assert await consumer.retire(item[0]) == 1
            await client.xack(stream, "audit", item[0])
            assert await consumer.retire(item[0]) == 2
            assert await client.xlen(stream) == 0
        finally:
            await client.delete(stream, stream + ":bytes")
            await client.aclose()

    asyncio.run(scenario())


def test_database_failure_leaves_redis_pending_for_retry(registered, monkeypatch):  # noqa: F811
    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        stream = prefix + "ingress:v1"
        store = Store(database_url(owner=True))
        consumer = Consumer(client, store, stream=stream, lease_ms=0)
        try:
            await consumer.initialize()
            await StreamBuffer(client, prefix=prefix).append("ingress:v1", record(registered))
            item = await consumer.next()
            original = store.process

            def unavailable(record):
                raise ConnectionError("injected SQL outage")

            monkeypatch.setattr(store, "process", unavailable)
            with pytest.raises(ConnectionError):
                await consumer.handle(item)
            assert (await client.xpending(stream, consumer.group))["pending"] == 1
            assert await client.xlen(stream) == 1
            monkeypatch.setattr(store, "process", original)
            await consumer.handle(await consumer.next())
            assert await client.xlen(stream) == 0
        finally:
            await client.delete(stream, stream + ":bytes")
            await client.aclose()

    asyncio.run(scenario())
