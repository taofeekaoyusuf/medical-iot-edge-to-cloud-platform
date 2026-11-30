"""Pure deterministic generation, independent of sockets and wall-clock scheduling."""

import hashlib
from datetime import UTC, datetime, timedelta
from uuid import NAMESPACE_URL, uuid5

from medical_iot.contracts.events import EVENT_ADAPTER, device_identity


def identities(first: int, count: int) -> list[str]:
    if (
        type(first) is not int
        or type(count) is not int
        or first < 1
        or count < 1
        or first + count - 1 > 50000
    ):
        raise ValueError("Device range must fit 1..50000")
    return [f"PUMP-{number:05}" for number in range(first, first + count)]


class Device:
    """A fixed event schedule with reproducible synthetic, nonclinical measurements."""

    def __init__(self, identity: str, seed: int, boot: int, start: datetime):
        device_identity(identity)
        if type(boot) is not int or boot < 1 or start.tzinfo is None:
            raise ValueError("Positive persisted boot and aware start time required")
        self.identity, self.seed, self.boot = identity, seed, boot
        self.start = start.astimezone(UTC)
        self.boot_id = str(
            uuid5(NAMESPACE_URL, f"{seed}/{identity}/{boot}/{self.start.isoformat()}")
        )
        self.sequence, self.last_tick = 0, -1

    def generate(self, tick: int, *, online: bool) -> list[bytes]:
        if type(tick) is not int or tick <= self.last_tick:
            raise ValueError("Ticks must increase and start at zero or later")
        self.last_tick = tick
        # Hashing avoids global PRNG state and makes sharding independent of iteration order.
        sample = int.from_bytes(
            hashlib.sha256(f"{self.seed}/{self.identity}/{tick}".encode()).digest()[:4]
        )
        battery = max(0, 100 - (tick // 60) % 101)
        version = f"2.4.{1 + tick // 3600}"
        payloads = []
        if tick % 30 == 0:
            payloads.append(("heartbeat", {"uptime_seconds": tick, "charging": False}))
        if tick % 10 == 0:
            payloads.append(
                (
                    "operational",
                    {
                        "state": "infusing",
                        "rate_ml_per_hour": float(20 + sample % 80),
                        "volume_remaining_ml": float(max(0, 500 - tick // 60)),
                    },
                )
            )
        if tick % 300 == 0:
            payloads.append(
                (
                    "diagnostic",
                    {
                        "code": "BATTERY_LOW" if battery < 20 else "SELF_TEST_OK",
                        "severity": "warning" if battery < 20 else "info",
                        "message": "Synthetic scenario observation",
                    },
                )
            )
        if tick and tick % 3600 == 0:
            payloads.append(
                (
                    "firmware",
                    {
                        "previous_version": f"2.4.{tick // 3600}",
                        "current_version": version,
                        "result": "success",
                    },
                )
            )
        result = []
        for kind, data in payloads:
            self.sequence += 1
            event = EVENT_ADAPTER.validate_python(
                {
                    "schema_version": 1,
                    "event_id": str(uuid5(NAMESPACE_URL, f"{self.boot_id}/{self.sequence}")),
                    "device_id": self.identity,
                    "timestamp": (self.start + timedelta(seconds=tick))
                    .isoformat()
                    .replace("+00:00", "Z"),
                    "boot_id": self.boot_id,
                    "boot_sequence": self.boot,
                    "sequence": self.sequence,
                    "battery_level": battery,
                    "firmware_version": version,
                    "connectivity": "online" if online else "offline",
                    "event_type": kind,
                    "data": data,
                }
            )
            result.append(event.model_dump_json().encode())
        return result
