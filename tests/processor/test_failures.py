import asyncio
import json
import subprocess
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from medical_iot.processor.local import postgres_url
from medical_iot.processor.outbox import Outbox
from medical_iot.processor.relay import Relay
from medical_iot.processor.runner import run
from medical_iot.processor.store import CapacityError, Store, reserve
from medical_iot.registry.local import ROOT, database_url
from tests.processor.test_store import record, registered  # noqa: F401

pytestmark = pytest.mark.processor


@pytest.mark.parametrize("offset,reason", [(-172800, "EVENT_TOO_OLD"), (120, "CLOCK_INVALID")])
def test_clock_rejection_is_durable_and_has_no_raw_event(registered, offset, reason):  # noqa: F811
    store = Store(postgres_url())
    item = record(registered)
    body = json.loads(item["payload"])
    body["timestamp"] = (
        (datetime.now(UTC) + timedelta(seconds=offset)).isoformat().replace("+00:00", "Z")
    )
    item["payload"] = json.dumps(body)
    assert store.process(item) == reason
    with store.connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (registered,)
            ).fetchone()["count"]
            == 0
        )
        receipt = conn.execute(
            "SELECT payload FROM telemetry.outbox WHERE device_id=%s", (registered,)
        ).fetchone()["payload"]
        assert receipt["result"] == "rejected" and receipt["reason_code"] == reason


@pytest.mark.parametrize(
    "column,amount",
    [
        ("events", 100000),
        ("payload_bytes", 67108864),
        ("rejections", 10000),
        ("outbox", 200000),
    ],
)
def test_sql_capacity_is_fail_closed_and_rollback_preserves_budget(column, amount):
    store = Store(database_url(owner=True))
    with store.connect() as conn:
        before = conn.execute("SELECT * FROM telemetry.budget").fetchone()
    with pytest.raises(CapacityError):
        with store.connect() as conn:
            conn.execute(f"UPDATE telemetry.budget SET {column}=%s", (amount,))
            reserve(conn, **{("size" if column == "payload_bytes" else column): 1})
    with store.connect() as conn:
        assert conn.execute("SELECT * FROM telemetry.budget").fetchone() == before


def test_relay_crash_after_publish_recovers_same_receipt(registered, monkeypatch):  # noqa: F811
    store = Store(postgres_url())
    store.process(record(registered))
    outbox = Outbox(postgres_url("relay"))
    row = next(r for r in outbox.claim(device_id=registered) if r["kind"] == "receipt")
    published = []

    class Publisher:
        def publish(self, identity, payload):
            published.append(payload)

    relay = Relay(outbox, None, Publisher())
    original = outbox.complete

    def fail(row):
        raise RuntimeError("injected post-publication crash")

    monkeypatch.setattr(outbox, "complete", fail)
    with pytest.raises(RuntimeError, match="injected"):
        asyncio.run(relay.deliver(row))
    with Store(database_url(owner=True)).connect() as conn:
        conn.execute(
            """UPDATE telemetry.outbox SET lease_until=now()-interval '1 second'
            WHERE outbox_id=%s""",
            (row["outbox_id"],),
        )
    monkeypatch.setattr(outbox, "complete", original)
    retry = outbox.claim(device_id=registered)
    assert len(retry) == 1 and retry[0]["outbox_id"] == row["outbox_id"]
    assert asyncio.run(relay.deliver(retry[0]))
    assert len(published) == 2 and published[0] == published[1]


def test_runtime_roles_preserve_immutable_events_and_registry():
    with Store(postgres_url()).connect() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE telemetry.events SET payload='{}' WHERE false")
    with Store(postgres_url("relay")).connect() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM registry.devices LIMIT 1")


def test_consumer_starts_while_redis_is_unavailable():
    def compose(*args):
        subprocess.run(
            ["docker", "compose", "-f", str(ROOT / "tests/gateway/compose.yaml"), *args],
            check=True,
            capture_output=True,
        )

    async def scenario():
        await asyncio.to_thread(compose, "stop", "redis")
        try:
            result = await run("consume", seconds=2)
            assert result["retries"] >= 1
        finally:
            await asyncio.to_thread(compose, "up", "-d", "--wait", "redis")

    asyncio.run(scenario())


def test_postgres_restart_preserves_commit_identity(registered):  # noqa: F811
    store = Store(postgres_url())
    item = record(registered)
    store.process(item)
    with store.connect() as conn:
        before = conn.execute(
            "SELECT * FROM telemetry.event_keys WHERE device_id=%s", (registered,)
        ).fetchone()
    for args in (["restart", "postgres"], ["up", "-d", "--wait", "postgres"]):
        subprocess.run(
            ["docker", "compose", "-f", str(ROOT / "tests/registry/compose.yaml"), *args],
            check=True,
            capture_output=True,
        )
    assert store.process(item) == "committed"
    with store.connect() as conn:
        assert (
            conn.execute(
                "SELECT * FROM telemetry.event_keys WHERE device_id=%s", (registered,)
            ).fetchone()
            == before
        )


def test_unidentifiable_malformed_observation_has_no_receipt():
    from uuid import uuid4

    store = Store(postgres_url())
    value = {"invalid": uuid4().hex}
    with store.connect() as conn:
        before = conn.execute("SELECT rejections,outbox FROM telemetry.budget").fetchone()
    assert store.process(value) == "SCHEMA_INVALID"
    with store.connect() as conn:
        after = conn.execute("SELECT rejections,outbox FROM telemetry.budget").fetchone()
        assert after["rejections"] == before["rejections"] + 1
        assert after["outbox"] == before["outbox"]


def test_storage_sequence_bound_is_permanent_rejection(registered):  # noqa: F811
    store = Store(postgres_url())
    item = record(registered)
    body = json.loads(item["payload"])
    body["sequence"] = 9223372036854775808
    item["payload"] = json.dumps(body)
    assert store.process(item) == "SCHEMA_INVALID"
    with store.connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) FROM telemetry.events WHERE device_id=%s", (registered,)
            ).fetchone()["count"]
            == 0
        )
