"""One PostgreSQL transaction owns immutable events, ordering and publication intent."""

import hashlib
import json
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Lock

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from medical_iot.contracts.events import (
    EventValidationError,
    canonical_uuid,
    device_identity,
    utc_timestamp,
    validate_event,
)
from medical_iot.registry.store import LOCK

FIELDS = {
    "payload",
    "authenticated_device_id",
    "topic",
    "received_at",
    "broker_shard",
    "ingress_id",
}


class CapacityError(RuntimeError):
    """Fail closed while preserving source and pending Redis data."""


def reserve(conn, *, events=0, size=0, rejections=0, outbox=0):
    row = conn.execute(
        """
        UPDATE telemetry.budget SET events=events+%s,payload_bytes=payload_bytes+%s,
            rejections=rejections+%s,outbox=outbox+%s
        WHERE singleton AND events+%s<=100000 AND payload_bytes+%s<=67108864
            AND rejections+%s<=10000 AND outbox+%s<=200000 RETURNING singleton
        """,
        (events, size, rejections, outbox, events, size, rejections, outbox),
    ).fetchone()
    if row is None:
        raise CapacityError("TELEMETRY_CAPACITY")


def intent(conn, kind, identity, event_id, digest, payload, *, repeat=False):
    row = conn.execute(
        """SELECT outbox_id FROM telemetry.outbox
        WHERE kind=%s AND device_id=%s AND event_id=%s AND digest=%s""",
        (kind, identity, event_id, digest),
    ).fetchone()
    if row:
        if repeat:
            conn.execute(
                """UPDATE telemetry.outbox SET revision=revision+1,delivered_at=NULL,
                lease_token=NULL,lease_until=NULL,payload=%s WHERE outbox_id=%s""",
                (Jsonb(payload), row["outbox_id"]),
            )
    else:
        reserve(conn, outbox=1)
        conn.execute(
            """INSERT INTO telemetry.outbox(kind,device_id,event_id,digest,payload)
            VALUES (%s,%s,%s,%s,%s)""",
            (kind, identity, event_id, digest, Jsonb(payload)),
        )


class Store:
    def __init__(self, url, *, reuse=False):
        self.url = url

        self._reuse = reuse
        self._lock = Lock()
        self._session = None

    def connect(self):
        return self._transaction() if self._reuse else self._open()

    def close(self):
        with self._lock:
            if self._session is not None:
                self._session.close()
                self._session = None

    @contextmanager
    def _transaction(self):
        # A cancelled to_thread call may still be running during shutdown.
        # Keep the transaction and connection lifecycle under the same lock.
        with self._lock:
            if self._session is None or self._session.closed:
                self._session = self._open()
                self._session.autocommit = True
            try:
                with self._session.transaction():
                    yield self._session
            except psycopg.Error:
                self._session.close()
                raise

    def _open(self):
        return psycopg.connect(
            self.url,
            row_factory=dict_row,
            connect_timeout=3,
            options="-c statement_timeout=5000 -c lock_timeout=3000 -c transaction_timeout=30000",
        )

    def reject(self, conn, digest, reason, identity=None, event_id=None):
        # Serialize bounded rejection accounting and same-digest upserts.
        conn.execute("SELECT singleton FROM telemetry.budget WHERE singleton FOR UPDATE")
        existing = conn.execute(
            "SELECT 1 FROM telemetry.quarantine WHERE digest=%s AND reason=%s", (digest, reason)
        ).fetchone()
        if not existing:
            reserve(conn, rejections=1)
            conn.execute(
                """INSERT INTO telemetry.quarantine(digest,reason,device_id,event_id)
                VALUES (%s,%s,%s,%s)""",
                (digest, reason, identity, event_id),
            )
        if identity and event_id:
            intent(
                conn,
                "receipt",
                identity,
                event_id,
                digest,
                {
                    "schema_version": 1,
                    "device_id": identity,
                    "event_id": event_id,
                    "result": "rejected",
                    "reason_code": reason,
                },
                repeat=True,
            )
        return reason

    def process(self, record):
        wire = json.dumps(record, sort_keys=True, separators=(",", ":")).encode()
        digest = hashlib.sha256(wire).hexdigest()
        identity = event_id = None
        error = None
        try:
            if len(wire) > 32768 or not isinstance(record, dict) or set(record) != FIELDS:
                raise ValueError("Invalid ingress envelope")
            identity = device_identity(record["authenticated_device_id"])
            if record["topic"] != f"medical/v1/devices/{identity}/events":
                identity = None
                raise ValueError("Untrusted topic")
            utc_timestamp(record["received_at"])
            canonical_uuid(record["ingress_id"])
            if record["broker_shard"] != "local-stage4":
                identity = None
                raise ValueError("Unknown broker")
            event = validate_event(record["payload"], expected_device_id=identity)
            event_id = event.event_id
            if max(event.sequence, event.boot_sequence) > 9223372036854775807:
                raise EventValidationError("SCHEMA_INVALID")
            canonical = event.model_dump_json()
            digest = hashlib.sha256(canonical.encode()).hexdigest()
        except EventValidationError as exc:
            error = exc.code
        except ValueError, TypeError, KeyError, AttributeError, RecursionError:
            error = "SCHEMA_INVALID"
        with self.connect() as conn:
            if error:
                return self.reject(conn, digest, error, identity, event_id)
            # Registry mutations take the exclusive counterpart; registration cannot
            # change between this check and transaction commit.
            conn.execute("SELECT pg_advisory_xact_lock_shared(%s)", (LOCK,))
            conn.execute("SELECT pg_advisory_xact_lock(7007,%s)", (int(identity[5:]),))
            status = conn.execute(
                "SELECT status FROM registry.devices WHERE device_id=%s", (identity,)
            ).fetchone()
            existing = conn.execute(
                """SELECT digest,committed_at FROM telemetry.event_keys
                WHERE device_id=%s AND event_id=%s""",
                (identity, event_id),
            ).fetchone()
            if existing and existing["digest"] != digest:
                return self.reject(conn, digest, "EVENT_CONFLICT", identity, event_id)
            if not existing:
                if not status or status["status"] not in ("active", "rotating"):
                    return self.reject(conn, digest, "DEVICE_DISABLED", identity, event_id)
                try:
                    validate_event(
                        record["payload"],
                        expected_device_id=identity,
                        received_at=datetime.fromisoformat(record["received_at"]),
                    )
                    validate_event(
                        record["payload"],
                        expected_device_id=identity,
                        received_at=datetime.now(UTC),
                    )
                except EventValidationError as exc:
                    return self.reject(conn, digest, exc.code, identity, event_id)
                boot = conn.execute(
                    """SELECT boot_id FROM telemetry.boots
                    WHERE device_id=%s AND boot_sequence=%s""",
                    (identity, event.boot_sequence),
                ).fetchone()
                sequence = conn.execute(
                    """SELECT event_id FROM telemetry.sequences
                    WHERE device_id=%s AND boot_sequence=%s AND sequence=%s""",
                    (identity, event.boot_sequence, event.sequence),
                ).fetchone()
                if (boot and str(boot["boot_id"]) != event.boot_id) or sequence:
                    return self.reject(conn, digest, "EVENT_CONFLICT", identity, event_id)
                reserve(conn, events=1, size=len(canonical.encode()))
                conn.execute(
                    """INSERT INTO telemetry.boots VALUES (%s,%s,%s)
                    ON CONFLICT DO NOTHING""",
                    (identity, event.boot_sequence, event.boot_id),
                )
                conn.execute(
                    "INSERT INTO telemetry.sequences VALUES (%s,%s,%s,%s)",
                    (identity, event.boot_sequence, event.sequence, event_id),
                )
                existing = conn.execute(
                    """INSERT INTO telemetry.event_keys
                    (device_id,event_id,digest) VALUES (%s,%s,%s) RETURNING committed_at""",
                    (identity, event_id, digest),
                ).fetchone()
                conn.execute(
                    "INSERT INTO telemetry.events VALUES (%s,%s,%s,%s)",
                    (identity, event_id, Jsonb(json.loads(canonical)), Jsonb(record)),
                )
                intent(
                    conn,
                    "domain",
                    identity,
                    event_id,
                    digest,
                    {
                        "schema_version": 1,
                        "device_id": identity,
                        "event_id": event_id,
                        "payload": json.loads(canonical),
                        "received_at": record["received_at"],
                        "committed_at": existing["committed_at"].isoformat().replace("+00:00", "Z"),
                    },
                )
            intent(
                conn,
                "receipt",
                identity,
                event_id,
                digest,
                {
                    "schema_version": 1,
                    "device_id": identity,
                    "event_id": event_id,
                    "result": "committed",
                    "committed_at": existing["committed_at"].isoformat().replace("+00:00", "Z"),
                },
                repeat=True,
            )
            return "committed"
