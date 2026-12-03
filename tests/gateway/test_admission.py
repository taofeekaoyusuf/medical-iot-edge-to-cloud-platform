import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from medical_iot.gateway.admission import Admission
from medical_iot.gateway.streams import BufferFull
from medical_iot.simulator.devices import Device


def packet():
    now = datetime.now(UTC)
    return SimpleNamespace(
        topic="medical/v1/devices/PUMP-00001/events",
        payload=Device("PUMP-00001", 42, 1, now).generate(0, online=True)[0],
        received=now,
        qos=1,
        retain=False,
        mid=1,
    )


def test_ack_only_follows_successful_append_and_no_receipt_is_issued():
    async def scenario():
        actions = []

        async def active(identity):
            return True

        class Buffer:
            async def append(self, stream, record):
                actions.append("enqueued")

        gate = Admission(Buffer(), active)
        await gate.handle(packet(), lambda p: actions.append("acked"))
        assert actions == ["enqueued", "acked"]
        assert gate.counts["enqueued"] == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [BufferFull("full"), ConnectionError("outage")])
def test_failure_before_append_withholds_ack(failure):
    async def scenario():
        async def active(identity):
            return True

        class Buffer:
            async def append(self, stream, record):
                raise failure

        acknowledged = []
        with pytest.raises(type(failure)):
            await Admission(Buffer(), active).handle(packet(), acknowledged.append)
        assert not acknowledged

    asyncio.run(scenario())


def test_disabled_and_malformed_are_rejected_without_append():
    async def scenario():
        async def inactive(identity):
            return False

        class Buffer:
            async def append(self, *args):
                pytest.fail("Rejected traffic reached Redis")

        gate = Admission(Buffer(), inactive)
        acknowledged = []
        await gate.handle(packet(), acknowledged.append)
        bad = packet()
        bad.payload = b"{}"
        await gate.handle(bad, acknowledged.append)
        retained = packet()
        retained.retain = True
        await gate.handle(retained, acknowledged.append)
        assert len(acknowledged) == 3
        assert gate.counts["rejected_DEVICE_DISABLED"] == 1
        assert gate.counts["rejected_SCHEMA_INVALID"] == 1
        assert gate.counts["rejected_RETAINED_EVENT"] == 1

    asyncio.run(scenario())


def test_failure_after_enqueue_leaves_replay_duplicate_for_future_processor():
    async def scenario():
        stored = []

        async def active(identity):
            return True

        class Buffer:
            async def append(self, stream, record):
                stored.append(record)

        gate = Admission(Buffer(), active)
        p = packet()

        def lost_ack(packet):
            raise ConnectionError("disconnect after append")

        with pytest.raises(ConnectionError):
            await gate.handle(p, lost_ack)
        await gate.handle(p, lambda _: None)
        assert len(stored) == 2
        assert stored[0]["payload"] == stored[1]["payload"]

    asyncio.run(scenario())
