import asyncio
import json
from datetime import UTC, datetime

import pytest

from medical_iot.simulator.devices import Device
from medical_iot.simulator.runner import Pace, Worker, manifest
from medical_iot.simulator.spool import Spool

NOW = datetime(2026, 11, 30, tzinfo=UTC)


def test_spool_rejects_event_conflict_and_wrong_range(tmp_path):
    wire = Device("PUMP-00001", 42, 1, NOW).generate(0, online=True)[0]
    with Spool(tmp_path / "spool", ["PUMP-00001"], 42) as spool:
        assert spool.put(wire, NOW.timestamp())
        assert spool.put(wire, NOW.timestamp())
        changed = json.loads(wire)
        changed["battery_level"] = 7
        with pytest.raises(ValueError, match="changed content"):
            spool.put(json.dumps(changed).encode(), NOW.timestamp())
        with pytest.raises(ValueError, match="outside"):
            spool.put(Device("PUMP-00002", 42, 1, NOW).generate(0, online=True)[0], NOW.timestamp())


def test_fresh_heartbeat_gets_replay_slot_without_losing_backlog(tmp_path):
    device = Device("PUMP-00001", 42, 1, NOW)
    with Spool(tmp_path / "spool", ["PUMP-00001"], 42) as spool:
        for tick in (0, 120):
            for wire in device.generate(tick, online=True):
                spool.put(wire, NOW.timestamp())
        due = spool.due("PUMP-00001", NOW.timestamp() + 120, limit=2)
        assert json.loads(due[0]["payload"])["data"]["uptime_seconds"] == 120
        assert due[1]["generated"] == NOW.timestamp()
        assert spool.stats()["pending"] == 5


def test_summary_counters_survive_restart(tmp_path):
    path = tmp_path / "worker"
    with Spool(path, ["PUMP-00001"], 42, max_events=1) as spool:
        wires = Device("PUMP-00001", 42, 1, NOW).generate(0, online=True)
        spool.put(wires[0], NOW.timestamp())
        spool.put(wires[1], NOW.timestamp())
        spool.expire(NOW.timestamp() + 86401)
    with Spool(path, ["PUMP-00001"], 42, max_events=1) as spool:
        assert spool.stats()["overflow"] == spool.stats()["expired"] == 1


def test_live_profile_fails_before_boot_without_credentials(tmp_path):
    with Spool(tmp_path / "worker", ["PUMP-00001"], 42) as spool:
        with pytest.raises(ValueError, match="Missing local credential"):
            Worker(spool, tmp_path, tmp_path / "ca.pem", 42)
        assert spool.boots() == {"PUMP-00001": 1}


def test_spool_symlink_rejected(tmp_path):
    target = tmp_path / "target"
    target.mkdir(mode=0o700)
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        Spool(link, ["PUMP-00001"], 42)


def test_limiter_spaces_concurrent_callers():
    async def scenario():
        loop = asyncio.get_running_loop()
        pace = Pace(20)
        times = []

        async def call():
            await pace.wait()
            times.append(loop.time())

        await asyncio.gather(*(call() for _ in range(4)))
        assert all(b - a >= 0.045 for a, b in zip(times, times[1:], strict=False))

    asyncio.run(scenario())


@pytest.mark.parametrize("seconds", [0, -1, 3602])
def test_manifest_rejects_unbounded_duration(seconds):
    with pytest.raises(ValueError):
        manifest(1, 1, seconds, 42, NOW)
