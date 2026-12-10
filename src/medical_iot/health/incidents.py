"""Consume durable transitions in device order; ACK records attention, not recovery."""

from uuid import uuid4

from medical_iot.contracts.events import canonical_uuid, device_identity
from medical_iot.processor.store import Store


class Incidents(Store):
    def audit(self, conn, incident, action, now, actor="health-rule"):
        conn.execute(
            "INSERT INTO notifications.audit VALUES (%s,%s,%s,%s)", (incident, action, now, actor)
        )

    def once(self, *, device_id=None):
        if device_id is not None:
            device_identity(device_id)
        with self.connect() as conn:
            # Skip locked devices, not earlier transitions of the same device.
            row = conn.execute(
                """SELECT o.* FROM health.outbox o
                WHERE delivered_at IS NULL AND (%s::text IS NULL OR device_id=%s)
                  AND NOT EXISTS (SELECT 1 FROM health.outbox earlier
                    WHERE earlier.device_id=o.device_id AND earlier.version<o.version
                      AND earlier.delivered_at IS NULL)
                ORDER BY created_at,device_id LIMIT 1 FOR UPDATE OF o SKIP LOCKED""",
                (device_id, device_id),
            ).fetchone()
            if row is None:
                return False
            now = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            existing = conn.execute(
                """SELECT * FROM notifications.incidents
                WHERE device_id=%s AND resolved_at IS NULL FOR UPDATE""",
                (row["device_id"],),
            ).fetchall()
            active = set(row["conditions"])
            opened = {item["rule"] for item in existing}
            for rule in sorted(active - opened):
                incident = uuid4()
                conn.execute(
                    """INSERT INTO notifications.incidents
                    (incident_id,device_id,rule,opened_at) VALUES (%s,%s,%s,%s)""",
                    (incident, row["device_id"], rule, row["created_at"]),
                )
                self.audit(conn, incident, "opened", now)
            for item in existing:
                if item["rule"] not in active:
                    conn.execute(
                        "UPDATE notifications.incidents SET resolved_at=%s WHERE incident_id=%s",
                        (row["created_at"], item["incident_id"]),
                    )
                    self.audit(conn, item["incident_id"], "resolved", now)
            conn.execute(
                """UPDATE health.outbox SET delivered_at=%s
                WHERE device_id=%s AND version=%s""",
                (now, row["device_id"], row["version"]),
            )
            return True

    def acknowledge(self, incident, actor):
        canonical_uuid(incident)
        if (
            not isinstance(actor, str)
            or not actor.strip()
            or len(actor) > 100
            or not actor.isprintable()
        ):
            raise ValueError("Actor must be printable and 1..100 characters")
        with self.connect() as conn:
            row = conn.execute(
                """UPDATE notifications.incidents
                SET acknowledged_at=clock_timestamp(),acknowledged_by=%s
                WHERE incident_id=%s AND acknowledged_at IS NULL AND resolved_at IS NULL
                RETURNING acknowledged_at""",
                (actor, incident),
            ).fetchone()
            if row:
                self.audit(conn, incident, "acknowledged", row["acknowledged_at"], actor)
            return bool(row)

    def list(self, device_id, *, limit=100):
        device_identity(device_id)
        if not 1 <= limit <= 100:
            raise ValueError("List limit must be 1..100")
        with self.connect() as conn:
            return conn.execute(
                """SELECT * FROM notifications.incidents WHERE device_id=%s
                ORDER BY opened_at DESC,incident_id LIMIT %s""",
                (device_id, limit),
            ).fetchall()
