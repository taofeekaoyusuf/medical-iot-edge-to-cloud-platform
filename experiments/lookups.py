"""Authenticated loopback HTTP reads at a scheduled ten requests per second."""

import asyncio
import json
import math
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

import httpx

from medical_iot.api.local import runtime


def inputs():
    token = (runtime() / "viewer-token").read_text().strip()
    ids = sorted(p.stem for p in Path(".local/stage13").glob("*.pem"))
    if not ids:
        raise RuntimeError("Run delivery first")
    return token, ids


async def measure(token, ids):
    async with httpx.AsyncClient(
        base_url="http://127.0.0.1:18083",
        trust_env=False,
        headers={"Authorization": "Bearer " + token},
    ) as client:
        for _ in range(60):
            try:
                if (await client.get("/health/ready")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(0.5)
        else:
            raise TimeoutError("API did not start")
        start = time.monotonic()

        async def lookup(i):
            await asyncio.sleep(max(0, start + i / 10 - time.monotonic()))
            began = time.monotonic()
            name = ids[i % len(ids)]
            try:
                response = await client.get("/v1/devices/" + name)
                status = str(response.status_code)
                if status == "200" and response.json()["device_id"] != name:
                    status = "wrong_identity"
            except httpx.HTTPError:
                status = "transport_error"
            return status, time.monotonic() - began

        results = await asyncio.gather(*(lookup(i) for i in range(100)))
        times = sorted(t for code, t in results if code == "200")
        report = dict(
            outcomes=dict(Counter(code for code, _ in results)),
            elapsed_seconds=round(time.monotonic() - start, 3),
            successful_p95_seconds=times[math.ceil(0.95 * len(times)) - 1] if times else None,
        )
        print(report)
        return report


if __name__ == "__main__":
    subprocess.run([sys.executable, "-m", "medical_iot.api", "token"], check=True)
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "medical_iot.api.app:create_app",
            "--factory",
            "--host",
            "127.0.0.1",
            "--port",
            "18083",
            "--no-access-log",
            "--limit-concurrency",
            "32",
        ]
    )
    try:
        report = asyncio.run(measure(*inputs()))
        Path("artifacts/stage13/lookups.json").write_text(json.dumps(report, indent=2) + "\n")
        if report["outcomes"] != {"200": 100}:
            raise RuntimeError("Incomplete HTTP delivery")
        if server.poll() is not None:
            raise RuntimeError("API process exited early")
    finally:
        server.terminate()
        server.wait(timeout=20)
