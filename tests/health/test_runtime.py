import asyncio
import json
from datetime import timedelta
from uuid import uuid4

import psycopg
import pytest
from redis.exceptions import ResponseError

from medical_iot.gateway.local import redis_client as admin_redis
from medical_iot.gateway.streams import StreamBuffer
from medical_iot.gateway.validation import observation
from medical_iot.health.incidents import Incidents
from medical_iot.health.local import postgres_url, redis_client
from medical_iot.health.runner import run
from medical_iot.health.store import Store
from medical_iot.processor.consumer import Consumer
from medical_iot.registry.local import database_url
from tests.health.test_store import commit
from tests.processor.test_store import registered  # noqa: F401
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.processor


def test_runtime_streams_to_incidents_and_cleanup(registered):  # noqa: F811
    item, now = commit(registered)
    status = dict(
        schema_version=1,
        device_id=registered,
        boot_id=str(uuid4()),
        boot_sequence=1,
        connection_id=str(uuid4()),
        state="online",
        connected_at=now.isoformat().replace("+00:00", "Z"),
    )
    hint = observation(f"medical/v1/devices/{registered}/status", json.dumps(status).encode(), now)[
        1
    ]

    async def scenario():
        client = admin_redis(admin=True)
        try:
            domain_id = await StreamBuffer(client).append("domain:v1", item)
            status_id = await StreamBuffer(client).append("status:v1", hint)
            # Shared local volumes retain earlier test traffic; wait for our own IDs.
            for _ in range(10):
                result = await run("consume", 3)
                assert result["retries"] == 0 and result["invalid"] == 0
                if not await client.xrange(
                    "domain:v1", domain_id, domain_id
                ) and not await client.xrange("status:v1", status_id, status_id):
                    break
            assert not await client.xrange("domain:v1", domain_id, domain_id)
            assert not await client.xrange("status:v1", status_id, status_id)
            notifications = Incidents(postgres_url("notifications"))
            for _ in range(10):
                result = await run("notify", 2)
                assert result["retries"] == 0
                if await asyncio.to_thread(notifications.list, registered):
                    break
        finally:
            await client.aclose()

    asyncio.run(scenario())
    assert Store(postgres_url()).get(registered)["state"]["battery_low"]
    rows = Incidents(postgres_url("notifications")).list(registered)
    assert len(rows) == 1 and rows[0]["rule"] == "BATTERY_LOW"


def test_health_commit_before_ack_reclaims_without_duplicate_transition(registered):  # noqa: F811
    item, now = commit(registered)

    async def scenario():
        client = admin_redis(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        stream = prefix + "domain:v1"
        try:
            await StreamBuffer(client, prefix=prefix).append("domain:v1", item)
            store = Store(postgres_url())
            first = Consumer(client, store, stream=stream, group="health-v1")
            await first.initialize()
            pending = await first.next()
            await first.persist(pending)  # Simulate termination before Redis acknowledgement.
            second = Consumer(client, store, stream=stream, group="health-v1", lease_ms=0)
            await second.initialize()
            await second.handle(await second.next())
            assert await client.xlen(stream) == 0
            with store.connect() as conn:
                assert (
                    conn.execute(
                        "SELECT count(*) AS n FROM health.outbox WHERE device_id=%s", (registered,)
                    ).fetchone()["n"]
                    == 1
                )
        finally:
            await client.delete(stream, stream + ":bytes")
            await client.aclose()

    asyncio.run(scenario())


def test_runtime_role_boundaries():
    with Store(postgres_url()).connect() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE telemetry.events SET payload=payload WHERE false")
    with Incidents(postgres_url("notifications")).connect() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("SELECT * FROM telemetry.events LIMIT 1")

    async def scenario():
        client = redis_client()
        try:
            with pytest.raises(ResponseError):
                await client.set("ingress:v1:forbidden", "value")
        finally:
            await client.aclose()

    asyncio.run(scenario())


def test_duplicate_traffic_cannot_delay_offline(registered):  # noqa: F811
    item, now = commit(registered)
    store = Store(postgres_url())
    store.process(item, now=now)
    store.process(item, now=now + timedelta(seconds=100))
    with store.connect() as conn:
        assert conn.execute(
            "SELECT state FROM health.device_state WHERE device_id=%s", (registered,)
        ).fetchone()["state"]["offline"]


def test_transition_capacity_rolls_back(registered):  # noqa: F811
    item, now = commit(registered)
    store = Store(database_url(owner=True))
    from medical_iot.processor.store import CapacityError

    with store.connect() as conn:
        previous = conn.execute("SELECT transitions FROM health.budget").fetchone()["transitions"]
        conn.execute("UPDATE health.budget SET transitions=100000")
    try:
        with pytest.raises(CapacityError):
            store.process(item, now=now)
        with store.connect() as conn:
            assert (
                conn.execute(
                    "SELECT 1 FROM health.device_state WHERE device_id=%s", (registered,)
                ).fetchone()
                is None
            )
    finally:
        with store.connect() as conn:
            conn.execute("UPDATE health.budget SET transitions=%s", (previous,))


def test_future_status_cannot_poison_connection_order(registered):  # noqa: F811
    item, now = commit(registered)
    store = Store(postgres_url())
    store.process(item, now=now)
    status = dict(
        schema_version=1,
        device_id=registered,
        boot_id=str(uuid4()),
        boot_sequence=2,
        connection_id=str(uuid4()),
        state="online",
        connected_at=(now + timedelta(days=1)).isoformat().replace("+00:00", "Z"),
    )
    hint = observation(f"medical/v1/devices/{registered}/status", json.dumps(status).encode(), now)[
        1
    ]
    with pytest.raises(ValueError, match="Future status"):
        store.process(hint, now=now)
    assert store.get(registered)["state"]["connection"] is None
