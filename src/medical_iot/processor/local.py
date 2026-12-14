"""Local-only credentials for separate processor and receipt-relay principals."""

import os
import secrets
from pathlib import Path

import psycopg
from cryptography.hazmat.primitives.asymmetric import ec
from psycopg import sql
from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from medical_iot.gateway.local import runtime as gateway_runtime
from medical_iot.registry.local import database_url
from medical_iot.registry.local import runtime as registry_runtime
from medical_iot.registry.pki import Authority, key_bytes, write_private


def runtime():
    path = Path.cwd() / ".local/processor"
    if path.resolve() != path.absolute() or any(p.is_symlink() for p in path.rglob("*")):
        raise ValueError("Processor runtime cannot contain symlinks")
    return path


def initialize():
    path = runtime()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("Processor runtime must be mode 0700")
    for role in ("processor", "relay"):
        for service in ("postgres", "redis"):
            destination = path / f"{role}-{service}-password"
            if not destination.exists():
                write_private(destination, secrets.token_hex(32).encode())
    with psycopg.connect(database_url(owner=True)) as conn:
        for role in ("processor", "relay"):
            name = "telemetry_" + role
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                conn.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE").format(
                        sql.Identifier(name)
                    )
                )
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(name),
                    sql.Literal((path / f"{role}-postgres-password").read_text()),
                )
            )
            conn.execute(
                sql.SQL("GRANT USAGE ON SCHEMA telemetry TO {}").format(sql.Identifier(name))
            )
        conn.execute("GRANT USAGE ON SCHEMA registry TO telemetry_processor")
        conn.execute("GRANT SELECT ON registry.devices TO telemetry_processor")
        conn.execute("GRANT SELECT,INSERT ON ALL TABLES IN SCHEMA telemetry TO telemetry_processor")
        conn.execute("GRANT UPDATE ON telemetry.budget,telemetry.outbox TO telemetry_processor")
        conn.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA telemetry TO telemetry_processor")
        conn.execute("GRANT SELECT,UPDATE ON telemetry.outbox TO telemetry_relay")
    acl = gateway_runtime() / "users.acl"
    lines = [
        line
        for line in acl.read_text().splitlines()
        if not line.startswith(("user processor ", "user relay "))
    ]
    common = "+ping +client|setinfo +client|setname"
    lines += [
        f"user processor on >{(path / 'processor-redis-password').read_text()} ~ingress:v1* "
        f"{common} +xgroup|create +xreadgroup +xautoclaim +xinfo|groups +xpending "
        "+xrange +xack +xdel +eval +get +set",
        f"user relay on >{(path / 'relay-redis-password').read_text()} ~domain:v1* "
        f"{common} +eval +xlen +get +set +xadd",
    ]
    acl.write_text("\n".join(lines) + "\n")  # Preserve inode of the read-only container bind mount.
    if not (path / "receipts.key").exists():
        key = ec.generate_private_key(ec.SECP256R1())
        authority = Authority.load(registry_runtime() / "ca")
        write_private(path / "receipts.key", key_bytes(key))
        write_private(
            path / "receipts.pem", authority.issue("platform-receipts", key.public_key(), days=30)
        )


def postgres_url(role="processor"):
    if role not in ("processor", "relay"):
        raise ValueError("Unknown telemetry role")
    return psycopg.conninfo.make_conninfo(
        host=os.getenv("IOT_SERVICE_HOST", "127.0.0.1"),
        port=15432,
        dbname="registry",
        user="telemetry_" + role,
        password=(runtime() / f"{role}-postgres-password").read_text(),
    )


def redis_client(role="processor"):
    if role not in ("processor", "relay"):
        raise ValueError("Unknown telemetry role")
    return Redis(
        host=os.getenv("IOT_SERVICE_HOST", "127.0.0.1"),
        port=16379,
        username=role,
        password=(runtime() / f"{role}-redis-password").read_text(),
        socket_connect_timeout=2,
        socket_timeout=2,
        max_connections=4,
        retry=Retry(NoBackoff(), 0),
    )
