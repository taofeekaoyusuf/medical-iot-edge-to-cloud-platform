"""Bounded local loops; SQL commit precedes Redis acknowledgement and cleanup."""

import asyncio
import random

from medical_iot.health.incidents import Incidents
from medical_iot.health.local import postgres_url, redis_client
from medical_iot.health.store import Store
from medical_iot.monitoring import report
from medical_iot.processor.consumer import Consumer
from medical_iot.processor.runner import TRANSIENT


async def run(action, seconds=60):
    if action not in ("consume", "notify") or type(seconds) is not int or not 1 <= seconds <= 3600:
        raise ValueError("Choose consume/notify and 1..3600 seconds")
    loop = asyncio.get_running_loop()
    deadline = loop.time() + seconds
    counts = dict(processed=0, retries=0, invalid=0, swept=0)
    client = redis_client() if action == "consume" else None
    store = Store(postgres_url(), reuse=True) if client is not None else None
    incidents = Incidents(postgres_url("notifications"), reuse=True) if client is None else None
    consumers = (
        [
            Consumer(client, store, stream=stream, group="health-v1", block_ms=None)
            for stream in ("domain:v1", "status:v1")
        ]
        if client is not None
        else []
    )
    next_sweep = 0
    failures = 0
    try:
        while loop.time() < deadline:
            try:
                if incidents is not None:
                    if await asyncio.to_thread(incidents.once):
                        report("notifications", "processed")
                        counts["processed"] += 1
                    else:
                        await asyncio.sleep(0.1)
                else:
                    if loop.time() >= next_sweep:
                        swept = await asyncio.to_thread(store.sweep)
                        counts["swept"] += swept
                        next_sweep = loop.time() + (0 if swept == 100 else 10)
                    before = counts["processed"] + counts["invalid"]
                    for consumer in consumers:
                        await consumer.initialize()
                        item = await consumer.next()
                        if item:
                            try:
                                await consumer.handle(item)
                                report("health", "processed")
                                counts["processed"] += 1
                            except ValueError, TypeError, KeyError, AttributeError:
                                # Retain bad transport records for inspection, never ACK on failure.
                                counts["invalid"] += 1
                    if counts["processed"] + counts["invalid"] == before:
                        await asyncio.sleep(0.1)
                failures = 0
            except TRANSIENT:
                report("health" if client else "notifications", "retry")
                counts["retries"] += 1
                failures += 1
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
        await asyncio.to_thread((store or incidents).close)
        if client is not None:
            await client.aclose()
    return counts
