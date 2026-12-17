"""Verify fresh data across the real HTTP, MQTT, spool and storage boundaries."""

import json
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

# Read in the writer's container so SQLite locks and journals are observed
# through the same filesystem. BEGIN pins both queries to a single snapshot.
SNAPSHOT = """
import json
import sqlite3
from contextlib import closing

with closing(sqlite3.connect("file:.local/spool/spool.sqlite?mode=ro", uri=True, timeout=10)) as db:
    db.execute("BEGIN")
    counters = dict(db.execute("SELECT name,value FROM counters"))
    pending = [row[0] for row in db.execute("SELECT id FROM events")]
    print(json.dumps([counters.get("committed", 0), pending]))
"""


def snapshot(compose):
    raw = compose("exec", "-T", "simulator", "python", "-c", SNAPSHOT, capture=True)
    committed, ids = json.loads(raw)
    return committed, set(ids)


def read(client, url, **kwargs):
    """Retry transient GET failures only. Never accept a denial or missing dependency."""
    for attempt in range(4):
        try:
            response = client.get(url, **kwargs)
            if response.status_code != 503:
                return response
            code = response.json().get("code")
            print(
                "API unavailable",
                code if code in ("IDENTITY_UNAVAILABLE", "DEPENDENCY_UNAVAILABLE") else "503",
                flush=True,
            )
            if attempt == 3:
                response.raise_for_status()
        except httpx.TimeoutException, httpx.NetworkError:
            if attempt == 3:
                raise
        time.sleep(6)


def stamp():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def check(compose, module, recovery):
    # Cold Keycloak can serve discovery before its first token request completes.
    for attempt in range(3):
        try:
            module("api", "token", "--role", "viewer", "--demo")
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(3)
    token = Path(".local/api/viewer-token").read_text().strip()
    url = "http://127.0.0.1:18083/v1/devices/PUMP-00001"
    with httpx.Client(timeout=30, trust_env=False) as client:
        if read(client, url).status_code != 401:
            raise RuntimeError("Unexpected unauthenticated device response")
        client.headers["Authorization"] = "Bearer " + token
        read(client, url).raise_for_status()
        required = set()
        try:
            if recovery:
                compose("stop", "processor")
            start = stamp()
            before, old = snapshot(compose)
            if recovery:
                for _ in range(45):
                    time.sleep(1)
                    required = snapshot(compose)[1] - old
                    if required:
                        break
                if not required:
                    raise RuntimeError("No new pending events during outage")
                print("Pending during outage", len(required), flush=True)
                compose("restart", "redis")
        finally:
            if recovery:
                compose("start", "processor")
        for _ in range(75):
            time.sleep(2)
            result = read(
                client, url + "/telemetry", params={"from": start, "to": stamp(), "limit": 200}
            )
            rows = result.raise_for_status().json()["items"]
            ids = {row["event_id"] for row in rows}
            committed, pending = snapshot(compose)
            health = read(client, url + "/health")
            if (
                ids
                and required <= ids
                and not required & pending
                and committed > before
                and health.status_code == 200
                and health.json()["updated_at"] >= start
            ):
                if len(ids) != len(rows):
                    raise RuntimeError("Duplicate stored event")
                print(
                    "Fresh events",
                    len(ids),
                    "new receipts",
                    committed - before,
                    "recovered",
                    len(required),
                    "health updated",
                )
                return
        raise RuntimeError("Fresh telemetry, health or receipts missing")
