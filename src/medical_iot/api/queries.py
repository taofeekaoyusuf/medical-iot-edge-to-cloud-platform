"""Read-only bounded queries; keyset order is stable while new rows arrive."""

from datetime import UTC, datetime, timedelta

from medical_iot.api.auth import ApiError
from medical_iot.api.cursors import Cursors
from medical_iot.contracts.events import device_identity, utc_timestamp
from medical_iot.processor.store import Store

DEVICE = """SELECT d.device_id,d.status AS registration_status,d.label,
    t.payload->>'firmware_version' AS firmware_version,
    (t.payload->>'battery_level')::int AS battery_level,
    CASE WHEN (h.state->>'online')::boolean THEN 'online'
         WHEN (h.state->>'offline')::boolean THEN 'offline'
         ELSE 'unknown' END AS connectivity_state,
    CASE WHEN (h.state->>'offline')::boolean THEN 'offline'
         WHEN (h.state->>'battery_low')::boolean OR h.state->'faults'!='[]'::jsonb THEN 'degraded'
         WHEN h.device_id IS NOT NULL AND h.state->>'heartbeat' IS NOT NULL THEN 'healthy'
         ELSE 'unknown' END AS health_state,
    h.updated_at AS last_observed_at,h.version AS state_version,
    t.ingress->>'received_at' AS telemetry_observed_at
    FROM registry.devices d LEFT JOIN health.device_state h USING(device_id)
    LEFT JOIN LATERAL (SELECT payload,ingress FROM telemetry.events e WHERE e.device_id=d.device_id
        ORDER BY (payload->>'boot_sequence')::bigint DESC,(payload->>'sequence')::bigint DESC
        LIMIT 1) t ON true"""
INCIDENT = """SELECT *, CASE WHEN resolved_at IS NOT NULL THEN 'resolved'
    WHEN acknowledged_at IS NOT NULL THEN 'acknowledged' ELSE 'open' END AS state,
    CASE WHEN rule IN ('SENSOR_TEST_FAILED','OCCLUSION_SIMULATED') THEN 'critical'
    ELSE 'warning' END AS severity FROM notifications.incidents"""


class Queries(Store):
    def __init__(self, url, cursor_key):
        super().__init__(url)
        self.cursors = Cursors(cursor_key)

    def one(self, identity, health=False):
        device_identity(identity)
        with self.connect() as conn:
            if health:
                row = conn.execute(
                    "SELECT * FROM health.device_state WHERE device_id=%s", (identity,)
                ).fetchone()
            else:
                row = conn.execute(DEVICE + " WHERE d.device_id=%s", (identity,)).fetchone()
        if row is None:
            raise ApiError("NOT_FOUND", 404)
        return {**row, "as_of": datetime.now(UTC)}

    def page(self, actor, kind, filters, limit=50, cursor=None):
        if not 1 <= limit <= 200:
            raise ApiError("INVALID_LIMIT", 400)
        scope = self.cursors.scope(actor, kind, filters)
        prior = self.cursors.decode(cursor, scope) if cursor else None
        as_of = prior["as_of"] if prior else datetime.now(UTC).isoformat()
        last = prior["last"] if prior else None
        params = []
        if kind == "devices":
            query = "WITH devices AS (" + DEVICE + ") SELECT * FROM devices WHERE true"
            for field in ("health_state", "connectivity_state", "firmware_version"):
                if filters.get(field):
                    query += " AND " + field + "=%s"
                    params.append(filters[field])
            if last:
                query += " AND device_id>%s"
                params.append(last[0])
            query += " ORDER BY device_id"
            keys = ("device_id",)
        elif kind == "telemetry":
            identity = filters["device_id"]
            device_identity(identity)
            end = (
                datetime.fromisoformat(utc_timestamp(filters["to"]))
                if filters.get("to")
                else datetime.fromisoformat(as_of)
            )
            start = (
                datetime.fromisoformat(utc_timestamp(filters["from"]))
                if filters.get("from")
                else end - timedelta(hours=1)
            )
            if (
                start.tzinfo is None
                or end.tzinfo is None
                or not timedelta(0) < end - start <= timedelta(hours=24)
            ):
                raise ApiError("INVALID_TIME_RANGE", 400)
            query = """SELECT e.device_id,e.event_id,e.payload,
                (e.ingress->>'received_at')::timestamptz AS received_at
                FROM telemetry.events e JOIN telemetry.event_keys k USING(device_id,event_id)
                WHERE e.device_id=%s AND (e.ingress->>'received_at')::timestamptz >=%s
                AND (e.ingress->>'received_at')::timestamptz <%s AND k.committed_at<=%s"""
            params = [identity, start, end, as_of]
            if filters.get("event_type"):
                query += " AND e.payload->>'event_type'=%s"
                params.append(filters["event_type"])
            if last:
                query += (
                    " AND ((e.ingress->>'received_at')::timestamptz,e.event_id)"
                    ">(%s::timestamptz,%s::uuid)"
                )
                params.extend(last)
            query += " ORDER BY received_at,e.event_id"
            keys = ("received_at", "event_id")
        elif kind == "notifications":
            query = (
                "WITH incidents AS (" + INCIDENT + ") SELECT * FROM incidents WHERE opened_at<=%s"
            )
            params = [as_of]
            for field in ("device_id", "state", "severity"):
                if filters.get(field):
                    query += " AND " + field + "=%s"
                    params.append(filters[field])
            if last:
                query += " AND (opened_at,incident_id)>(%s::timestamptz,%s::uuid)"
                params.extend(last)
            query += " ORDER BY opened_at,incident_id"
            keys = ("opened_at", "incident_id")
        else:
            raise ValueError("Unknown page kind")
        with self.connect() as conn:
            rows = conn.execute(query + " LIMIT %s", (*params, limit + 1)).fetchall()
        following = None
        if len(rows) > limit:
            rows = rows[:limit]
            following = self.cursors.encode(scope, [str(rows[-1][k]) for k in keys], as_of)
        return dict(items=rows, next_cursor=following, as_of=as_of)

    def summary(self):
        with self.connect() as conn:
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            as_of = conn.execute("SELECT clock_timestamp() AS now").fetchone()["now"]
            devices = conn.execute(
                "SELECT status,count(*) AS count FROM registry.devices GROUP BY status"
            ).fetchall()
            health = conn.execute("""SELECT count(*) AS observed,
                count(*) FILTER(WHERE (state->>'online')::boolean) AS online,
                count(*) FILTER(WHERE (state->>'offline')::boolean) AS offline,
                max(updated_at) AS latest_observation FROM health.device_state""").fetchone()
            return dict(registration=devices, health=health, as_of=as_of)
