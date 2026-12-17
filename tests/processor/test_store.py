import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from medical_iot.gateway.validation import observation
from medical_iot.processor.local import postgres_url
from medical_iot.processor.store import Store
from medical_iot.registry.local import database_url
from medical_iot.registry.pki import new_csr
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.devices import Device
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.processor


@pytest.fixture
def registered(registry, identity):  # noqa: F811
    _, csr = new_csr(identity)
    registry.submit(
        "register", identity, {"label": "Processor test", "csr": csr.decode()}, str(uuid4())
    )
    reconcile(registry)
    return identity


def record(device):
    now = datetime.now(UTC)
    wire = Device(device, 42, 1, now).generate(0, online=True)[0]
    return observation(f"medical/v1/devices/{device}/events", wire, now)[1]


def test_atomic_commit_and_concurrent_duplicate(registered):
    store = Store(database_url(owner=True))
    item = record(registered)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(store.process, [item, item]))
    assert results == ["committed", "committed"]
    with store.connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (registered,)
            ).fetchone()["count"]
            == 1
        )
        rows = conn.execute(
            "SELECT kind,payload FROM telemetry.outbox WHERE device_id=%s", (registered,)
        ).fetchall()
        assert {r["kind"] for r in rows} == {"receipt", "domain"}
        assert next(r["payload"] for r in rows if r["kind"] == "receipt")["result"] == "committed"


def test_first_payload_wins_conflict_quarantined(registered):
    store = Store(database_url(owner=True))
    item = record(registered)
    store.process(item)
    changed = json.loads(item["payload"])
    changed["battery_level"] = 1
    assert store.process({**item, "payload": json.dumps(changed)}) == "EVENT_CONFLICT"
    with store.connect() as conn:
        original = conn.execute(
            "SELECT payload FROM telemetry.events WHERE device_id=%s", (registered,)
        ).fetchone()["payload"]
        assert original["battery_level"] == 100
        assert (
            conn.execute(
                "SELECT count(*) FROM telemetry.quarantine WHERE device_id=%s", (registered,)
            ).fetchone()["count"]
            == 1
        )


def test_new_event_cannot_reuse_boot_or_sequence(registered):
    store = Store(database_url(owner=True))
    item = record(registered)
    store.process(item)
    changed = json.loads(item["payload"])
    changed["event_id"] = str(uuid4())
    assert store.process({**item, "payload": json.dumps(changed)}) == "EVENT_CONFLICT"
    changed["sequence"] = 2
    changed["boot_id"] = str(uuid4())
    assert store.process({**item, "payload": json.dumps(changed)}) == "EVENT_CONFLICT"


def test_transaction_failure_leaves_no_partial_identity(registered, monkeypatch):
    store = Store(database_url(owner=True))
    item = record(registered)

    def fail(*args, **kwargs):
        raise RuntimeError("injected before commit")

    monkeypatch.setattr("medical_iot.processor.store.intent", fail)
    with pytest.raises(RuntimeError, match="injected"):
        store.process(item)
    with store.connect() as conn:
        for table in ("events", "event_keys", "boots", "sequences", "outbox"):
            # Fixed test-owned identifiers; no caller input is interpolated.
            assert (
                conn.execute(
                    f"SELECT count(*) FROM telemetry.{table} WHERE device_id=%s", (registered,)
                ).fetchone()["count"]
                == 0
            )


def test_later_success_updates_receipt_intent(registry, identity):  # noqa: F811
    store = Store(database_url(owner=True))
    _, csr = new_csr(identity)
    registry.submit(
        "register", identity, {"label": "Pending test", "csr": csr.decode()}, str(uuid4())
    )
    item = record(identity)
    assert store.process(item) == "DEVICE_DISABLED"
    reconcile(registry)
    assert store.process(item) == "committed"
    with store.connect() as conn:
        receipt = conn.execute(
            """SELECT payload FROM telemetry.outbox
            WHERE device_id=%s AND kind='receipt'""",
            (identity,),
        ).fetchone()["payload"]
        assert receipt["result"] == "committed"


def test_committed_duplicate_keeps_original_outcome_after_disable(registered, registry):  # noqa: F811
    store = Store(postgres_url())
    item = record(registered)
    assert store.process(item) == "committed"
    registry.submit("disable", registered, {"reason": "Synthetic receipt recovery"}, str(uuid4()))
    try:
        assert store.process(item) == "committed"
        changed = json.loads(item["payload"])
        changed["event_id"] = str(uuid4())
        assert store.process({**item, "payload": json.dumps(changed)}) == "DEVICE_DISABLED"
    finally:
        reconcile(registry)


def test_worker_session_rolls_back_and_reopens():
    store = Store(postgres_url(), reuse=True)
    try:
        with pytest.raises(ValueError), store.connect() as first:
            first.execute("SET application_name = 'rollback_probe'")
            raise ValueError("abort")
        with store.connect() as second:
            assert first is second
            assert second.execute("SHOW application_name").fetchone()["application_name"] != (
                "rollback_probe"
            )
        second.close()
        with store.connect() as third:
            assert third is not second
            third.execute("SELECT 1")
    finally:
        store.close()
    assert third.closed


def test_reused_reader_sees_disable(registered, registry):  # noqa: F811
    import asyncio

    from medical_iot.gateway.admission import RegistryReader

    async def verify():
        reader = RegistryReader()
        try:
            assert await reader(registered)
            session = reader.connection
            registry.submit("disable", registered, {"reason": "Reader test"}, str(uuid4()))
            assert not await reader(registered)
            assert reader.connection is session
        finally:
            await reader.close()
        assert session.closed

    asyncio.run(verify())
    reconcile(registry)
