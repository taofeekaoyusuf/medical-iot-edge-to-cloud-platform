"""Fixed local paths and guarded bootstrap for an isolated demonstration environment."""

import json
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ec

from medical_iot.registry.pki import Authority, key_bytes, write_private

ROOT = Path.cwd().resolve()  # Administrative commands must run from the project root.
RUNTIME = ROOT / ".local" / "registry"
OWNER = "medical-iot-stage4-v1"


def runtime() -> Path:
    """Reject redirected/unowned directories before writing credentials or broker state."""
    if RUNTIME.is_symlink() or RUNTIME.resolve() != RUNTIME.absolute():
        raise ValueError("local runtime path must not contain symlinks")
    if not (RUNTIME / "owner.json").is_file():
        raise ValueError("initialize the owned local Stage 4 runtime first")
    if json.loads((RUNTIME / "owner.json").read_text()) != {"owner": OWNER}:
        raise ValueError("runtime ownership marker mismatch")
    for p in RUNTIME.rglob("*"):
        if p.is_symlink():
            raise ValueError("runtime must not contain symlinks")
    return RUNTIME


def initialize() -> Path:
    if not (ROOT / "tests/registry/compose.yaml").is_file():
        raise ValueError("run from the medical IoT repository root")
    if RUNTIME.exists():
        return runtime()
    if RUNTIME.parent.is_symlink():
        raise ValueError("local runtime parent must not be a symlink")
    RUNTIME.mkdir(mode=0o700, parents=True)
    write_private(RUNTIME / "owner.json", json.dumps({"owner": OWNER}).encode())
    ca = Authority.create(RUNTIME / "ca")
    broker = RUNTIME / "broker"
    broker.mkdir(mode=0o700)
    for identity, server in [("localhost", True), ("platform-gateway", False)]:
        key = ec.generate_private_key(ec.SECP256R1())
        prefix = "server" if server else "gateway"
        destination = broker if server else RUNTIME
        write_private(destination / f"{prefix}.key", key_bytes(key))
        write_private(
            destination / f"{prefix}.pem",
            ca.issue(identity, key.public_key(), days=90 if server else 30, server=server),
        )
    write_private(broker / "ca.pem", (RUNTIME / "ca" / "ca.pem").read_bytes())
    write_private(broker / "revoked.pem", ca.crl([]))
    write_private(broker / "acl", service_acl().encode())
    write_private(broker / "mosquitto.conf", BROKER_CONFIG.encode())
    for name in ["database-password", "app-password", "admin-token"]:
        write_private(RUNTIME / name, secrets.token_urlsafe(32).encode())
    return RUNTIME


def database_url(*, owner: bool = False) -> str:
    name = "database-password" if owner else "app-password"
    user = "registry_owner" if owner else "registry_app"
    password = (runtime() / name).read_text()
    return f"postgresql://{user}:{password}@127.0.0.1:15432/registry"


def service_acl() -> str:
    return (
        "user platform-gateway\n"
        "topic read medical/v1/devices/+/events\n"
        "topic read medical/v1/devices/+/status\n"
        "topic write medical/v1/devices/+/receipts\n"
        "\nuser platform-receipts\n"
        "topic write medical/v1/devices/+/receipts\n"
    )


def atomic_private(path: Path, data: bytes) -> None:
    runtime()  # Guard the containing tree before any replacement.
    if (
        path.name not in {"acl", "revoked.pem"}
        or path.parent.resolve() != (RUNTIME / "broker").resolve()
    ):
        raise ValueError("broker output outside owned directory")
    temporary = path.with_name(path.name + ".next")
    if temporary.exists():
        temporary.unlink()  # Only a known generated file inside the owned broker directory.
    write_private(temporary, data)
    os.replace(temporary, path)


BROKER_CONFIG = """user root
listener 8883
allow_anonymous false
require_certificate true
use_identity_as_username true
use_username_as_clientid true
cafile /mosquitto/config/ca.pem
certfile /mosquitto/config/server.pem
keyfile /mosquitto/config/server.key
crlfile /mosquitto/config/revoked.pem
acl_file /mosquitto/config/acl
tls_version tlsv1.2
persistence false
max_connections 100
max_inflight_messages 20
max_queued_messages 100
message_size_limit 8192
connection_messages false
log_type warning
log_type error
"""
