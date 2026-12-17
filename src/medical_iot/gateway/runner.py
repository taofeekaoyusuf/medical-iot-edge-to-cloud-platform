"""Bounded local gateway supervisor; source receipts remain a Stage 7 responsibility."""

import asyncio
import queue
import random

import psycopg
from redis.exceptions import RedisError

from medical_iot.gateway.admission import Admission, RegistryReader
from medical_iot.gateway.local import redis_client
from medical_iot.gateway.mqtt import GatewaySession
from medical_iot.gateway.streams import BufferFull, StreamBuffer


class Gateway:
    def __init__(self, buffer=None):
        self.client = None if buffer is not None else redis_client()
        self.reader = RegistryReader()
        self.admission = Admission(
            buffer if buffer is not None else StreamBuffer(self.client), self.reader
        )
        self.session = None
        self.connections = 0
        self.retries = 0
        self.peak_queued = 0

    async def run(self, seconds: int = 60):
        if type(seconds) is not int or not 1 <= seconds <= 3600:
            raise ValueError("Local gateway duration must fit 1..3600 seconds")
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        failures = 0
        try:
            while loop.time() < deadline:
                session = GatewaySession()
                self.session = session
                try:
                    # No blocking connect/loop-stop on the admission event loop.
                    opening = asyncio.create_task(asyncio.to_thread(session.open))
                    try:
                        await asyncio.shield(opening)
                    except asyncio.CancelledError:
                        # Cancelling an asyncio wait cannot stop its OS thread. Wait
                        # for bounded setup before closing, or it may open after close.
                        await asyncio.gather(opening, return_exceptions=True)
                        raise
                    self.connections += 1
                    while loop.time() < deadline:
                        if session.stopped.is_set() or session.overflow.is_set():
                            raise ConnectionError("Gateway MQTT session interrupted")
                        self.peak_queued = max(self.peak_queued, session.incoming.qsize())
                        try:
                            packet = session.incoming.get_nowait()
                        except queue.Empty:
                            await asyncio.sleep(0.02)
                            continue
                        await self.admission.handle(packet, session.ack)
                        failures = 0
                except OSError, ConnectionError, RedisError, psycopg.Error, BufferFull:
                    self.retries += 1
                    failures += 1
                finally:
                    await asyncio.to_thread(session.close)
                    self.session = None
                if loop.time() < deadline:
                    await asyncio.sleep(
                        min(
                            deadline - loop.time(),
                            random.uniform(0.1, min(60, 2 ** min(failures, 6))),
                        )
                    )
        finally:
            await self.reader.close()
            if self.client is not None:
                await self.client.aclose()
        return {
            "connections": self.connections,
            "retries": self.retries,
            "peak_queued": self.peak_queued,
            "queue_limit": 20,
            **self.admission.counts,
        }
