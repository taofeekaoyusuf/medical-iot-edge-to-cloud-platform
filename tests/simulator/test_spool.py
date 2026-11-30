import json
import os
import subprocess
import sys
from datetime import UTC, datetime

import pytest

from medical_iot.simulator.devices import Device
from medical_iot.simulator.spool import Spool

NOW = datetime(2026, 11, 30, tzinfo=UTC).timestamp()


def wires():
    return Device("PUMP-00001", 42, 1, datetime.fromtimestamp(NOW, UTC)).generate(0, online=False)


def receipt(wire, **changes):
    event = json.loads(wire)
    return json.dumps(
        {
            "schema_version": 1,
            "device_id": event["device_id"],
            "event_id": event["event_id"],
            "result": "committed",
            "committed_at": "2026-11-30T00:00:01Z",
            **changes,
        }
    ).encode()


def test_restart_preserves_payload_and_increments_boot(tmp_path):
    path = tmp_path / "worker"
    with Spool(path, ["PUMP-00001"], 42) as spool:
        assert spool.boots() == {"PUMP-00001": 1}
        assert spool.put(wires()[0], NOW)
        with pytest.raises(RuntimeError, match="already"):
            Spool(path, ["PUMP-00001"], 42)
    with Spool(path, ["PUMP-00001"], 42) as spool:
        assert spool.boots() == {"PUMP-00001": 2}
        assert spool.due("PUMP-00001", NOW)[0]["payload"] == wires()[0]
    with pytest.raises(ValueError, match="configuration"):
        Spool(path, ["PUMP-00002"], 42)


def test_capacity_expiry_and_accounting(tmp_path):
    with Spool(tmp_path / "worker", ["PUMP-00001"], 42, max_events=1) as spool:
        assert spool.put(wires()[0], NOW)
        assert not spool.put(wires()[1], NOW)
        assert spool.stats()["overflow"] == 1
        assert spool.expire(NOW + 86401) == 1
        assert spool.stats()["expired"] == 1
        assert spool.stats()["pending"] == 0
    with Spool(tmp_path / "bytes", ["PUMP-00001"], 42, max_bytes=10) as spool:
        assert not spool.put(wires()[0], NOW)


def test_receipts_require_matching_topic_device_event_and_strict_schema(tmp_path):
    wire = wires()[0]
    topic = "medical/v1/devices/PUMP-00001/receipts"
    with Spool(tmp_path / "worker", ["PUMP-00001"], 42) as spool:
        spool.put(wire, NOW)
        assert not spool.receipt(topic.replace("00001", "00002"), receipt(wire))
        assert not spool.receipt(
            topic, receipt(wire, event_id="00000000-0000-0000-0000-000000000001")
        )
        assert not spool.receipt(topic, receipt(wire, unexpected=True))
        assert not spool.receipt(topic, b'{"schema_version":1,"schema_version":1}')
        assert not spool.receipt(topic, receipt(wire), retained=True)
        assert spool.stats()["pending"] == 1
        assert spool.receipt(topic, receipt(wire))
        assert not spool.receipt(topic, receipt(wire))
        assert spool.stats()["committed"] == 1


def test_puback_retry_and_permanent_rejection(tmp_path):
    wire = wires()[0]
    event = json.loads(wire)
    with Spool(tmp_path / "worker", ["PUMP-00001"], 42) as spool:
        spool.put(wire, NOW)
        spool.attempt(event["event_id"], NOW)
        assert not spool.due("PUMP-00001", NOW + 59)
        assert spool.due("PUMP-00001", NOW + 60)[0]["payload"] == wire
        assert spool.stats()["pending"] == 1
        rejection = json.dumps(
            {
                "schema_version": 1,
                "device_id": event["device_id"],
                "event_id": event["event_id"],
                "result": "rejected",
                "reason_code": "DEVICE_DISABLED",
            }
        ).encode()
        assert spool.receipt("medical/v1/devices/PUMP-00001/receipts", rejection)
        assert spool.stats()["rejected"] == 1


def test_abrupt_process_exit_retains_committed_spool_write(tmp_path):
    path = tmp_path / "crash"
    code = """
import os
from datetime import UTC, datetime
from pathlib import Path
from medical_iot.simulator.devices import Device
from medical_iot.simulator.spool import Spool
s = Spool(Path(os.environ["SPOOL_PATH"]), ["PUMP-00001"], 42)
s.boots()
s.put(Device("PUMP-00001",42,1,datetime(2026,11,30,tzinfo=UTC)).generate(0,online=False)[0],1795996800)
os._exit(17)
"""
    result = subprocess.run(
        [sys.executable, "-c", code], env={**os.environ, "SPOOL_PATH": str(path)}
    )
    assert result.returncode == 17
    with Spool(path, ["PUMP-00001"], 42) as spool:
        assert spool.stats()["pending"] == 1
        assert spool.boots()["PUMP-00001"] == 2
