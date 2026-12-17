"""Lease publication work without holding a SQL transaction across network I/O."""

from uuid import uuid4

from medical_iot.processor.store import Store


class Outbox:
    def __init__(self, url, *, reuse=False):
        self.store = Store(url, reuse=reuse)

    def claim(self, *, device_id=None, limit=10):
        if not 1 <= limit <= 10:
            raise ValueError("Outbox batch must fit 1..10")
        token = uuid4()
        with self.store.connect() as conn:
            return conn.execute(
                """
                UPDATE telemetry.outbox SET lease_token=%s,
                    lease_until=clock_timestamp()+interval '60 seconds'
                WHERE outbox_id IN (
                    SELECT outbox_id FROM telemetry.outbox
                    WHERE delivered_at IS NULL
                      AND (lease_until IS NULL OR lease_until<clock_timestamp())
                      AND (%s::text IS NULL OR device_id=%s)
                    ORDER BY outbox_id FOR UPDATE SKIP LOCKED LIMIT %s
                ) RETURNING *
                """,
                (token, device_id, device_id, limit),
            ).fetchall()

    def complete(self, row):
        with self.store.connect() as conn:
            return bool(
                conn.execute(
                    """
                UPDATE telemetry.outbox SET delivered_at=clock_timestamp(),
                    lease_until=NULL,lease_token=NULL
                WHERE outbox_id=%s AND lease_token=%s AND revision=%s RETURNING outbox_id
                """,
                    (row["outbox_id"], row["lease_token"], row["revision"]),
                ).fetchone()
            )
