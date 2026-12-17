"""Host orchestration keeps Docker control outside the application containers."""

import os
import shutil
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / ".local/stage11"
CONFIG = ROOT / "demo/compose.yaml"
LOCAL = WORK / ".local"


def compose(*args, capture=False):
    return subprocess.run(
        ["docker", "compose", "-f", str(CONFIG), *args],
        check=True,
        stdout=subprocess.PIPE if capture else None,
        timeout=60 if capture else None,
    ).stdout


def module(name, *args):
    subprocess.run([sys.executable, "-m", "medical_iot." + name, *args], check=True)


def up(*options):
    from medical_iot.health import local as health
    from medical_iot.processor import local as processor
    from medical_iot.registry import local
    from medical_iot.registry.pki import Authority, key_bytes, new_csr, write_private
    from medical_iot.registry.store import Registry

    # Existing bootstrap and reconciliation resolve their paths from the working directory.
    location = WORK / "tests/registry"
    location.mkdir(parents=True, exist_ok=True)
    (location / "compose.yaml").write_text(f"name: medical-iot-stage11\ninclude:\n  - {CONFIG}\n")
    shutil.copy(ROOT / "alembic.ini", WORK)
    shutil.copytree(
        ROOT / "migrations",
        WORK / "migrations",
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    directory = local.initialize()
    (directory / "broker/mosquitto.conf").write_text(
        local.BROKER_CONFIG.replace("listener 8883", "listener 18884")
    )
    compose("up", "-d", "--wait", "postgres")
    module("registry", "migrate")
    module("gateway", "init")
    processor.initialize()
    health.initialize()
    module("api", "init")
    devices = LOCAL / "devices"
    devices.mkdir(mode=0o700, exist_ok=True)
    (LOCAL / "spool").mkdir(mode=0o700, exist_ok=True)
    registry = Registry(local.database_url(), Authority.load(directory / "ca"))
    identity = "PUMP-00001"
    if not (devices / (identity + ".pem")).exists():
        key, csr = new_csr(identity)
        write_private(devices / (identity + ".key"), key_bytes(key))
        op = registry.submit(
            "register", identity, {"label": "Local demo", "csr": csr.decode()}, str(uuid4())
        )
        cert = registry.operation(op["operation_id"])["certificate"]
        write_private(devices / (identity + ".pem"), cert.encode())
    compose("up", "-d", "broker", "redis", "oidc", "prometheus", "grafana")
    module("registry", "reconcile")
    module("api", "wait", "--demo")
    compose("up", "-d", "--wait", "--wait-timeout", "240", *options)


if __name__ == "__main__":
    os.umask(0o077)
    os.environ.update(DEMO_UID=str(os.getuid()), DEMO_GID=str(os.getgid()))
    if WORK.resolve() != WORK:
        raise SystemExit("Demo requires a private non-symlink directory")
    WORK.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chdir(WORK)
    action = sys.argv[1]
    if action == "up":
        up()
    elif action == "kind-up":
        up("--scale", "processor=0", "--scale", "health=0", "--scale", "notifications=0")
    elif action in ("smoke", "recover"):
        from check import check

        check(compose, module, action == "recover")
    elif action == "restart":
        import psycopg

        from medical_iot.api.local import postgres_url

        with psycopg.connect(postgres_url()) as conn:
            row = conn.execute(
                "SELECT event_id FROM telemetry.events WHERE device_id='PUMP-00001' LIMIT 1"
            ).fetchone()
        if not row:
            raise SystemExit("Run demo-smoke before checking persistence")
        compose("down")
        up()
        with psycopg.connect(postgres_url()) as conn:
            count = conn.execute(
                "SELECT count(*) FROM telemetry.events "
                "WHERE device_id='PUMP-00001' AND event_id=%s",
                row,
            ).fetchone()[0]
        if count != 1:
            raise SystemExit("Stored event failed persistence check")
        print("Stored event survived full recreation exactly once", flush=True)
        module("api", "wait", "--demo")
    elif action == "down":
        compose("down")
    elif action == "status":
        compose("ps")
    elif action == "reconcile":
        module("registry", "reconcile")
    else:
        raise SystemExit("Unknown action")
