"""Explicit local bootstrap; generated credentials never enter source control."""

import secrets
from pathlib import Path

import psycopg
from psycopg import sql
from redis.asyncio import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from medical_iot.registry.local import database_url
from medical_iot.registry.pki import write_private


def runtime() -> Path:
    path = Path.cwd() / ".local/gateway"
    if path.resolve() != path.absolute() or any(p.is_symlink() for p in path.rglob("*")):
        raise ValueError("Gateway runtime cannot contain symlinks")
    return path


def initialize():
    path = runtime()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("Gateway runtime must be mode 0700")
    for name in ("redis-password", "redis-admin-password", "postgres-password"):
        if not (path / name).exists():
            write_private(path / name, secrets.token_hex(32).encode())
    if not (path / "users.acl").exists():
        password = (path / "redis-password").read_text()
        admin = (path / "redis-admin-password").read_text()
        write_private(
            path / "users.acl",
            (
                "user default off ~* &* +@all\n"
                f"user admin on >{admin} ~* +@all\n"
                f"user gateway on >{password} ~ingress:v1* ~status:v1* "
                "+ping +eval +xlen +get +set +xadd +client|setinfo +client|setname\n"
            ).encode(),
        )
    if not (path / "redis.conf").exists():
        write_private(
            path / "redis.conf",
            b"""bind 0.0.0.0
protected-mode yes
port 6379
aclfile /config/users.acl
dir /data
appendonly yes
appendfsync everysec
save ""
maxmemory 384mb
maxmemory-policy noeviction
maxclients 32
""",
        )
    # Only bootstrap uses the owner credential; runtime gets SELECT on devices alone.
    with psycopg.connect(database_url(owner=True)) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='gateway_reader'").fetchone():
            conn.execute("CREATE ROLE gateway_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE")
        conn.execute(
            sql.SQL("ALTER ROLE gateway_reader PASSWORD {}").format(
                sql.Literal((path / "postgres-password").read_text())
            )
        )
        conn.execute("GRANT USAGE ON SCHEMA registry TO gateway_reader")
        conn.execute("GRANT SELECT ON registry.devices TO gateway_reader")


def registry_url():
    return psycopg.conninfo.make_conninfo(
        host="127.0.0.1",
        port=15432,
        dbname="registry",
        user="gateway_reader",
        password=(runtime() / "postgres-password").read_text(),
        connect_timeout=3,
        options="-c statement_timeout=3000 -c lock_timeout=2000",
    )


def redis_client(*, admin=False):
    return Redis(
        host="127.0.0.1",
        port=16379,
        username="admin" if admin else "gateway",
        password=(runtime() / ("redis-admin-password" if admin else "redis-password")).read_text(),
        socket_connect_timeout=2,
        socket_timeout=2,
        max_connections=24 if admin else 4,
        retry=Retry(NoBackoff(), 0),
    )
