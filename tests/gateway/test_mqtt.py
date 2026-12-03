import asyncio
import json
from uuid import uuid4

import pytest

from medical_iot.gateway.admission import Admission
from medical_iot.gateway.local import redis_client
from medical_iot.gateway.mqtt import GatewaySession
from medical_iot.gateway.streams import StreamBuffer
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.devices import Device
from tests.registry.mqtt_probe import Probe
from tests.registry.test_lifecycle import enroll, identity, registry  # noqa: F401

pytestmark = pytest.mark.gateway


async def receive(session):
    import queue

    async with asyncio.timeout(5):
        while True:
            try:
                return session.incoming.get_nowait()
            except queue.Empty:
                await asyncio.sleep(0.02)


def test_real_tls_redelivery_after_enqueue_before_ack(registry, identity, tmp_path):  # noqa: F811
    from datetime import UTC, datetime

    _, cert, key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    payload = Device(identity, 42, 1, datetime.now(UTC)).generate(0, online=True)[0]

    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        gate = Admission(StreamBuffer(client, prefix=prefix))
        first = GatewaySession(clean_start=True)
        second = None
        try:
            await asyncio.to_thread(first.open)
            with Probe(cert, key) as device:
                await asyncio.to_thread(
                    device.publish, f"medical/v1/devices/{identity}/events", payload
                )
            packet = await receive(first)

            def interrupted_ack(packet):
                raise ConnectionError("injected post-enqueue failure")

            with pytest.raises(ConnectionError):
                await gate.handle(packet, interrupted_ack)
            assert await client.xlen(prefix + "ingress:v1") == 1
            await asyncio.to_thread(first.close)
            second = GatewaySession()
            await asyncio.to_thread(second.open)
            replay = await receive(second)
            assert replay.payload == payload
            assert replay.dup
            await gate.handle(replay, second.ack)
            records = await client.xrange(prefix + "ingress:v1")
            assert len(records) == 2
            assert all(
                json.loads(row[1][b"observation"])["payload"] == payload.decode() for row in records
            )
        finally:
            await asyncio.to_thread(first.close)
            if second:
                await asyncio.to_thread(second.close)
            await client.delete(prefix + "ingress:v1", prefix + "ingress:v1:bytes")
            await client.aclose()

    asyncio.run(scenario())


def test_real_status_and_disabled_identity_do_not_enter_event_stream(registry, identity, tmp_path):  # noqa: F811
    from datetime import UTC, datetime

    _, cert, key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    event = json.loads(Device(identity, 42, 1, datetime.now(UTC)).generate(0, online=True)[0])
    status = {
        name: event[name] for name in ("schema_version", "device_id", "boot_id", "boot_sequence")
    }
    status.update(connection_id=event["event_id"], state="online", connected_at=event["timestamp"])

    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        admission = Admission(StreamBuffer(client, prefix=prefix))
        session = GatewaySession(clean_start=True)
        try:
            await asyncio.to_thread(session.open)
            with Probe(cert, key) as device:
                await asyncio.to_thread(
                    device.publish,
                    f"medical/v1/devices/{identity}/status",
                    json.dumps(status).encode(),
                )
                await admission.handle(await receive(session), session.ack)
                assert await client.xlen(prefix + "status:v1") == 1
                # Desired disable is visible before a subsequent broker reconciliation.
                registry.submit(
                    "disable", identity, {"reason": "Synthetic gateway test"}, str(uuid4())
                )
                await asyncio.to_thread(
                    device.publish,
                    f"medical/v1/devices/{identity}/events",
                    json.dumps(event).encode(),
                )
                await admission.handle(await receive(session), session.ack)
                assert await client.xlen(prefix + "ingress:v1") == 0
                assert admission.counts["rejected_DEVICE_DISABLED"] == 1
        finally:
            await asyncio.to_thread(session.close)
            await client.delete(
                *(
                    prefix + key
                    for key in ("ingress:v1", "ingress:v1:bytes", "status:v1", "status:v1:bytes")
                )
            )
            await client.aclose()

    try:
        asyncio.run(scenario())
    finally:
        reconcile(registry)
