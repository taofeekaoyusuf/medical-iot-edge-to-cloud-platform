"""Commit ordered snapshots and transition intent together before stream acknowledgement."""

from datetime import datetime, timedelta

from psycopg.types.json import Jsonb

from medical_iot.contracts.events import canonical_uuid, device_identity, utc_timestamp
from medical_iot.gateway.validation import Status, observation
from medical_iot.health.rules import apply_event, apply_status, conditions, expire, initial
from medical_iot.processor.store import CapacityError
from medical_iot.processor.store import Store as Database


class Store(Database):
    def save(self, conn, identity, previous, state, version, now):
        changed = conditions(previous) != conditions(state)
        if changed:
            if not conn.execute("""UPDATE health.budget SET transitions=transitions+1
                WHERE singleton AND transitions<100000 RETURNING singleton""").fetchone():
                raise CapacityError("HEALTH_CAPACITY")
            version += 1
            conn.execute(
                """INSERT INTO health.outbox VALUES (%s,%s,%s,%s,NULL)""",
                (identity, version, Jsonb(conditions(state)), now),
            )
        conn.execute(
            """UPDATE health.device_state SET state=%s,version=%s,updated_at=%s,
                     next_check=%s WHERE device_id=%s""",
            (Jsonb(state), version, now, now + timedelta(seconds=10), identity),
        )

    def process(self, record, *, now=None):
        # Redis is a transport; domain payloads are read back from authoritative SQL.
        identity = device_identity(record.get("device_id") or record.get("authenticated_device_id"))
        status = None
        if "payload" in record and isinstance(record["payload"], str):
            received = datetime.fromisoformat(utc_timestamp(record["received_at"]))
            stream, _ = observation(record["topic"], record["payload"].encode(), received)
            if stream != "status:v1" or record["broker_shard"] != "local-stage4":
                raise ValueError("Invalid status envelope")
            status = Status.model_validate_json(record["payload"])
            if status.device_id != identity:
                raise ValueError("Status identity mismatch")
        else:
            canonical_uuid(record["event_id"])
        with self.connect() as conn:
            now = now or conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            if status and (
                datetime.fromisoformat(status.connected_at) > received + timedelta(seconds=30)
                or received > now + timedelta(seconds=30)
            ):
                raise ValueError("Future status observation")
            conn.execute("SELECT pg_advisory_xact_lock(7008,%s)", (int(identity[5:]),))
            if status is None:
                persisted = conn.execute(
                    """SELECT payload,ingress FROM telemetry.events
                    WHERE device_id=%s AND event_id=%s""",
                    (identity, record["event_id"]),
                ).fetchone()
                if persisted is None:
                    raise ValueError("Uncommitted domain event")
                received = datetime.fromisoformat(persisted["ingress"]["received_at"])
            conn.execute(
                """INSERT INTO health.device_state VALUES (%s,%s,0,%s,%s)
                ON CONFLICT DO NOTHING""",
                (identity, Jsonb(initial(now)), now, now),
            )
            row = conn.execute(
                "SELECT * FROM health.device_state WHERE device_id=%s FOR UPDATE", (identity,)
            ).fetchone()
            previous = row["state"]
            state = (
                apply_status(previous, status.model_dump())
                if status
                else apply_event(previous, persisted["payload"], received, now)
            )
            self.save(conn, identity, previous, expire(state, now), row["version"], now)
        return "processed"

    def sweep(self, *, now=None, limit=100):
        if not 1 <= limit <= 100:
            raise ValueError("Sweep limit must be 1..100")
        with self.connect() as conn:
            now = now or conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            rows = conn.execute(
                """SELECT * FROM health.device_state WHERE next_check<=%s
                ORDER BY next_check LIMIT %s FOR UPDATE SKIP LOCKED""",
                (now, limit),
            ).fetchall()
            for row in rows:
                self.save(
                    conn,
                    row["device_id"],
                    row["state"],
                    expire(row["state"], now),
                    row["version"],
                    now,
                )
            return len(rows)

    def get(self, identity):
        device_identity(identity)
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM health.device_state WHERE device_id=%s", (identity,)
            ).fetchone()
