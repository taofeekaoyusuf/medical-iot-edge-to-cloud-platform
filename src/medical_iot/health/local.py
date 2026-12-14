"""Provision separate local health-worker and incident-worker database credentials."""

import os
import secrets
from pathlib import Path

import psycopg
from psycopg import sql
from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from medical_iot.gateway.local import runtime as gateway_runtime
from medical_iot.registry.local import database_url
from medical_iot.registry.pki import write_private


def runtime():
    path = Path.cwd() / ".local/health"
    if path.resolve() != path.absolute() or any(p.is_symlink() for p in path.rglob("*")):
        raise ValueError("Health runtime cannot contain symlinks")
    return path


def initialize():
    path = runtime()
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("Health runtime must be mode 0700")
    for name in ("health", "notifications", "redis"):
        if not (path / (name + "-password")).exists():
            write_private(path / (name + "-password"), secrets.token_hex(32).encode())
    with psycopg.connect(database_url(owner=True)) as conn:
        for role in ("health", "notifications"):
            name = role + "_worker"
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (name,)).fetchone():
                conn.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE").format(
                        sql.Identifier(name)
                    )
                )
            conn.execute(
                sql.SQL("ALTER ROLE {} PASSWORD {}").format(
                    sql.Identifier(name), sql.Literal((path / (role + "-password")).read_text())
                )
            )
        conn.execute("GRANT USAGE ON SCHEMA health,telemetry TO health_worker")
        conn.execute("GRANT SELECT ON telemetry.events TO health_worker")
        conn.execute("GRANT SELECT,INSERT,UPDATE ON health.device_state TO health_worker")
        conn.execute("GRANT SELECT,UPDATE ON health.budget TO health_worker")
        conn.execute("GRANT SELECT,INSERT ON health.outbox TO health_worker")
        conn.execute("GRANT USAGE ON SCHEMA health,notifications TO notifications_worker")
        conn.execute("GRANT SELECT,UPDATE ON health.outbox TO notifications_worker")
        conn.execute(
            "GRANT SELECT,INSERT,UPDATE ON notifications.incidents TO notifications_worker"
        )
        conn.execute("GRANT SELECT,INSERT ON notifications.audit TO notifications_worker")
    acl = gateway_runtime() / "users.acl"
    lines = [line for line in acl.read_text().splitlines() if not line.startswith("user health ")]
    lines.append(
        f"user health on >{(path / 'redis-password').read_text()} ~domain:v1* ~status:v1* "
        "+ping +client|setinfo +client|setname +xgroup|create +xreadgroup +xautoclaim "
        "+xinfo|groups +xpending +xrange +xack +xdel +eval +get +set"
    )
    acl.write_text("\n".join(lines) + "\n")


def postgres_url(role="health"):
    if role not in ("health", "notifications"):
        raise ValueError("Unknown health role")
    return psycopg.conninfo.make_conninfo(
        host=os.getenv("IOT_SERVICE_HOST", "127.0.0.1"),
        port=15432,
        dbname="registry",
        user=role + "_worker",
        password=(runtime() / (role + "-password")).read_text(),
    )


def redis_client():
    return Redis(
        host=os.getenv("IOT_SERVICE_HOST", "127.0.0.1"),
        port=16379,
        username="health",
        password=(runtime() / "redis-password").read_text(),
        socket_connect_timeout=2,
        socket_timeout=2,
        max_connections=4,
        retry=Retry(NoBackoff(), 0),
    )
