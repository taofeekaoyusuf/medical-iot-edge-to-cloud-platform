"""Measure deterministic identity generation separately from any socket tests."""

import json
import time
from datetime import UTC, datetime
from pathlib import Path

import psutil

from medical_iot.simulator.runner import manifest

OUT = Path("artifacts/stage13")


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    for count in (100, 1000, 5000, 25000, 50000):
        start = time.perf_counter()
        result = manifest(1, count, 60, 42, datetime(2026, 1, 1, tzinfo=UTC))
        result.update(
            elapsed_seconds=round(time.perf_counter() - start, 3),
            final_rss_bytes=psutil.Process().memory_info().rss,
        )
        if result["events"] != count * 9:
            raise RuntimeError("Unexpected event schedule")
        (OUT / f"offline-{count}.json").write_text(json.dumps(result, indent=2) + "\n")
        print(count, result["events"], result["elapsed_seconds"], flush=True)


if __name__ == "__main__":
    main()
