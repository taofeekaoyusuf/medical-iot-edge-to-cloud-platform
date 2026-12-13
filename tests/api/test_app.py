from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from medical_iot.api.app import create_app
from tests.api.test_auth import signing, token  # noqa: F401


class Reader:
    def page(self, *args):
        return {"items": [], "next_cursor": None, "as_of": "2026-12-11T00:00:00Z"}

    def one(self, *args, **kwargs):
        if kwargs.get("health"):
            return dict(
                device_id="PUMP-00001",
                state={},
                version=0,
                updated_at="2026-12-11T00:00:00Z",
                next_check="2026-12-11T00:00:00Z",
                as_of="2026-12-11T00:00:00Z",
            )
        return dict(
            device_id="PUMP-00001",
            registration_status="active",
            label="test",
            firmware_version=None,
            battery_level=None,
            connectivity_state="unknown",
            health_state="unknown",
            last_observed_at=None,
            state_version=None,
            telemetry_observed_at=None,
            as_of="2026-12-11T00:00:00Z",
        )

    def summary(self):
        return {"as_of": "2026-12-11T00:00:00Z", "registration": [], "health": {}}


class Owners:
    def __init__(self):
        self.calls = []

    def request(self, *args):
        self.calls.append(args)
        if args[0] == "notifications":
            return dict(
                incident_id=str(uuid4()),
                device_id="PUMP-00001",
                rule="OFFLINE",
                opened_at="2026-12-11T00:00:00Z",
                resolved_at=None,
                acknowledged_at="2026-12-11T00:00:00Z",
                acknowledged_by="oidc:user-1",
            )
        return {
            "device_id": "PUMP-00001",
            "kind": "register",
            "created_at": "2026-12-11T00:00:00Z",
            "completed_at": None,
            "certificate": None,
            "operation_id": str(uuid4()),
            "actor": "oidc:someone-else",
            "status": "pending",
        }


@pytest.mark.parametrize("role,rank", [("viewer", 1), ("operator", 2), ("administrator", 3)])
def test_role_matrix(signing, role, rank):  # noqa: F811
    key, verify = signing
    owner = Owners()
    client = TestClient(create_app(Reader(), verify, owner))
    headers = {
        "Authorization": token(key, realm_access={"roles": [role]}),
        "Idempotency-Key": str(uuid4()),
        "X-Platform-Actor": "forged",
    }
    for path in (
        "/v1/devices",
        "/v1/devices/PUMP-00001",
        "/v1/devices/PUMP-00001/health",
        "/v1/devices/PUMP-00001/telemetry",
        "/v1/fleet/summary",
        "/v1/notifications",
        "/v1/openapi.json",
    ):
        assert client.get(path, headers=headers).status_code == 200
        assert client.get(path).status_code == 401
    for path, body, minimum in (
        ("/v1/devices", dict(device_id="PUMP-00001", csr="placeholder"), 3),
        ("/v1/devices/PUMP-00001/disable", dict(reason="test"), 3),
        ("/v1/devices/PUMP-00001/credentials/rotate", dict(csr="placeholder"), 3),
        (f"/v1/notifications/{uuid4()}/acknowledgements", dict(comment="test"), 2),
    ):
        response = client.post(path, json=body, headers=headers)
        assert (
            response.status_code == (202 if minimum == 3 else 200)
            if rank >= minimum
            else response.status_code == 403
        )
    assert all(call[3] == "oidc:user-1" for call in owner.calls)
    response = client.get("/v1/operations/" + str(uuid4()), headers=headers)
    assert response.status_code == (200 if rank == 3 else 404)


def test_limits_errors_and_idempotency_header(signing):  # noqa: F811
    key, verify = signing
    client = TestClient(create_app(Reader(), verify, Owners()))
    headers = {"Authorization": token(key, realm_access={"roles": ["administrator"]})}
    assert client.get("/v1/devices?limit=201", headers=headers).status_code == 422
    assert (
        client.get("/v1/devices/PUMP-00001/telemetry?from=bad", headers=headers).status_code == 400
    )
    result = client.post(
        "/v1/devices", json={"device_id": "PUMP-00001", "csr": "x"}, headers=headers
    )
    assert result.status_code == 422 and set(result.json()) == {"code", "message", "request_id"}
    assert client.post("/v1/devices", content="x" * 32769, headers=headers).status_code == 413
    for _ in range(125):
        result = client.get("/v1/devices", headers=headers)
    assert result.status_code == 429 and result.headers["retry-after"] == "60"


def test_notification_owner_requires_service_identity():
    from medical_iot.health.app import create_app as notification_app

    class NoAccess:
        def acknowledge_request(self, *args):
            raise AssertionError("unauthorized caller reached storage")

    client = TestClient(notification_app(NoAccess(), "test-service-token-" * 3))
    response = client.post(
        "/internal/v1/notifications/" + str(uuid4()) + "/acknowledgements",
        json={"comment": "test"},
        headers={"Idempotency-Key": str(uuid4()), "X-Platform-Actor": "forged"},
    )
    assert response.status_code == 401


def test_owner_outage_is_sanitized(signing):  # noqa: F811
    import httpx

    class Offline:
        def request(self, *args):
            raise httpx.ConnectError("private dependency details")

    key, verify = signing
    client = TestClient(create_app(Reader(), verify, Offline()))
    response = client.post(
        "/v1/devices/PUMP-00001/disable",
        json={"reason": "test"},
        headers={
            "Authorization": token(key, realm_access={"roles": ["administrator"]}),
            "Idempotency-Key": str(uuid4()),
        },
    )
    assert response.status_code == 503
    assert "private dependency details" not in response.text
