import asyncio

import pytest

from medical_iot.gateway.runner import Gateway
from medical_iot.processor.local import postgres_url
from medical_iot.processor.runner import run
from medical_iot.processor.store import Store
from medical_iot.registry.local import runtime
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.runner import Worker
from medical_iot.simulator.spool import Spool
from tests.registry.test_lifecycle import enroll

pytestmark = pytest.mark.processor


def test_local_source_gateway_database_receipt_pipeline(registry, identity, tmp_path):
    enroll(registry, identity, tmp_path)
    reconcile(registry)
    with Spool(tmp_path / "pipeline", [identity], 42) as spool:

        async def scenario():
            gate = Gateway()
            gateway = asyncio.create_task(gate.run(seconds=15))
            consumer = asyncio.create_task(run("consume", seconds=15))
            relay = asyncio.create_task(run("relay", seconds=15))
            try:
                async with asyncio.timeout(5):
                    while not (gate.session and gate.session.ready.is_set()):  # noqa: ASYNC110
                        await asyncio.sleep(0.02)
                result = await Worker(spool, tmp_path, runtime() / "broker/ca.pem", 42).run(
                    seconds=12
                )
                assert result["committed"] >= 4
                assert result["pending"] == 0
                assert result["rejected"] == 0
                return result
            finally:
                for task in (gateway, consumer, relay):
                    task.cancel()
                await asyncio.gather(gateway, consumer, relay, return_exceptions=True)

        asyncio.run(scenario())
        with Store(postgres_url()).connect() as conn:
            assert (
                conn.execute(
                    "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (identity,)
                ).fetchone()["count"]
                == 4
            )
