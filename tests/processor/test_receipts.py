import asyncio
import json
from datetime import UTC, datetime

import pytest

from medical_iot.gateway.validation import observation
from medical_iot.processor.local import postgres_url, redis_client
from medical_iot.processor.outbox import Outbox
from medical_iot.processor.relay import ReceiptPublisher, Relay
from medical_iot.processor.store import Store
from medical_iot.registry.local import runtime
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.devices import Device
from medical_iot.simulator.spool import Spool
from medical_iot.simulator.transport import DeviceClient
from tests.registry.test_lifecycle import enroll

pytestmark = pytest.mark.processor


def test_commit_receipt_clears_source_and_lost_receipt_is_regenerated(registry, identity, tmp_path):
    _, cert, key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    now = datetime.now(UTC)
    wire = Device(identity, 42, 1, now).generate(0, online=True)[0]
    item = observation(f"medical/v1/devices/{identity}/events", wire, now)[1]
    store = Store(postgres_url())
    outbox = Outbox(postgres_url("relay"))
    with Spool(tmp_path / "spool", [identity], 42) as spool:
        spool.put(wire, now.timestamp())
        store.process(item)

        async def scenario():
            client = redis_client("relay")
            publisher = ReceiptPublisher()
            delivered = asyncio.Event()

            def receipt(topic, payload, **kwargs):
                if spool.receipt(topic, payload, **kwargs):
                    delivered.set()

            device = DeviceClient(
                identity, runtime() / "broker/ca.pem", cert, key, on_receipt=receipt
            )
            try:
                await asyncio.to_thread(publisher.open)
                relay = Relay(outbox, client, publisher)
                # No device subscription exists yet: the first receipt may be lost.
                while await relay.once(device_id=identity):
                    pass
                assert spool.stats()["pending"] == 1
                await device.connect()
                await asyncio.to_thread(store.process, item)
                assert await relay.once(device_id=identity)
                await asyncio.wait_for(delivered.wait(), 5)
                assert spool.stats()["pending"] == 0
                assert spool.stats()["committed"] == 1
                with store.connect() as conn:
                    assert (
                        conn.execute(
                            "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (identity,)
                        ).fetchone()["count"]
                        == 1
                    )
                    saved = conn.execute(
                        "SELECT payload FROM telemetry.events WHERE device_id=%s", (identity,)
                    ).fetchone()["payload"]
                    assert saved == json.loads(wire)
            finally:
                await device.close()
                await asyncio.to_thread(publisher.close)
                await client.aclose()

        asyncio.run(scenario())
