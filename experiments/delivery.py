"""Stepped mutual-TLS delivery and exact reconciliation against the test harness."""

import asyncio
import hashlib
import json
import math
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import psycopg

from medical_iot.gateway.runner import Gateway
from medical_iot.health.runner import run as health
from medical_iot.processor.runner import run
from medical_iot.registry.local import database_url, runtime
from medical_iot.registry.pki import Authority, key_bytes, new_csr, write_private
from medical_iot.registry.reconcile import reconcile
from medical_iot.registry.store import Registry
from medical_iot.simulator.devices import Device
from medical_iot.simulator.transport import DeviceClient

OUT = Path("artifacts/stage13")
KEYS = Path(".local/stage13")


def enroll():
    KEYS.mkdir(mode=0o700, exist_ok=True)
    registry = Registry(database_url(), Authority.load(runtime() / "ca"))
    ids = []
    for n in range(30001, 40001):
        name = f"PUMP-{n:05}"
        cert = KEYS / (name + ".pem")
        with registry.connect() as conn:
            row = conn.execute(
                "SELECT status FROM registry.devices WHERE device_id=%s", (name,)
            ).fetchone()
        if not row:
            key, csr = new_csr(name)
            op = registry.submit(
                "register", name, {"label": "Stage 13", "csr": csr.decode()}, str(uuid4())
            )
            write_private(KEYS / (name + ".key"), key_bytes(key))
            write_private(cert, registry.operation(op["operation_id"])["certificate"].encode())
        elif not cert.exists() or row["status"] not in ("pending", "active"):
            continue
        ids.append(name)
        if len(ids) == 50:
            break
    if len(ids) != 50:
        raise RuntimeError("Insufficient test identities")
    reconcile(registry)
    return ids


async def exercise(ids):
    tasks = []
    clients = []
    receipts = {}
    expected = {}
    boot = time.time_ns() // 1000000

    def receipt(topic, payload, *, retained):
        data = json.loads(payload)
        key = (data["device_id"], data["event_id"])
        if not retained and key in expected and topic == f"medical/v1/devices/{key[0]}/receipts":
            receipts[key] = data["result"]

    async def connect(names):
        for name in names:
            client = DeviceClient(
                name,
                runtime() / "broker/ca.pem",
                KEYS / (name + ".pem"),
                KEYS / (name + ".key"),
                on_receipt=receipt,
            )
            clients.append(client)
            await client.connect()
            await asyncio.sleep(0.05)
        if not all(c.connected for c in clients):
            raise RuntimeError("Disconnected during ramp")

    async def close():
        await asyncio.gather(*(client.close() for client in clients))
        clients.clear()

    def start(coro):
        task = asyncio.create_task(coro)
        tasks.append(task)
        return task

    gate = Gateway()
    start(gate.run(1800))
    start(run("relay", 1800))
    start(health("consume", 1800))
    start(health("notify", 1800))
    processor = start(run("consume", 1800))
    try:
        async with asyncio.timeout(60):
            while not (gate.session and gate.session.ready.is_set()):  # noqa: ASYNC110
                await asyncio.sleep(0.1)
        for step, n in enumerate((10, 25, 50, 50)):
            fault = step == 3
            await connect(ids[len(clients) : n])
            reconnect = None
            if fault:
                await close()
                began = time.monotonic()
                await connect(ids)
                reconnect = round(time.monotonic() - began, 3)
                processor.cancel()
                await asyncio.gather(processor, return_exceptions=True)
            start_time = time.monotonic()
            batch = {}
            for client in clients:
                device = Device(client.identity, 42, boot + step, datetime.now(UTC))
                for wire in device.generate(0, online=True)[:2]:
                    key = (client.identity, json.loads(wire)["event_id"])
                    batch[key] = (client, wire)
                    expected[key] = wire
            for index, ((name, _), (client, wire)) in enumerate(batch.items()):
                for _ in range(1 + int(index % 10 == 0)):
                    await client.publish(f"medical/v1/devices/{name}/events", wire)
            if fault:
                await asyncio.sleep(max(0, 60 - (time.monotonic() - start_time)))
                backlog = await gate.client.xlen("ingress:v1")
                if backlog < len(batch):
                    raise RuntimeError("Expected queued observations")
                processor = start(run("consume", 1800))
            drain = time.monotonic()
            async with asyncio.timeout(300 if fault else 120):
                while not batch.keys() <= receipts.keys() or await gate.client.xlen("ingress:v1"):
                    await asyncio.sleep(0.2)
                    for task in tasks:
                        if task.done() and not task.cancelled():
                            task.result()
                            raise RuntimeError("Worker ended early")
            elapsed = time.monotonic() - drain
            with psycopg.connect(database_url(owner=True)) as db:
                rows = db.execute(
                    """SELECT e.device_id,e.event_id,e.payload,
                    extract(epoch FROM k.committed_at-(e.ingress->>'received_at')::timestamptz)
                    FROM telemetry.events e JOIN telemetry.event_keys k USING(device_id,event_id)
                    WHERE e.event_id=ANY(%s::uuid[])""",
                    ([key[1] for key in batch],),
                ).fetchall()
            found = {(d, str(e)): payload for d, e, payload, _ in rows}
            if (
                len(rows) != len(batch)
                or found != {k: json.loads(v[1]) for k, v in batch.items()}
                or any(receipts[k] != "committed" for k in batch)
            ):
                raise RuntimeError("Identity, payload or receipt mismatch")
            latencies = sorted(float(row[3]) for row in rows)
            report = dict(
                clients=n,
                originals=len(batch),
                duplicates=len(batch) // 10,
                committed=len(rows),
                receipt_ids=len(batch.keys() & receipts.keys()),
                reconnect_seconds=reconnect,
                queued_before_resume=backlog if fault else None,
                drain_seconds=round(elapsed, 3),
                total_seconds=round(time.monotonic() - start_time, 3),
                p95_seconds=latencies[math.ceil(0.95 * len(rows)) - 1],
                p99_seconds=latencies[math.ceil(0.99 * len(rows)) - 1],
                id_sha256=hashlib.sha256(json.dumps(sorted(found)).encode()).hexdigest(),
            )
            print(report, flush=True)
            (OUT / f"delivery-{step}.json").write_text(json.dumps(report, indent=2) + "\n")
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await close()


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    asyncio.run(exercise(enroll()))
