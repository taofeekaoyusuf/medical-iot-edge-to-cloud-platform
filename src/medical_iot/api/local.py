"""Owned loopback demo configuration; generated users and secrets are never committed."""

import json
import secrets
import tempfile
from pathlib import Path

import psycopg
from psycopg import sql

from medical_iot.registry.local import database_url
from medical_iot.registry.pki import write_private


def runtime():
    path = Path.cwd() / ".local/api"
    if path.resolve() != path.absolute() or any(p.is_symlink() for p in path.rglob("*")):
        raise ValueError("API runtime cannot contain symlinks")
    return path


def initialize():
    path = runtime()
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    if path.stat().st_mode & 0o077:
        raise ValueError("API runtime must be mode 0700")
    for name in (
        "postgres-password",
        "cursor-key",
        "notification-token",
        "viewer-password",
        "operator-password",
        "administrator-password",
    ):
        if not (path / name).exists():
            write_private(path / name, secrets.token_hex(32).encode())
    realm = dict(
        realm="medical-iot",
        enabled=True,
        sslRequired="none",
        accessTokenLifespan=300,
        roles={"realm": [{"name": r} for r in ("viewer", "operator", "administrator")]},
        clients=[
            dict(
                clientId="medical-iot-api",
                protocol="openid-connect",
                publicClient=True,
                directAccessGrantsEnabled=True,
                standardFlowEnabled=False,
                protocolMappers=[
                    dict(
                        name="api-audience",
                        protocol="openid-connect",
                        protocolMapper="oidc-audience-mapper",
                        config={
                            "included.client.audience": "medical-iot-api",
                            "access.token.claim": "true",
                            "id.token.claim": "false",
                        },
                    )
                ],
            )
        ],
        users=[
            dict(
                username=r,
                enabled=True,
                emailVerified=True,
                firstName="Local",
                lastName=r,
                email=r + "@example.invalid",
                realmRoles=[r],
                credentials=[
                    dict(
                        type="password",
                        value=(path / (r + "-password")).read_text(),
                        temporary=False,
                    )
                ],
            )
            for r in ("viewer", "operator", "administrator")
        ],
    )
    if not (path / "realm.json").exists():
        write_private(path / "realm.json", json.dumps(realm).encode())
    with psycopg.connect(database_url(owner=True)) as conn:
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='api_reader'").fetchone():
            conn.execute("CREATE ROLE api_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE")
        conn.execute(
            sql.SQL("ALTER ROLE api_reader PASSWORD {}").format(
                sql.Literal((path / "postgres-password").read_text())
            )
        )
        conn.execute("GRANT USAGE ON SCHEMA registry,telemetry,health,notifications TO api_reader")
        conn.execute(
            "GRANT SELECT ON registry.devices,telemetry.events,telemetry.event_keys,"
            "health.device_state,notifications.incidents TO api_reader"
        )
        conn.execute("GRANT SELECT,INSERT,DELETE ON notifications.requests TO notifications_worker")


def postgres_url():
    return psycopg.conninfo.make_conninfo(
        host="127.0.0.1",
        port=15432,
        dbname="registry",
        user="api_reader",
        password=(runtime() / "postgres-password").read_text(),
    )


def save_token(role, token):
    if role not in ("viewer", "operator", "administrator"):
        raise ValueError("Unknown local role")
    directory = runtime()
    with tempfile.NamedTemporaryFile(mode="w", dir=directory, delete=False) as temporary:
        temporary.write(token)
    Path(temporary.name).replace(directory / (role + "-token"))
