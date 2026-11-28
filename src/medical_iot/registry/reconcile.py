"""Reconcile durable desired state with local broker policy before marking success."""

import socket
import ssl
import subprocess
import time
from datetime import UTC, datetime

from medical_iot.registry.local import ROOT, atomic_private, runtime, service_acl
from medical_iot.registry.store import LOCK, Registry


def apply_local_broker() -> None:
    """A controlled restart disconnects established sessions after ACL/CRL changes."""
    subprocess.run(
        ["docker", "compose", "-f", str(ROOT / "tests/registry/compose.yaml"), "restart", "broker"],
        check=True,
        capture_output=True,
        timeout=30,
    )
    directory = runtime()
    context = ssl.create_default_context(cafile=str(directory / "broker/ca.pem"))
    context.load_cert_chain(str(directory / "gateway.pem"), str(directory / "gateway.key"))
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", 18884), timeout=1) as raw:
                with context.wrap_socket(raw, server_hostname="localhost") as tls:
                    # MQTT 3.1.1 CONNECT verifies TLS mutual authentication and broker readiness.
                    client_id = b"registry-reconcile-probe"
                    payload = (
                        b"\x00\x04MQTT\x04\x02\x00\x0a" + len(client_id).to_bytes(2) + client_id
                    )
                    tls.sendall(bytes([0x10, len(payload)]) + payload)
                    response = b""
                    while len(response) < 4:
                        part = tls.recv(4 - len(response))
                        if not part:
                            raise ConnectionError("broker closed readiness probe")
                        response += part
                    if response != b"\x20\x02\x00\x00":
                        raise ConnectionError("broker rejected readiness probe")
                    tls.sendall(b"\xe0\x00")
                    return
        except OSError, ConnectionError:
            time.sleep(0.2)
    raise TimeoutError("local broker did not become ready")


def reconcile(registry: Registry, apply=apply_local_broker) -> int:
    directory = runtime()
    with registry.connect() as conn:
        # A session lock spans external work without leaving an open DB transaction.
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK,))
        try:
            with conn.transaction():
                conn.execute("""UPDATE registry.credentials SET revoked_at=now()
                    WHERE revoked_at IS NULL AND retire_at <= now()""")
                pending = conn.execute(
                    "SELECT * FROM registry.operations WHERE status='pending'"
                ).fetchall()
                devices = conn.execute("""SELECT device_id FROM registry.devices
                    WHERE status IN ('pending','active','rotating')
                    ORDER BY device_id""").fetchall()
                revoked = conn.execute(
                    "SELECT serial,revoked_at FROM registry.credentials "
                    "WHERE revoked_at IS NOT NULL"
                ).fetchall()
            acl = service_acl()
            for row in devices:
                identity = row["device_id"]
                acl += (
                    f"\nuser {identity}\n"
                    f"topic write medical/v1/devices/{identity}/events\n"
                    f"topic write medical/v1/devices/{identity}/status\n"
                    f"topic read medical/v1/devices/{identity}/receipts\n"
                )
            atomic_private(directory / "broker/acl", acl.encode())
            atomic_private(
                directory / "broker/revoked.pem",
                registry.authority.crl(
                    [(int(row["serial"]), row["revoked_at"]) for row in revoked]
                ),
            )
            apply()  # Any failure leaves operations pending and retryable.
            with conn.transaction():
                for operation in pending:
                    status = "disabled" if operation["kind"] == "disable" else "active"
                    conn.execute(
                        "UPDATE registry.devices SET status=%s WHERE device_id=%s",
                        (status, operation["device_id"]),
                    )
                    conn.execute(
                        "UPDATE registry.operations SET status='succeeded',completed_at=%s "
                        "WHERE operation_id=%s",
                        (datetime.now(UTC), operation["operation_id"]),
                    )
                    conn.execute(
                        "INSERT INTO registry.audit(operation_id,action) VALUES (%s,%s)",
                        (operation["operation_id"], operation["kind"] + "_enforced"),
                    )
            return len(pending)
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (LOCK,))
