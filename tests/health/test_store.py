import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest

from medical_iot.health.store import Store
from medical_iot.processor.store import Store as Telemetry
from medical_iot.registry.local import database_url
from tests.processor.test_store import record, registered  # noqa: F401
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.processor


def commit(device, sequence=1, battery=10):
    item = record(device)
    payload = json.loads(item["payload"])
    payload.update(
        sequence=sequence,
        battery_level=battery,
        event_id=str(uuid4()),
        boot_id=str(uuid5(NAMESPACE_URL, device)),
    )
    item["payload"] = json.dumps(payload)
    assert Telemetry(database_url(owner=True)).process(item) == "committed"
    return dict(device_id=device, event_id=payload["event_id"]), datetime.fromisoformat(
        item["received_at"]
    )


def test_duplicate_health_and_concurrent_expiry(registered):  # noqa: F811
    store = Store(database_url(owner=True))
    item, now = commit(registered)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(store.process, [item, item]))
    with store.connect() as conn:
        row = conn.execute(
            "SELECT * FROM health.device_state WHERE device_id=%s", (registered,)
        ).fetchone()
        assert row["version"] == 1 and row["state"]["battery_low"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: store.sweep(now=now + timedelta(seconds=100)), range(2)))
    while store.sweep(now=now + timedelta(seconds=100)) == 100:
        pass
    with store.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM health.outbox WHERE device_id=%s ORDER BY version", (registered,)
        ).fetchall()
        assert len(rows) == 2
        assert rows[-1]["conditions"] == ["BATTERY_LOW", "OFFLINE"]


def test_health_transaction_rolls_back(registered, monkeypatch):  # noqa: F811
    store = Store(database_url(owner=True))
    item, now = commit(registered)
    original = store.save

    def fail(*args):
        original(*args)
        raise RuntimeError("injected")

    monkeypatch.setattr(store, "save", fail)
    with pytest.raises(RuntimeError):
        store.process(item)
    with store.connect() as conn:
        assert (
            conn.execute(
                "SELECT 1 FROM health.device_state WHERE device_id=%s", (registered,)
            ).fetchone()
            is None
        )
        assert (
            conn.execute("SELECT 1 FROM health.outbox WHERE device_id=%s", (registered,)).fetchone()
            is None
        )


def test_uncommitted_event_cannot_change_health(registered):  # noqa: F811
    store = Store(database_url(owner=True))
    with pytest.raises(ValueError, match="Uncommitted"):
        store.process(dict(device_id=registered, event_id=str(uuid4())), now=datetime.now(UTC))
