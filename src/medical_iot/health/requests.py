"""Transactional, actor-scoped acknowledgement requests owned by notifications."""

import hashlib
import json
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from psycopg.types.json import Jsonb

from medical_iot.api.auth import ApiError
from medical_iot.health.incidents import Incidents


class Requests(Incidents):
    def acknowledge_request(self, incident, actor, key, comment=""):
        incident, key = UUID(incident), UUID(key)
        if not 1 <= len(actor) <= 100 or not actor.isprintable() or len(comment) > 256:
            raise ValueError("Invalid acknowledgement")
        route = f"ack:{incident}"
        digest = hashlib.sha256(
            json.dumps({"comment": comment}, sort_keys=True).encode()
        ).hexdigest()
        with self.connect() as conn:
            # Serialize request admission, capacity and same-key retries in this local profile.
            conn.execute("SELECT pg_advisory_xact_lock(7009)")
            conn.execute(
                "DELETE FROM notifications.requests WHERE created_at<now()-interval '24 hours'"
            )
            prior = conn.execute(
                "SELECT * FROM notifications.requests WHERE actor=%s AND route=%s AND key=%s",
                (actor, route, key),
            ).fetchone()
            if prior:
                if prior["digest"] != digest:
                    raise ApiError("IDEMPOTENCY_CONFLICT", 409)
                return prior["response"]
            if (
                conn.execute("SELECT count(*) AS n FROM notifications.requests").fetchone()["n"]
                >= 100000
            ):
                raise ApiError("REQUEST_CAPACITY", 503)
            row = conn.execute(
                "SELECT * FROM notifications.incidents WHERE incident_id=%s FOR UPDATE", (incident,)
            ).fetchone()
            if row is None:
                raise ApiError("NOT_FOUND", 404)
            if row["resolved_at"] is not None:
                raise ApiError("INCIDENT_RESOLVED", 409)
            if row["acknowledged_at"] is None:
                row = conn.execute(
                    """UPDATE notifications.incidents SET acknowledged_at=clock_timestamp(),
                    acknowledged_by=%s WHERE incident_id=%s RETURNING *""",
                    (actor, incident),
                ).fetchone()
                self.audit(conn, incident, "acknowledged", row["acknowledged_at"], actor)
            response = jsonable_encoder(row)
            conn.execute(
                """INSERT INTO notifications.requests(actor,route,key,digest,response,comment)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                (actor, route, key, digest, Jsonb(response), comment),
            )
            return response
