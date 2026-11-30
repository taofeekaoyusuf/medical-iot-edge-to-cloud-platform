import asyncio
import json
import queue
from datetime import UTC, datetime

import pytest

from medical_iot.registry.local import runtime
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.devices import Device
from medical_iot.simulator.spool import Spool
from medical_iot.simulator.transport import DeviceClient
from tests.registry.mqtt_probe import Probe
from tests.registry.test_lifecycle import enroll, identity, registry  # noqa: F401

pytestmark = pytest.mark.registry


def test_tls_source_replay_and_receipt_boundary(registry, identity, tmp_path):  # noqa: F811
    _, cert, key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    wire = Device(identity, 42, 1, datetime.now(UTC)).generate(0, online=True)[0]
    event = json.loads(wire)
    topic = f"medical/v1/devices/{identity}/events"
    with Spool(tmp_path / "spool", [identity], 42) as spool:
        spool.put(wire, datetime.now(UTC).timestamp())
        with Probe(runtime() / "gateway.pem", runtime() / "gateway.key") as relay:
            relay.subscribe(topic)

            async def scenario():
                def client():
                    return DeviceClient(
                        identity, runtime() / "broker/ca.pem", cert, key, on_receipt=spool.receipt
                    )

                first = client()
                try:
                    await first.connect()
                    assert first.connected
                    await first.publish(topic, wire)
                    assert spool.stats()["pending"] == 1  # PUBACK cannot retire data.
                finally:
                    await first.close()
                assert relay.messages.get(timeout=2).payload == wire
                second = client()
                try:
                    await second.connect()
                    await second.publish(
                        topic, spool.due(identity, datetime.now(UTC).timestamp())[0]["payload"]
                    )
                    assert relay.messages.get(timeout=2).payload == wire
                    payload = json.dumps(
                        {
                            "schema_version": 1,
                            "device_id": identity,
                            "event_id": event["event_id"],
                            "result": "committed",
                            "committed_at": event["timestamp"],
                        }
                    ).encode()
                    # Blocking probe work must not stall the async device network loop.
                    await asyncio.to_thread(
                        relay.publish, f"medical/v1/devices/{identity}/receipts", payload
                    )
                    async with asyncio.timeout(3):
                        while spool.stats()["pending"]:  # noqa: ASYNC110 - external database condition
                            await asyncio.sleep(0.01)
                    assert spool.stats()["committed"] == 1
                finally:
                    await second.close()

            asyncio.run(scenario())
            with pytest.raises(queue.Empty):
                relay.messages.get(timeout=0.1)


def test_receipt_storage_failure_is_exposed_to_worker(registry, identity, tmp_path):  # noqa: F811
    from medical_iot.simulator.runner import Worker

    enroll(registry, identity, tmp_path)
    reconcile(registry)
    with Spool(tmp_path / "broken", [identity], 42) as spool:

        def fail_storage(*args, **kwargs):
            raise RuntimeError("injected storage failure")

        spool.receipt = fail_storage
        with Probe(runtime() / "gateway.pem", runtime() / "gateway.key") as relay:

            async def scenario():
                async def send():
                    await asyncio.sleep(0.5)
                    await asyncio.to_thread(
                        relay.publish, f"medical/v1/devices/{identity}/receipts", b"{}"
                    )

                sender = asyncio.create_task(send())
                try:
                    with pytest.raises(ExceptionGroup, match="TaskGroup"):
                        await Worker(spool, tmp_path, runtime() / "broker/ca.pem", 42).run(
                            seconds=2
                        )
                    assert spool.stats()["pending"] >= 3
                finally:
                    await sender

            asyncio.run(scenario())
