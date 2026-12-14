"""Verify fresh data across the real HTTP, MQTT, spool and storage boundaries."""

import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx


def snapshot():
    with closing(sqlite3.connect("file:.local/spool/spool.sqlite?mode=ro", uri=True)) as db:
        counters = dict(db.execute("SELECT name,value FROM counters"))
        return counters.get("committed", 0), {row[0] for row in db.execute("SELECT id FROM events")}


def stamp():
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def check(compose, module, recovery):
    # Cold Keycloak can serve discovery before its first token request completes.
    for attempt in range(3):
        try:
            module("api", "token", "--role", "viewer")
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(3)
    token = Path(".local/api/viewer-token").read_text().strip()
    url = "http://127.0.0.1:18083/v1/devices/PUMP-00001"
    with httpx.Client(timeout=10, trust_env=False) as client:
        if client.get(url).status_code != 401:
            raise RuntimeError("Unexpected unauthenticated device response")
        client.headers["Authorization"] = "Bearer " + token
        client.get(url).raise_for_status()
        required = set()
        if recovery:
            compose("stop", "processor")
        try:
            start = stamp()
            before, old = snapshot()
            if recovery:
                for _ in range(45):
                    time.sleep(1)
                    required = snapshot()[1] - old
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
            result = client.get(
                url + "/telemetry", params={"from": start, "to": stamp(), "limit": 200}
            )
            rows = result.raise_for_status().json()["items"]
            ids = {row["event_id"] for row in rows}
            committed, pending = snapshot()
            health = client.get(url + "/health")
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
