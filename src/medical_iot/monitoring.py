"""Loss-tolerant local observations. Durable accounting stays with the owners."""

import asyncio
import json
import os
import socket
import time
from datetime import UTC, datetime

from prometheus_client import Counter, Gauge, Histogram, start_http_server

OUTCOMES = {
    "simulator": ("generated", "committed", "rejected", "expired", "overflow"),
    "gateway": ("enqueued", "rejected", "failed"),
    "processor": ("committed", "rejected", "failed"),
    "health": ("processed", "retry"),
    "notifications": ("processed", "retry"),
    "api": ("ok", "denied", "invalid", "failed"),
}
ADDRESS = (os.getenv("IOT_SIGNAL_HOST", "127.0.0.1"), 19101)


def report(service, outcome, count=1, duration=None):
    if not count or os.getenv("IOT_MONITOR") != "1":
        return
    try:
        # Never wait for monitoring or retry a datagram in the delivery path.
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.setblocking(False)
            sock.sendto(json.dumps([service, outcome, count, duration]).encode(), ADDRESS)
    except OSError:
        pass


class Signals:
    def __init__(self, registry):
        self.events = Counter(
            "iot_events", "Observed operations", ["service", "outcome"], registry=registry
        )
        self.latency = Histogram(
            "iot_duration_seconds", "Operation duration", ["service"], registry=registry
        )
        self.last = {}
        for service, outcomes in OUTCOMES.items():
            for outcome in outcomes:
                self.events.labels(service, outcome)
        for service in ("processor", "api"):
            self.latency.labels(service)

    def accept(self, raw):
        try:
            service, outcome, count, duration = json.loads(raw)
            if (
                outcome not in OUTCOMES[service]
                or type(count) is not int
                or not 1 <= count <= 100000000
            ):
                return
            if duration is not None:
                if (
                    service not in ("processor", "api")
                    or type(duration) not in (int, float)
                    or not 0 <= duration <= 86400
                ):
                    return
                self.latency.labels(service).observe(duration)
        except ValueError, TypeError, KeyError, RecursionError:
            return
        self.events.labels(service, outcome).inc(count)
        key = (service, outcome)
        now = time.monotonic()
        if now - self.last.get(key, float("-inf")) >= 5:
            self.last[key] = now
            level = (
                "warning"
                if outcome
                in ("expired", "overflow", "failed", "retry", "denied", "invalid", "rejected")
                else "info"
            )
            print(
                json.dumps(
                    dict(
                        timestamp=datetime.now(UTC).isoformat(),
                        level=level,
                        service=service,
                        reason=outcome,
                        count=count,
                    )
                ),
                flush=True,
            )


async def receive(signals):
    loop = asyncio.get_running_loop()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(ADDRESS)
        sock.setblocking(False)
        while True:
            raw, _ = await loop.sock_recvfrom(sock, 257)
            if len(raw) <= 256:
                signals.accept(raw)
            await asyncio.sleep(0)


async def main():
    from prometheus_client import REGISTRY

    from medical_iot.api.local import postgres_url
    from medical_iot.api.queries import Queries
    from medical_iot.gateway.local import redis_client

    signals = Signals(REGISTRY)
    fleet = Gauge("iot_devices", "Health snapshots", ["state"])
    backlog = Gauge("iot_stream_entries", "Retained entries", ["stream"])
    pressure = Gauge("iot_stream_utilization_ratio", "Default capacity used", ["stream"])
    up = Gauge("iot_probe_success", "Last collection succeeded", ["dependency"])
    start_http_server(19100, addr="0.0.0.0" if os.getenv("IOT_DEMO") == "1" else "127.0.0.1")
    async with asyncio.TaskGroup() as group, redis_client() as client:
        group.create_task(receive(signals))
        while True:
            try:
                for name in ("ingress", "status"):
                    key = name + ":v1"
                    n = await client.xlen(key)
                    size = int(await client.get(key + ":bytes") or 0)
                    backlog.labels(name).set(n)
                    pressure.labels(name).set(max(n / 100000, size / 268435456))
                up.labels("redis").set(1)
            except Exception:
                up.labels("redis").set(0)
            try:
                health = (await asyncio.to_thread(Queries(postgres_url(), os.urandom(32)).summary))[
                    "health"
                ]
                for state in ("observed", "online", "offline"):
                    fleet.labels(state).set(health[state])
                up.labels("postgres").set(1)
            except Exception:
                up.labels("postgres").set(0)
            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main())
