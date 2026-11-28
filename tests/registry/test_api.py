import asyncio
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from medical_iot.registry.app import create_app

TOKEN = "test-only-not-a-runtime-credential-" * 2


class NoAccessRegistry:
    def submit(self, *args, **kwargs):
        raise AssertionError("request must not reach the registry")


def request(method, path, **kwargs):
    async def run():
        async with AsyncClient(
            transport=ASGITransport(app=create_app(NoAccessRegistry(), TOKEN)),
            base_url="http://test",
        ) as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(run())


@pytest.mark.parametrize(
    "path", ["/internal/v1/devices/PUMP-00001", "/internal/v1/operations/" + str(uuid4())]
)
def test_reads_require_local_admin_identity(path):
    assert request("GET", path).status_code == 401


def test_registration_is_authenticated():
    response = request(
        "POST",
        "/internal/v1/devices",
        json={"device_id": "PUMP-00001", "csr": "x"},
        headers={"Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 401


def test_invalid_data_does_not_echo_input():
    response = request(
        "POST",
        "/internal/v1/devices",
        json={"untrusted_secret": "sensitive-input"},
        headers={"Authorization": "Bearer " + TOKEN, "Idempotency-Key": str(uuid4())},
    )
    assert response.status_code == 422
    assert "sensitive-input" not in response.text


def test_body_limit_applies_before_parsing():
    assert request("POST", "/internal/v1/devices", content=b"x" * 32769).status_code == 413


def test_weak_admin_token_rejected():
    with pytest.raises(ValueError):
        create_app(NoAccessRegistry(), "weak")
