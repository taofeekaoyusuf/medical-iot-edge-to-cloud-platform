"""Registry/PKI acceptance against the real local database and TLS broker."""

import asyncio
import queue
import socket
import ssl
import subprocess
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from httpx import ASGITransport, AsyncClient

from medical_iot.registry.app import create_app
from medical_iot.registry.local import ROOT, database_url, runtime
from medical_iot.registry.pki import Authority, key_bytes, new_csr, write_private
from medical_iot.registry.reconcile import reconcile
from medical_iot.registry.store import Registry, RegistryError
from tests.registry.mqtt_probe import Probe

pytestmark = pytest.mark.registry


@pytest.fixture
def registry():
    return Registry(database_url(), Authority.load(runtime() / "ca"))


@pytest.fixture
def identity(registry):
    # Allocate only a currently unused synthetic identity; never truncate user data.
    with registry.connect() as conn:
        row = conn.execute("""SELECT 'PUMP-' || n::text AS id FROM generate_series(40001,49999) n
            WHERE NOT EXISTS (SELECT 1 FROM registry.devices WHERE device_id='PUMP-'||n::text)
            ORDER BY n LIMIT 1""").fetchone()
        assert row, "test identity range exhausted"
        return row["id"]


def enroll(registry, identity, directory):
    key, csr = new_csr(identity)
    op = registry.submit(
        "register", identity, {"label": "Synthetic test", "csr": csr.decode()}, str(uuid4())
    )
    record = registry.operation(op["operation_id"])
    cert_path, key_path = directory / (identity + ".pem"), directory / (identity + ".key")
    write_private(cert_path, record["certificate"].encode())
    write_private(key_path, key_bytes(key))
    return op, cert_path, key_path, csr


def test_registration_survives_database_restart_and_retries(registry, identity, tmp_path):
    key, csr = new_csr(identity)
    payload = {"label": "Synthetic test", "csr": csr.decode()}
    idem = str(uuid4())
    op = registry.submit("register", identity, payload, idem)
    assert registry.device(identity)["status"] == "pending"
    assert (
        registry.submit("register", identity, payload, idem)["operation_id"] == op["operation_id"]
    )
    with pytest.raises(RegistryError, match="IDEMPOTENCY_CONFLICT"):
        registry.submit("register", identity, {**payload, "label": "changed"}, idem)
    subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / "tests/registry/compose.yaml"),
            "restart",
            "postgres",
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            "docker",
            "compose",
            "-f",
            str(ROOT / "tests/registry/compose.yaml"),
            "up",
            "-d",
            "--wait",
            "postgres",
        ],
        check=True,
        capture_output=True,
    )
    assert registry.operation(op["operation_id"])["status"] == "pending"

    def failed_apply():
        raise RuntimeError("injected broker outage")

    with pytest.raises(RuntimeError, match="injected"):
        reconcile(registry, apply=failed_apply)
    assert registry.operation(op["operation_id"])["status"] == "pending"
    reconcile(registry)
    assert registry.device(identity)["status"] == "active"
    assert registry.operation(op["operation_id"])["status"] == "succeeded"
    with pytest.raises(RegistryError, match="DEVICE_EXISTS"):
        registry.submit("register", identity, payload, str(uuid4()))


def test_concurrent_same_request_creates_one_operation(registry, identity):
    _, csr = new_csr(identity)
    payload = {"label": "Synthetic race", "csr": csr.decode()}
    idem = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: registry.submit("register", identity, payload, idem), range(2))
        )
    assert results[0]["operation_id"] == results[1]["operation_id"]
    reconcile(registry)


def test_invalid_csr_rolls_back_registration(registry, identity):
    with pytest.raises(ValueError):
        registry.submit(
            "register", identity, {"label": "Synthetic", "csr": "invalid"}, str(uuid4())
        )
    with pytest.raises(RegistryError, match="NOT_FOUND"):
        registry.device(identity)


def test_device_topics_are_isolated_and_receipts_cannot_be_forged(registry, identity, tmp_path):
    _, cert, key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    with (
        Probe(runtime() / "gateway.pem", runtime() / "gateway.key") as service,
        Probe(cert, key) as device,
    ):
        topic = f"medical/v1/devices/{identity}/events"
        service.subscribe(topic)
        assert not device.publish(topic).is_failure
        assert service.messages.get(timeout=3).payload == b"synthetic"
        assert device.publish("medical/v1/devices/PUMP-00001/events").is_failure
        assert device.publish(f"medical/v1/devices/{identity}/receipts").is_failure
        device.subscribe("medical/v1/devices/PUMP-00001/receipts")
        service.publish("medical/v1/devices/PUMP-00001/receipts", b"other-device")
        with pytest.raises(queue.Empty):
            device.messages.get(timeout=0.3)
        device.subscribe(f"medical/v1/devices/{identity}/receipts")
        service.publish(f"medical/v1/devices/{identity}/receipts", b"own-receipt")
        assert device.messages.get(timeout=3).payload == b"own-receipt"


def test_rotation_and_disable_revoke_credentials_and_live_connections(registry, identity, tmp_path):
    _, old_cert, old_key, _ = enroll(registry, identity, tmp_path)
    reconcile(registry)
    with Probe(old_cert, old_key) as old_connection:
        new_key, csr = new_csr(identity)
        op = registry.submit(
            "rotate", identity, {"csr": csr.decode(), "overlap_seconds": 0}, str(uuid4())
        )
        assert registry.device(identity)["status"] == "rotating"
        reconcile(registry)
        old_connection.disconnected.get(timeout=3)
    with pytest.raises((OSError, queue.Empty, ConnectionError)):
        Probe(old_cert, old_key)
    cert_path, key_path = tmp_path / "replacement.pem", tmp_path / "replacement.key"
    write_private(cert_path, registry.operation(op["operation_id"])["certificate"].encode())
    write_private(key_path, key_bytes(new_key))
    with Probe(cert_path, key_path) as replacement:
        assert not replacement.publish(f"medical/v1/devices/{identity}/events").is_failure
        disabled = registry.submit(
            "disable", identity, {"reason": "Synthetic revoke test"}, str(uuid4())
        )
        assert registry.operation(disabled["operation_id"])["status"] == "pending"
        reconcile(registry)
        replacement.disconnected.get(timeout=3)
    assert registry.device(identity)["status"] == "disabled"
    assert registry.operation(disabled["operation_id"])["status"] == "succeeded"
    with pytest.raises((OSError, queue.Empty, ConnectionError)):
        Probe(cert_path, key_path)
    with registry.connect() as conn:
        rows = conn.execute(
            "SELECT action FROM registry.audit WHERE operation_id=%s", (disabled["operation_id"],)
        ).fetchall()
        assert {r["action"] for r in rows} == {"disable_requested", "disable_enforced"}


def test_unregistered_ca_signed_identity_has_no_publish_permission(registry, tmp_path):
    key, csr = new_csr("PUMP-00001")
    cert, keyfile = tmp_path / "unregistered.pem", tmp_path / "unregistered.key"
    write_private(cert, registry.authority.issue_device("PUMP-00001", csr))
    write_private(keyfile, key_bytes(key))
    with Probe(cert, keyfile) as client:
        assert client.publish("medical/v1/devices/PUMP-00001/events").is_failure


def test_missing_untrusted_and_expired_credentials_fail(registry, tmp_path):
    with pytest.raises((OSError, queue.Empty, ConnectionError)):
        Probe()
    foreign = Authority.create(tmp_path / "foreign")
    key, csr = new_csr("PUMP-00001")
    cert, keyfile = tmp_path / "foreign.pem", tmp_path / "foreign.key"
    write_private(cert, foreign.issue_device("PUMP-00001", csr))
    write_private(keyfile, key_bytes(key))
    with pytest.raises((OSError, queue.Empty, ConnectionError)):
        Probe(cert, keyfile)
    now = datetime.now(UTC)
    expired = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "PUMP-00001")]))
        .issuer_name(registry.authority.certificate.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=2))
        .not_valid_after(now - timedelta(days=1))
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), False)
        .sign(registry.authority.key, hashes.SHA256())
        .public_bytes(serialization.Encoding.PEM)
    )
    expired_path = tmp_path / "expired.pem"
    write_private(expired_path, expired)
    with pytest.raises((OSError, queue.Empty, ConnectionError)):
        Probe(expired_path, keyfile)


def test_authenticated_api_persists_operation(registry, identity):
    token = (runtime() / "admin-token").read_text()
    _, csr = new_csr(identity)

    async def scenario():
        headers = {"Authorization": "Bearer " + token, "Idempotency-Key": str(uuid4())}
        async with AsyncClient(
            transport=ASGITransport(app=create_app(registry, token)), base_url="http://local"
        ) as client:
            body = {"device_id": identity, "csr": csr.decode()}
            response = await client.post("/internal/v1/devices", json=body, headers=headers)
            assert response.status_code == 202, response.text
            duplicate = await client.post("/internal/v1/devices", json=body, headers=headers)
            assert duplicate.json() == response.json()
            operation = await client.get(
                "/internal/v1/operations/" + response.json()["operation_id"], headers=headers
            )
            assert operation.json()["status"] == "pending"
            assert "PRIVATE KEY" not in operation.text
            return UUID(response.json()["operation_id"])

    oid = asyncio.run(scenario())
    reconcile(registry)
    assert registry.operation(oid)["status"] == "succeeded"


def test_registry_role_cannot_create_schema_or_alter_audit(registry):
    with registry.connect() as conn:
        assert conn.execute("SELECT current_user AS name").fetchone()["name"] == "registry_app"
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("CREATE SCHEMA forbidden_stage4")
    with registry.connect() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("DELETE FROM registry.audit WHERE false")


def test_server_hostname_is_verified():
    context = ssl.create_default_context(cafile=str(runtime() / "broker/ca.pem"))
    context.load_cert_chain(str(runtime() / "gateway.pem"), str(runtime() / "gateway.key"))
    with socket.create_connection(("127.0.0.1", 18884), timeout=2) as raw:
        with pytest.raises(ssl.SSLCertVerificationError):
            context.wrap_socket(raw, server_hostname="wrong.example")


def test_device_cannot_disconnect_another_by_spoofing_client_id(registry, identity, tmp_path):
    _, first_cert, first_key, _ = enroll(registry, identity, tmp_path)
    with registry.connect() as conn:
        other = conn.execute("""SELECT 'PUMP-' || n::text AS id FROM generate_series(30001,39999) n
            WHERE NOT EXISTS (SELECT 1 FROM registry.devices WHERE device_id='PUMP-'||n::text)
            ORDER BY n LIMIT 1""").fetchone()["id"]
    _, other_cert, other_key, _ = enroll(registry, other, tmp_path)
    reconcile(registry)
    with Probe(first_cert, first_key, client_id=identity) as first:
        with Probe(other_cert, other_key, client_id=identity):
            assert not first.publish(f"medical/v1/devices/{identity}/events").is_failure
            assert first.client.is_connected()
