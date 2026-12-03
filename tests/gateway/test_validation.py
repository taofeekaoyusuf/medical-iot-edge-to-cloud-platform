import json
from datetime import UTC, datetime, timedelta

import pytest

from medical_iot.contracts.events import EventValidationError
from medical_iot.gateway.validation import observation
from medical_iot.simulator.devices import Device

NOW = datetime(2026, 12, 3, tzinfo=UTC)
TOPIC = "medical/v1/devices/PUMP-00001/events"


def wire():
    return Device("PUMP-00001", 42, 1, NOW).generate(0, online=True)[0]


def test_ingress_has_server_owned_metadata():
    stream, record = observation(TOPIC, wire(), NOW)
    assert stream == "ingress:v1"
    assert record["authenticated_device_id"] == "PUMP-00001"
    assert record["received_at"] == "2026-12-03T00:00:00Z"
    assert record["payload"] == wire().decode()
    assert record["topic"] == TOPIC
    assert record["ingress_id"] != observation(TOPIC, wire(), NOW)[1]["ingress_id"]


@pytest.mark.parametrize(
    "topic,payload,received",
    [
        (TOPIC.replace("00001", "00002"), wire(), NOW),
        (TOPIC + "/extra", wire(), NOW),
        (TOPIC, b"{}", NOW),
        (TOPIC, wire(), NOW + timedelta(days=2)),
        (TOPIC, wire(), NOW - timedelta(seconds=31)),
        (TOPIC, b"x" * 8193, NOW),
    ],
)
def test_invalid_ingress_rejected(topic, payload, received):
    with pytest.raises(EventValidationError):
        observation(topic, payload, received)


def test_status_is_separate_and_strict():
    event = json.loads(wire())
    status = {k: event[k] for k in ("schema_version", "device_id", "boot_id", "boot_sequence")}
    status.update(connection_id=event["event_id"], state="offline", connected_at=event["timestamp"])
    stream, _ = observation(TOPIC.replace("events", "status"), json.dumps(status).encode(), NOW)
    assert stream == "status:v1"
    with pytest.raises(EventValidationError):
        observation(
            TOPIC.replace("events", "status"), json.dumps({**status, "extra": 1}).encode(), NOW
        )
