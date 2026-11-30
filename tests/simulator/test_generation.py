from datetime import UTC, datetime

import pytest

from medical_iot.contracts.events import validate_event
from medical_iot.simulator.devices import Device, identities

START = datetime(2026, 11, 30, tzinfo=UTC)


def test_unique_full_fleet_and_shards():
    full = identities(1, 50000)
    assert len(set(full)) == 50000
    assert identities(1, 25000) + identities(25001, 25000) == full
    for first, count in [(0, 1), (50000, 2), (1, 0), (True, 2)]:
        with pytest.raises(ValueError):
            identities(first, count)


def test_seeded_manifest_is_reproducible_and_valid():
    def manifest(seed):
        device = Device("PUMP-00001", seed, 1, START)
        return [wire for tick in range(3601) for wire in device.generate(tick, online=True)]

    first = manifest(42)
    assert first == manifest(42)
    assert first != manifest(43)
    events = [validate_event(w) for w in first]
    assert {e.event_type for e in events} == {"heartbeat", "operational", "diagnostic", "firmware"}
    assert len({e.event_id for e in events}) == len(events)
    assert [e.sequence for e in events] == list(range(1, len(events) + 1))
    assert sum(e.event_type == "heartbeat" for e in events) == 121


def test_boots_and_offline_observations_are_distinct():
    a = Device("PUMP-00001", 7, 1, START)
    b = Device("PUMP-00001", 7, 2, START)
    one = validate_event(a.generate(0, online=False)[0])
    two = validate_event(b.generate(0, online=True)[0])
    assert one.boot_id != two.boot_id and one.event_id != two.event_id
    assert one.connectivity == "offline"
    with pytest.raises(ValueError):
        a.generate(0, online=True)
