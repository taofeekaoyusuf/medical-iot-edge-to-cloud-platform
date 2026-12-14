"""Single-owner bounded SQLite source spool; only application receipts retire events."""

import fcntl
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

from medical_iot.contracts.events import (
    canonical_uuid,
    device_identity,
    unique_object,
    utc_timestamp,
    validate_event,
)
from medical_iot.monitoring import report

REASONS = {
    "SCHEMA_INVALID",
    "EVENT_TOO_OLD",
    "IDENTITY_MISMATCH",
    "DEVICE_DISABLED",
    "EVENT_CONFLICT",
    "CLOCK_INVALID",
}


class Spool:
    """Full-sync rollback journaling bounds disk use without an accumulating WAL.

    The directory belongs to one worker. Its lock prevents competing generators
    from reusing boot/sequence state; configuration is immutable across restarts.
    """

    def __init__(
        self,
        directory: Path,
        devices: list[str],
        seed: int,
        *,
        max_events: int = 10000,
        max_bytes: int = 64 * 1024 * 1024,
    ):
        if not 1 <= max_events <= 10000 or not 1 <= max_bytes <= 64 * 1024 * 1024:
            raise ValueError("Spool limits exceed local profile")
        if not devices or len(set(devices)) != len(devices):
            raise ValueError("Unique nonempty device range required")
        for identity in devices:
            device_identity(identity)
        if directory.is_symlink():
            raise ValueError("Spool directory cannot be a symlink")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        if directory.stat().st_mode & 0o077:
            raise ValueError("Spool directory must have mode 0700")
        self.lock = os.open(
            directory / "worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            os.close(self.lock)
            raise RuntimeError("Worker spool already in use") from exc
        self.db = None
        try:
            path = directory / "spool.sqlite"
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            os.close(fd)
            self.db = sqlite3.connect(path)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA synchronous=FULL")
            # 128 MiB database ceiling; rollback journal may temporarily add another 128 MiB.
            self.db.execute("PRAGMA max_page_count=32768")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS config (value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS boots (device TEXT PRIMARY KEY, boot INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id TEXT PRIMARY KEY, device TEXT NOT NULL, payload BLOB NOT NULL,
                    generated REAL NOT NULL, next_attempt REAL NOT NULL, kind TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS due_events ON events(device,next_attempt,generated);
                CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER NOT NULL);
            """)
            self.devices = devices
            self.max_events, self.max_bytes = max_events, max_bytes
            config = json.dumps([devices, seed, max_events, max_bytes])
            existing = self.db.execute("SELECT value FROM config").fetchone()
            if existing and existing[0] != config:
                raise ValueError("Worker configuration differs from persisted configuration")
            with self.db:
                if not existing:
                    self.db.execute("INSERT INTO config VALUES (?)", (config,))
            self._booted = False
        except BaseException:
            self.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        if self.db is not None:
            self.db.close()
        os.close(self.lock)

    def count(self, name: str, amount: int = 1):
        self.db.execute(
            "INSERT INTO counters VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=value+?",
            (name, amount, amount),
        )

    def boots(self) -> dict[str, int]:
        if self._booted:
            raise RuntimeError("Boots already allocated for this worker")
        with self.db:
            for identity in self.devices:
                self.db.execute(
                    "INSERT INTO boots VALUES (?,1) ON CONFLICT(device) DO UPDATE SET boot=boot+1",
                    (identity,),
                )
        self._booted = True
        return dict(self.db.execute("SELECT device,boot FROM boots"))

    def stats(self) -> dict[str, int]:
        result = dict.fromkeys(("overflow", "expired", "committed", "rejected", "attempts"), 0)
        result.update(dict(self.db.execute("SELECT name,value FROM counters")))
        row = self.db.execute(
            "SELECT count(*),coalesce(sum(length(payload)),0) FROM events"
        ).fetchone()
        result.update(pending=row[0], pending_bytes=row[1])
        return result

    def put(self, payload: bytes, now: float) -> bool:
        event = validate_event(payload)
        if event.device_id not in self.devices:
            raise ValueError("Event is outside this worker's range")
        with self.db:
            existing = self.db.execute(
                "SELECT payload FROM events WHERE id=?", (event.event_id,)
            ).fetchone()
            if existing:
                if existing[0] != payload:
                    raise ValueError("Event identity reused with changed content")
                return True
            stats = self.stats()
            if (
                stats["pending"] >= self.max_events
                or stats["pending_bytes"] + len(payload) > self.max_bytes
            ):
                self.count("overflow")
                report("simulator", "overflow")
                return False
            generated = datetime.fromisoformat(event.timestamp).timestamp()
            self.db.execute(
                "INSERT INTO events VALUES (?,?,?,?,?,?)",
                (event.event_id, event.device_id, payload, generated, now, event.event_type),
            )
        report("simulator", "generated")
        return True

    def expire(self, now: float) -> int:
        with self.db:
            changed = self.db.execute(
                "DELETE FROM events WHERE generated < ?", (now - 86400,)
            ).rowcount
            self.count("expired", changed)
        report("simulator", "expired", changed)
        return changed

    def due(self, identity: str, now: float, limit: int = 10) -> list[sqlite3.Row]:
        if not 1 <= limit <= 100:
            raise ValueError("Replay batch must fit 1..100")
        # One slot favors a fresh heartbeat; remaining slots drain oldest pending data.
        fresh = self.db.execute(
            """SELECT * FROM events WHERE device=? AND next_attempt<=?
               AND kind='heartbeat' AND generated>=? ORDER BY generated DESC LIMIT 1""",
            (identity, now, now - 90),
        ).fetchall()
        other = self.db.execute(
            """SELECT * FROM events WHERE device=? AND next_attempt<=? AND id!=?
               ORDER BY generated,id LIMIT ?""",
            (identity, now, fresh[0]["id"] if fresh else "", limit - len(fresh)),
        ).fetchall()
        return [*fresh, *other]

    def attempt(self, event_id: str, now: float):
        with self.db:
            self.db.execute("UPDATE events SET next_attempt=? WHERE id=?", (now + 60, event_id))
            self.count("attempts")

    def receipt(self, topic: str, payload: bytes, *, retained: bool = False) -> bool:
        try:
            if retained or len(payload) > 8192:
                return False
            data = json.loads(payload, object_pairs_hook=unique_object)
            if not isinstance(data, dict):
                return False
            base = {"schema_version", "device_id", "event_id", "result"}
            if type(data["schema_version"]) is not int or data["schema_version"] != 1:
                return False
            device_identity(data["device_id"])
            canonical_uuid(data["event_id"])
            if topic != f"medical/v1/devices/{data['device_id']}/receipts":
                return False
            if data["result"] == "committed":
                if set(data) != base | {"committed_at"}:
                    return False
                utc_timestamp(data["committed_at"])
                counter = "committed"
            elif data["result"] == "rejected":
                if set(data) != base | {"reason_code"} or data["reason_code"] not in REASONS:
                    return False
                counter = "rejected"
            else:
                return False
        except ValueError, TypeError, KeyError, AttributeError, RecursionError:
            return False
        with self.db:
            removed = self.db.execute(
                "DELETE FROM events WHERE id=? AND device=?", (data["event_id"], data["device_id"])
            ).rowcount
            if removed:
                self.count(counter)
                if counter == "rejected":
                    self.count("rejected_" + data["reason_code"])
        if removed:
            report("simulator", counter)
        return bool(removed)
