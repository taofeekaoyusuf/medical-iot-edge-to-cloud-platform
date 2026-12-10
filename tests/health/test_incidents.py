from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from medical_iot.health.incidents import Incidents
from medical_iot.health.store import Store
from medical_iot.registry.local import database_url
from tests.health.test_store import commit
from tests.processor.test_store import registered  # noqa: F401
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.processor


def test_duplicate_consumers_ack_and_resolution(registered):  # noqa: F811
    health = Store(database_url(owner=True))
    notifications = Incidents(database_url(owner=True))
    item, now = commit(registered)
    health.process(item, now=now)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: notifications.once(device_id=registered), range(2)))
    rows = notifications.list(registered)
    assert len(rows) == 1 and rows[0]["rule"] == "BATTERY_LOW"
    incident = str(rows[0]["incident_id"])
    assert notifications.acknowledge(incident, "local-operator")
    assert not notifications.acknowledge(incident, "local-operator")
    assert notifications.list(registered)[0]["resolved_at"] is None
    # Recover through a newer authoritative event from the same deterministic boot.
    item, received = commit(registered, sequence=2, battery=25)
    health.process(item, now=received)
    assert notifications.once(device_id=registered)
    assert notifications.list(registered)[0]["resolved_at"] is not None
    assert not notifications.once(device_id=registered)
    with notifications.connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) AS n FROM notifications.audit WHERE incident_id=%s", (incident,)
            ).fetchone()["n"]
            == 3
        )


def test_incident_transaction_failure_retries(registered, monkeypatch):  # noqa: F811
    item, now = commit(registered)
    Store(database_url(owner=True)).process(item, now=now)
    notifications = Incidents(database_url(owner=True))
    original = notifications.audit

    def fail(*args):
        original(*args)
        raise RuntimeError("injected")

    monkeypatch.setattr(notifications, "audit", fail)
    with pytest.raises(RuntimeError):
        notifications.once(device_id=registered)
    assert notifications.list(registered) == []
    monkeypatch.setattr(notifications, "audit", original)
    assert notifications.once(device_id=registered)


def test_ordered_open_then_timeout_is_not_duplicated(registered):  # noqa: F811
    item, now = commit(registered)
    health = Store(database_url(owner=True))
    health.process(item, now=now)
    while health.sweep(now=now + timedelta(seconds=100)) == 100:
        pass
    notifications = Incidents(database_url(owner=True))
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: notifications.once(device_id=registered), range(4)))
    while notifications.once(device_id=registered):
        pass
    assert {row["rule"] for row in notifications.list(registered)} == {"BATTERY_LOW", "OFFLINE"}


def test_recurrence_creates_new_incident_after_resolution(registered):  # noqa: F811
    health = Store(database_url(owner=True))
    notifications = Incidents(database_url(owner=True))
    for sequence, battery in enumerate((10, 25, 10), start=1):
        item, now = commit(registered, sequence=sequence, battery=battery)
        health.process(item, now=now)
        assert notifications.once(device_id=registered)
    rows = notifications.list(registered)
    assert len(rows) == 2
    assert sum(row["resolved_at"] is None for row in rows) == 1
