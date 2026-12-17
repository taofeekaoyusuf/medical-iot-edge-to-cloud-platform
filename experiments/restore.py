"""Reconcile a consistent snapshot in a fresh, networkless PostgreSQL container."""

import hashlib
import json
import subprocess
import tempfile
import time
from pathlib import Path

import psycopg
from psycopg import sql

from medical_iot.registry.local import database_url

OUT = Path("artifacts/stage13")
SOURCE = ["docker", "compose", "-f", "tests/registry/compose.yaml"]
TABLES = (
    "registry.devices",
    "registry.credentials",
    "telemetry.events",
    "telemetry.event_keys",
    "telemetry.outbox",
    "health.device_state",
    "notifications.incidents",
)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    images = subprocess.check_output([*SOURCE, "config", "--images"], text=True)
    pg = next(line for line in images.splitlines() if line.startswith("postgres:"))
    started = time.monotonic()
    with tempfile.TemporaryFile() as backup, psycopg.connect(database_url(owner=True)) as db:
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snap = db.execute("SELECT pg_export_snapshot()").fetchone()[0]
        subprocess.run(
            [
                *SOURCE,
                "exec",
                "-T",
                "postgres",
                "pg_dump",
                "-U",
                "registry_owner",
                "-Fc",
                "--snapshot",
                snap,
                "registry",
            ],
            stdout=backup,
            check=True,
            timeout=240,
        )
        size = backup.tell()
        backup.seek(0)
        expected = {}
        for table in TABLES:
            query = sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(*table.split(".")))
            expected[table] = db.execute(query).fetchone()[0]
        if not expected["telemetry.events"]:
            raise RuntimeError("Empty event set")
        query = "SELECT device_id,event_id,digest FROM telemetry.event_keys ORDER BY 1,2"
        digest = hashlib.sha256()
        with db.cursor().copy("COPY (" + query + ") TO STDOUT") as rows:
            for row in rows:
                digest.update(row)
        db.commit()
        restore = time.monotonic()
        target = subprocess.check_output(
            [
                "docker",
                "run",
                "-d",
                "--network",
                "none",
                "--memory",
                "512m",
                "--cpus",
                "1",
                "--tmpfs",
                "/var/lib/postgresql:rw,size=384m",
                "-e",
                "POSTGRES_HOST_AUTH_METHOD=trust",
                pg,
                "-c",
                "listen_addresses=",
            ],
            text=True,
        ).strip()
        try:
            prefix = ["docker", "exec", "-i", target]
            for _ in range(90):
                if (
                    subprocess.run(
                        [*prefix, "pg_isready", "-U", "postgres"], capture_output=True, timeout=15
                    ).returncode
                    == 0
                ):
                    if (
                        subprocess.check_output([*prefix, "cat", "/proc/1/comm"]).strip()
                        == b"postgres"
                    ):
                        break
                time.sleep(1)
            else:
                raise TimeoutError("Restore target did not start")
            subprocess.run(
                [
                    *prefix,
                    "pg_restore",
                    "-U",
                    "postgres",
                    "-d",
                    "postgres",
                    "--no-owner",
                    "--no-acl",
                    "--exit-on-error",
                ],
                stdin=backup,
                check=True,
                timeout=240,
            )

            def read(statement):
                return subprocess.check_output(
                    [
                        *prefix,
                        "psql",
                        "-XAt",
                        "-U",
                        "postgres",
                        "-v",
                        "ON_ERROR_STOP=1",
                        "-c",
                        statement,
                    ],
                    timeout=60,
                )

            actual = {table: int(read("SELECT count(*) FROM " + table)) for table in TABLES}
            restored = hashlib.sha256(read("COPY (" + query + ") TO STDOUT")).hexdigest()
            if actual != expected or restored != digest.hexdigest():
                raise RuntimeError("Snapshot mismatch")
            report = dict(
                snapshot_age_seconds=round(restore - started, 3),
                restore_and_verify_seconds=round(time.monotonic() - restore, 3),
                archive_bytes=size,
                counts=actual,
                identity_digest=restored,
            )
            (OUT / "restore.json").write_text(json.dumps(report, indent=2) + "\n")
            print(report)
        finally:
            subprocess.run(["docker", "rm", "-f", target], check=True, stdout=subprocess.DEVNULL)


if __name__ == "__main__":
    main()
