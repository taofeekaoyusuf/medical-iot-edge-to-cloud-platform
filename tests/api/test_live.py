"""Real loopback OIDC and owner HTTP servers, with disposable test processes."""

import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from medical_iot.api.app import create_app
from medical_iot.api.auth import ISSUER
from medical_iot.api.local import runtime
from medical_iot.registry.pki import new_csr
from medical_iot.registry.reconcile import reconcile
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.api


@pytest.fixture
def owner_servers():
    processes = []
    try:
        for module, port in (("registry", 18081), ("health", 18082)):
            process = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    f"medical_iot.{module}.app:create_app",
                    "--factory",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--no-access-log",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            processes.append(process)
            for _ in range(60):
                assert process.poll() is None, "owner server could not start"
                try:
                    httpx.get(f"http://127.0.0.1:{port}/health/live", timeout=1, trust_env=False)
                    break
                except httpx.HTTPError:
                    time.sleep(0.1)
            else:
                raise AssertionError("owner server startup timeout")
        yield
    finally:
        for process in processes:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)


def headers(role, key=None):
    response = httpx.post(
        ISSUER + "/protocol/openid-connect/token",
        timeout=10,
        trust_env=False,
        data=dict(
            grant_type="password",
            client_id="medical-iot-api",
            username=role,
            password=(runtime() / (role + "-password")).read_text(),
            scope="openid",
        ),
    )
    response.raise_for_status()
    result = {"Authorization": "Bearer " + response.json()["access_token"]}
    if key:
        result["Idempotency-Key"] = key
    return result


def test_real_oidc_and_registry_lifecycle(owner_servers, registry, identity):  # noqa: F811
    client = TestClient(create_app())
    viewer = headers("viewer")
    operator = headers("operator")
    admin = headers("administrator", str(uuid4()))
    assert client.get("/v1/fleet/summary", headers=viewer).status_code == 200
    assert client.get("/health/ready").status_code == 200
    _, csr = new_csr(identity)
    body = dict(device_id=identity, label="Stage 9 synthetic enrollment", csr=csr.decode())
    assert client.post("/v1/devices", json=body, headers=operator).status_code == 403
    first = client.post("/v1/devices", json=body, headers=admin)
    assert first.status_code == 202, first.text
    oid = first.json()["operation_id"]
    assert client.post("/v1/devices", json=body, headers=admin).json() == first.json()
    changed = client.post("/v1/devices", json={**body, "label": "changed"}, headers=admin)
    assert changed.status_code == 409
    assert client.get("/v1/operations/" + oid, headers=viewer).status_code == 404

    def fail():
        raise OSError("injected broker failure")

    with pytest.raises(OSError):
        reconcile(registry, apply=fail)
    assert client.get("/v1/operations/" + oid, headers=admin).json()["status"] == "pending"
    reconcile(registry)
    assert client.get("/v1/operations/" + oid, headers=admin).json()["status"] == "succeeded"
    _, csr = new_csr(identity)
    admin["Idempotency-Key"] = str(uuid4())
    rotated = client.post(
        f"/v1/devices/{identity}/credentials/rotate", json={"csr": csr.decode()}, headers=admin
    )
    assert rotated.status_code == 202, rotated.text
    reconcile(registry)
    admin["Idempotency-Key"] = str(uuid4())
    disabled = client.post(
        f"/v1/devices/{identity}/disable", json={"reason": "Stage 9 test finished"}, headers=admin
    )
    assert disabled.status_code == 202
    reconcile(registry)
    assert (
        client.get("/v1/devices/" + identity, headers=viewer).json()["registration_status"]
        == "disabled"
    )


def test_real_oidc_reads_and_operator_ack(owner_servers, registry, identity):  # noqa: F811
    import tempfile
    from pathlib import Path

    from medical_iot.health.incidents import Incidents
    from medical_iot.health.local import postgres_url
    from medical_iot.health.store import Store
    from tests.health.test_store import commit
    from tests.registry.test_lifecycle import enroll

    with tempfile.TemporaryDirectory() as directory:
        enroll(registry, identity, Path(directory))
    reconcile(registry)
    item, now = commit(identity)
    Store(postgres_url()).process(item, now=now)
    incidents = Incidents(postgres_url("notifications"))
    incidents.once(device_id=identity)
    incident = str(incidents.list(identity)[0]["incident_id"])
    client = TestClient(create_app())
    viewer = headers("viewer")
    for path in (
        f"/v1/devices/{identity}",
        f"/v1/devices/{identity}/health",
        f"/v1/devices/{identity}/telemetry",
        f"/v1/notifications?device_id={identity}&severity=warning&state=open",
    ):
        result = client.get(path, headers=viewer)
        assert result.status_code == 200, result.text
    operator = headers("operator", str(uuid4()))
    path = f"/v1/notifications/{incident}/acknowledgements"
    assert client.post(path, json={"comment": "seen"}, headers=viewer).status_code == 403
    first = client.post(path, json={"comment": "seen"}, headers=operator)
    assert first.status_code == 200, first.text
    assert first.json()["acknowledged_by"].startswith("oidc:")
    assert first.json()["resolved_at"] is None
    assert client.post(path, json={"comment": "seen"}, headers=operator).json() == first.json()
    assert client.post(path, json={"comment": "changed"}, headers=operator).status_code == 409
