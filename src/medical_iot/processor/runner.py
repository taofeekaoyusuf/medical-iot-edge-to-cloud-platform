"""Bounded local worker loops; infrastructure failures retain pending work."""

import asyncio
import queue
import random

import psycopg
from redis.exceptions import RedisError

from medical_iot.gateway.streams import BufferFull
from medical_iot.processor.consumer import Consumer
from medical_iot.processor.local import postgres_url, redis_client
from medical_iot.processor.outbox import Outbox
from medical_iot.processor.relay import ReceiptPublisher, Relay
from medical_iot.processor.store import CapacityError, Store

TRANSIENT = (
    OSError,
    ConnectionError,
    RedisError,
    psycopg.Error,
    CapacityError,
    BufferFull,
    queue.Empty,
)


async def run(action, seconds=60):
    if action not in ("consume", "relay") or type(seconds) is not int or not 1 <= seconds <= 3600:
        raise ValueError("Choose consume/relay and 1..3600 seconds")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    client = redis_client("processor" if action == "consume" else "relay")
    counts = {"processed": 0, "retries": 0}
    publisher = None
    store = Store(postgres_url(), reuse=True) if action == "consume" else None
    consumer = Consumer(client, store) if store else None
    outbox = Outbox(postgres_url("relay"), reuse=True) if action == "relay" else None
    failures = 0
    try:
        while loop.time() < deadline:
            try:
                if consumer:
                    await consumer.initialize()
                    item = await consumer.next()
                    if item:
                        await consumer.handle(item)
                        counts["processed"] += 1
                else:
                    if publisher is None:
                        publisher = ReceiptPublisher()
                        opening = asyncio.create_task(asyncio.to_thread(publisher.open))
                        try:
                            await asyncio.shield(opening)
                        except asyncio.CancelledError:
                            await asyncio.gather(opening, return_exceptions=True)
                            raise
                    if await Relay(outbox, client, publisher).once():
                        counts["processed"] += 1
                    else:
                        await asyncio.sleep(0.1)
                failures = 0
            except TRANSIENT:
                counts["retries"] += 1
                failures += 1
                if publisher is not None:
                    await asyncio.to_thread(publisher.close)
                    publisher = None
                await asyncio.sleep(
                    max(
                        0,
                        min(
                            deadline - loop.time(),
                            random.uniform(0.1, min(60, 2 ** min(failures, 6))),
                        ),
                    )
                )
    finally:
        if publisher is not None:
            await asyncio.to_thread(publisher.close)
        await asyncio.to_thread((store or outbox.store).close)
        await client.aclose()
    return counts
