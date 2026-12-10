from datetime import UTC, datetime, timedelta
from uuid import uuid4

from medical_iot.health.rules import apply_event, apply_status, expire, initial

NOW = datetime(2026, 12, 10, tzinfo=UTC)


def event(sequence=1, battery=100, **extra):
    return dict(
        device_id="PUMP-00001",
        boot_sequence=1,
        boot_id="boot",
        sequence=sequence,
        timestamp=NOW.isoformat(),
        event_type="heartbeat",
        battery_level=battery,
        data={},
        **extra,
    )


def test_order_and_battery_hysteresis():
    state = apply_event(initial(NOW), event(battery=19), NOW, NOW)
    assert state["battery_low"] and state["online"]
    state = apply_event(state, event(2, 22), NOW, NOW)
    assert state["battery_low"]
    state = apply_event(state, event(3, 25), NOW, NOW)
    assert not state["battery_low"]
    assert apply_event(state, event(1, 1), NOW, NOW) == state


def test_old_heartbeat_and_queue_delay_do_not_prove_liveness():
    state = apply_event(
        initial(NOW), event(), NOW + timedelta(seconds=91), NOW + timedelta(seconds=91)
    )
    assert not state["online"]
    state = apply_event(initial(NOW), event(), NOW, NOW + timedelta(seconds=91))
    assert not state["online"]


def test_expiry_boundary_and_recovery():
    state = apply_event(initial(NOW), event(), NOW, NOW)
    assert expire(state, NOW + timedelta(seconds=89))["online"]
    assert not expire(state, NOW + timedelta(seconds=90))["online"]
    later = NOW + timedelta(seconds=91)
    recovery = event(2)
    recovery["timestamp"] = later.isoformat()
    assert apply_event(expire(state, later), recovery, later, later)["online"]


def test_stale_will_and_online_hint_never_change_liveness():
    state = apply_event(initial(NOW), event(), NOW, NOW)
    first = dict(
        boot_sequence=1,
        boot_id="boot",
        connection_id=str(uuid4()),
        state="online",
        connected_at=NOW.isoformat(),
    )
    state = apply_status(state, first)
    newer = dict(
        first, connection_id=str(uuid4()), connected_at=(NOW + timedelta(seconds=1)).isoformat()
    )
    state = apply_status(state, newer)
    assert apply_status(state, dict(first, state="offline")) == state
    offline = apply_status(state, dict(newer, state="offline"))
    assert offline["online"] and offline["connection_state"] == "offline"
    assert apply_status(offline, newer) == offline


def test_diagnostic_recovery_is_explicit():
    item = event()
    item.update(
        event_type="diagnostic", data={"code": "SENSOR_TEST_FAILED", "severity": "critical"}
    )
    state = apply_event(initial(NOW), item, NOW, NOW)
    assert state["faults"] == ["SENSOR_TEST_FAILED"]
    item.update(sequence=2, data={"code": "SELF_TEST_OK", "severity": "info"})
    assert apply_event(state, item, NOW, NOW)["faults"] == []


def test_status_timestamp_precision_does_not_reverse_order():
    state = initial(NOW)
    status = dict(
        boot_sequence=1,
        boot_id="boot",
        connection_id=str(uuid4()),
        state="online",
        connected_at="2026-12-10T00:00:00Z",
    )
    state = apply_status(state, status)
    newer = dict(status, connection_id=str(uuid4()), connected_at="2026-12-10T00:00:00.100Z")
    state = apply_status(state, newer)
    assert state["connection"][2] == newer["connection_id"]
    assert apply_status(state, status) == state


def test_stale_recovery_and_new_boot_order():
    state = apply_event(initial(NOW), event(2, 10), NOW, NOW)
    assert apply_event(state, event(1, 100), NOW, NOW)["battery_low"]
    newer = event(1, 100)
    newer.update(boot_sequence=2, boot_id="new-boot")
    state = apply_event(state, newer, NOW, NOW)
    assert not state["battery_low"]
    assert apply_event(state, event(99, 1), NOW, NOW) == state
