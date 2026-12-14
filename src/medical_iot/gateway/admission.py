"""One sequential admission worker: validate, authorize, append, then MQTT ACK."""

from collections import Counter

import psycopg

from medical_iot.contracts.events import EventValidationError
from medical_iot.gateway.local import registry_url
from medical_iot.gateway.validation import observation
from medical_iot.monitoring import report


async def registered(identity: str) -> bool:
    # One short, bounded read per packet; no stale authorization cache.
    async with await psycopg.AsyncConnection.connect(registry_url()) as connection:
        cursor = await connection.execute(
            "SELECT status FROM registry.devices WHERE device_id=%s", (identity,)
        )
        row = await cursor.fetchone()
        return row is not None and row[0] in ("active", "rotating")


class Admission:
    def __init__(self, buffer, active=registered):
        self.buffer, self.active = buffer, active
        self.counts = Counter()

    async def handle(self, packet, ack):
        try:
            if packet.qos != 1:
                raise EventValidationError("QOS_INVALID")
            if packet.retain and packet.topic.endswith("/events"):
                raise EventValidationError("RETAINED_EVENT")
            stream, record = observation(packet.topic, packet.payload, packet.received)
            if not await self.active(record["authenticated_device_id"]):
                raise EventValidationError("DEVICE_DISABLED")
        except EventValidationError as exc:
            # Poison traffic must not loop forever in the MQTT session. Count reasons
            # without logging raw payloads; do not fabricate a database commit receipt.
            self.counts["rejected_" + exc.code] += 1
            report("gateway", "rejected")
            if packet.qos == 1:
                ack(packet)
            return
        try:
            await self.buffer.append(stream, record)
        except Exception:
            report("gateway", "failed")
            raise
        report("gateway", "enqueued")
        self.counts["enqueued"] += 1
        ack(packet)  # On timeout/error before this line the subscription ACK is withheld.
        self.counts["acknowledged"] += 1
