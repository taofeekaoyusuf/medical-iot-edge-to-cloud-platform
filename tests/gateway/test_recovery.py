import asyncio
import json
import subprocess
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest
from redis.exceptions import ResponseError

from medical_iot.gateway.local import redis_client, registry_url
from medical_iot.gateway.mqtt import GatewaySession
from medical_iot.gateway.runner import Gateway
from medical_iot.gateway.streams import StreamBuffer
from medical_iot.registry.local import ROOT
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.devices import Device
from tests.registry.mqtt_probe import Probe
from tests.registry.test_lifecycle import enroll, identity, registry  # noqa: F401

pytestmark = pytest.mark.gateway


def compose(*args):
    subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "tests/gateway/compose.yaml"), *args],
        check=True,
        capture_output=True,
    )


def test_queue_never_grows_on_overflow():
    session = GatewaySession()
    client = SimpleNamespace(disconnect=lambda: None)
    message = SimpleNamespace(
        topic="medical/v1/devices/PUMP-00001/events",
        payload=b"x" * 8192,
        mid=1,
        qos=1,
        retain=False,
        dup=False,
    )
    for _ in range(1000):
        session._message(client, None, message)
    assert session.incoming.qsize() == 20
    assert session.overflow.is_set()


def test_runtime_roles_cannot_modify_registry_or_delete_streams():
    async def scenario():
        client = redis_client()
        try:
            assert await client.ping()
            with pytest.raises(ResponseError):
                await client.delete("ingress:v1")
            with pytest.raises(ResponseError):
                await client.set("unrelated", "forbidden")
        finally:
            await client.aclose()
        async with await psycopg.AsyncConnection.connect(registry_url()) as connection:
            await connection.execute("SELECT device_id FROM registry.devices LIMIT 1")
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                await connection.execute("DELETE FROM registry.devices WHERE false")

    asyncio.run(scenario())


def test_redis_outage_recovers_unacked_message_and_preserves_aof(registry, identity, tmp_path):  # noqa: F811
    _, cert, key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    payload = Device(identity, 42, 1, datetime.now(UTC)).generate(0, online=True)[0]

    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        gate = Gateway(StreamBuffer(client, prefix=prefix))
        task = asyncio.create_task(gate.run(seconds=10))
        try:
            async with asyncio.timeout(5):
                while not (gate.session and gate.session.ready.is_set()):  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            await asyncio.to_thread(compose, "stop", "redis")
            with Probe(cert, key) as device:
                await asyncio.to_thread(
                    device.publish, f"medical/v1/devices/{identity}/events", payload
                )
            async with asyncio.timeout(5):
                while gate.retries == 0:  # noqa: ASYNC110
                    await asyncio.sleep(0.02)
            assert gate.admission.counts["acknowledged"] == 0
            await asyncio.to_thread(compose, "up", "-d", "--wait", "redis")
            report = await task
            assert report["retries"] >= 1
            assert report["acknowledged"] >= 1
            assert report["peak_queued"] <= 20
            records = await client.xrange(prefix + "ingress:v1")
            assert any(
                json.loads(row[1][b"observation"])["payload"] == payload.decode() for row in records
            )
            await asyncio.to_thread(compose, "restart", "redis")
            await asyncio.to_thread(compose, "up", "-d", "--wait", "redis")
            assert await client.xrange(prefix + "ingress:v1") == records
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            await asyncio.to_thread(compose, "up", "-d", "--wait", "redis")
            await client.delete(prefix + "ingress:v1", prefix + "ingress:v1:bytes")
            await client.aclose()

    asyncio.run(scenario())


def test_default_user_remains_disabled_and_anonymous_access_denied():
    from redis.asyncio import Redis
    from redis.exceptions import AuthenticationError

    async def scenario():
        for kwargs in ({}, {"username": "default", "password": "not-a-password"}):
            client = Redis(host="127.0.0.1", port=16379, **kwargs)
            try:
                with pytest.raises(AuthenticationError):
                    await client.ping()
            finally:
                await client.aclose()

    asyncio.run(scenario())
