"""Paced local workers and streaming deterministic manifests; no fleet-scale socket claim."""

import asyncio
import hashlib
import random
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from medical_iot.simulator.devices import Device, identities
from medical_iot.simulator.spool import Spool
from medical_iot.simulator.transport import DeviceClient


def manifest(first: int, count: int, seconds: int, seed: int, start: datetime) -> dict:
    if not 1 <= seconds <= 3601:
        raise ValueError("Manifest duration must fit 1..3601 seconds")
    digest, events = hashlib.sha256(), 0
    # Stream one device at a time: no 50,000-object fleet or full manifest in memory.
    for identity in identities(first, count):
        device = Device(identity, seed, 1, start)
        for tick in range(seconds):
            for payload in device.generate(tick, online=False):
                digest.update(payload + b"\n")
                events += 1
    return {
        "identities": count,
        "events": events,
        "sha256": digest.hexdigest(),
        "connected_clients": 0,
        "seed": seed,
        "seconds": seconds,
        "start": start.isoformat(),
    }


class Pace:
    """One shared limiter per worker; cancelled waits do not create publication bursts."""

    def __init__(self, rate: int):
        self.interval = 1 / rate
        self.next = 0.0
        self.lock = asyncio.Lock()

    async def wait(self):
        async with self.lock:
            loop = asyncio.get_running_loop()
            await asyncio.sleep(max(0, self.next - loop.time()))
            self.next = loop.time() + self.interval


class Worker:
    def __init__(self, spool: Spool, credentials: Path, ca: Path, seed: int):
        if len(spool.devices) > 50:
            raise ValueError("Local TLS worker is capped at 50 identities; not a capacity result")
        # Fail before allocating a boot or opening any socket if credentials are missing.
        for identity in spool.devices:
            for suffix in (".pem", ".key"):
                path = credentials / (identity + suffix)
                if not path.is_file():
                    raise ValueError(f"Missing local credential for {identity}")
                if suffix == ".key" and path.stat().st_mode & 0o077:
                    raise ValueError("Device private keys must be mode 0600")
        if not ca.is_file():
            raise ValueError("CA file missing")
        self.spool, self.credentials, self.ca, self.seed = spool, credentials, ca, seed
        self.clients = {}
        self.connections, self.errors, self.peak = 0, 0, 0
        self.connect_pace, self.publish_pace = Pace(5), Pace(20)
        self.offline = False

    def connected(self) -> int:
        return sum(client.connected for client in self.clients.values())

    async def connection(self, device: Device):
        rng = random.Random(f"{self.seed}/{device.identity}")
        failures = 0
        while True:
            client = None
            try:
                if self.offline:
                    await asyncio.sleep(0.1)
                    continue
                await self.connect_pace.wait()
                if self.offline:
                    continue
                status = {
                    "schema_version": 1,
                    "device_id": device.identity,
                    "boot_id": device.boot_id,
                    "boot_sequence": device.boot,
                    "connection_id": str(uuid4()),
                    "connected_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                }
                client = DeviceClient(
                    device.identity,
                    self.ca,
                    self.credentials / (device.identity + ".pem"),
                    self.credentials / (device.identity + ".key"),
                    on_receipt=self.spool.receipt,
                    status=status,
                )
                self.clients[device.identity] = client
                await client.connect()
                self.connections += 1
                self.peak = max(self.peak, self.connected())
                failures = 0
                while client.connected and not self.offline:
                    for row in self.spool.due(device.identity, time.time()):
                        await self.publish_pace.wait()
                        if self.offline or not client.connected:
                            break
                        # Record before the network write. Crash/timeout retains the original
                        # bytes, with at most 60 seconds before a later retry is eligible.
                        self.spool.attempt(row["id"], time.time())
                        await client.publish(
                            f"medical/v1/devices/{device.identity}/events", row["payload"]
                        )
                    await asyncio.sleep(0.1)
                if client.failure is not None:
                    raise RuntimeError("Receipt storage failed") from client.failure
            except OSError, ConnectionError, TimeoutError:
                self.errors += 1
                failures += 1
            finally:
                if client is not None:
                    await client.close()
                self.clients.pop(device.identity, None)
            # Full jitter, capped at 60 seconds; fresh client discards volatile Paho queues.
            await asyncio.sleep(rng.uniform(0, min(60, 2 ** min(failures, 6))))

    async def run(self, *, seconds: int, outage_at: int = 0, outage_seconds: int = 0) -> dict:
        if not 1 <= seconds <= 3600 or outage_at < 0 or outage_seconds < 0:
            raise ValueError("Runtime must fit 1..3600 seconds; outage offsets must be nonnegative")
        baseline_threads = threading.active_count()
        boots = self.spool.boots()
        start = datetime.now(UTC)
        devices = [
            Device(identity, self.seed, boots[identity], start) for identity in self.spool.devices
        ]
        peak_threads = baseline_threads
        loop = asyncio.get_running_loop()
        began = loop.time()
        # TaskGroup propagates unexpected storage/programming failures instead of silently
        # leaving an apparently healthy generator with dead connection tasks.
        async with asyncio.TaskGroup() as group:
            tasks = [group.create_task(self.connection(device)) for device in devices]
            try:
                for tick in range(seconds):
                    await asyncio.sleep(max(0, began + tick - loop.time()))
                    self.offline = outage_at <= tick < outage_at + outage_seconds
                    self.spool.expire(time.time())
                    for device in devices:
                        client = self.clients.get(device.identity)
                        online = bool(client and client.connected and not self.offline)
                        for wire in device.generate(tick, online=online):
                            self.spool.put(wire, time.time())
                    peak_threads = max(peak_threads, threading.active_count())
                await asyncio.sleep(max(0, began + seconds - loop.time()))
            finally:
                for task in tasks:
                    task.cancel()
        return {
            "identities": len(devices),
            "connected_clients": self.connected(),
            "peak_connected_clients": self.peak,
            "successful_connections": self.connections,
            "connection_errors": self.errors,
            "threads_added": peak_threads - baseline_threads,
            "elapsed_seconds": round(loop.time() - began, 3),
            **self.spool.stats(),
        }
