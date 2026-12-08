"""Kill a real worker process at controlled transaction boundaries, then reclaim."""

import asyncio
import os
import selectors
import subprocess
import sys
from uuid import uuid4

import pytest

from medical_iot.gateway.local import redis_client
from medical_iot.gateway.streams import StreamBuffer
from medical_iot.processor.consumer import Consumer
from medical_iot.processor.local import postgres_url
from medical_iot.processor.store import Store
from tests.processor.test_store import record, registered  # noqa: F401

pytestmark = pytest.mark.processor

CHILD = """
import asyncio, os, time
from medical_iot.gateway.local import redis_client
from medical_iot.processor.consumer import Consumer
from medical_iot.processor.local import postgres_url
from medical_iot.processor.store import Store
import medical_iot.processor.store as storage

def boundary():
    print("BOUNDARY", flush=True)
    time.sleep(120)

if os.environ["CRASH_PHASE"] == "before":
    storage.intent = lambda *a, **k: boundary()

async def main():
    client = redis_client(admin=True)
    consumer = Consumer(client, Store(postgres_url()), stream=os.environ["CRASH_STREAM"])
    await consumer.initialize()
    await consumer.persist(await consumer.next())
    boundary()

asyncio.run(main())
"""


@pytest.mark.parametrize("phase,committed_before_kill", [("before", 0), ("after", 1)])
def test_process_kill_and_pending_reclaim(registered, phase, committed_before_kill):  # noqa: F811
    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        stream = prefix + "ingress:v1"
        process = None
        store = Store(postgres_url())
        try:
            await StreamBuffer(client, prefix=prefix).append("ingress:v1", record(registered))
            process = await asyncio.to_thread(
                subprocess.Popen,
                [sys.executable, "-c", CHILD],
                env={**os.environ, "CRASH_PHASE": phase, "CRASH_STREAM": stream},
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            def reached():
                with selectors.DefaultSelector() as selector:
                    selector.register(process.stdout, selectors.EVENT_READ)
                    assert selector.select(10), "worker did not reach transaction boundary"
                    assert process.stdout.readline().strip() == b"BOUNDARY"

            await asyncio.to_thread(reached)
            process.kill()  # Only this disposable child, never database/broker processes.
            await asyncio.to_thread(process.communicate, timeout=5)
            with store.connect() as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (registered,)
                    ).fetchone()["count"]
                    == committed_before_kill
                )
            recovery = Consumer(client, store, stream=stream, lease_ms=0)
            await recovery.initialize()
            item = await recovery.next()
            assert item is not None
            await recovery.handle(item)
            with store.connect() as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (registered,)
                    ).fetchone()["count"]
                    == 1
                )
            assert await client.xlen(stream) == 0
        finally:
            if process and process.poll() is None:
                process.kill()
                await asyncio.to_thread(process.communicate, timeout=5)
            await client.delete(stream, stream + ":bytes")
            await client.aclose()

    asyncio.run(scenario())
