"""Local controller and fixed replay checks for the dedicated kind demonstration."""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT / ".local/stage11")
from medical_iot.api.local import postgres_url  # noqa: E402


def k(*args):
    return subprocess.check_output(
        [
            "kubectl",
            "--kubeconfig",
            str(ROOT / ".local/stage12/config"),
            "--context",
            "kind-medical-iot-12",
            "-n",
            "medical",
            *args,
        ],
        text=True,
        timeout=150,
    ).strip()


def scale(n):
    if n not in (1, 2, 4):
        raise ValueError("Invalid replica count")
    k("scale", "deployment/processor", f"--replicas={n}")
    k("rollout", "status", "deployment/processor", "--timeout=120s")


def metric(query):
    response = httpx.get(
        "http://127.0.0.1:19090/api/v1/query", params={"query": query}, trust_env=False, timeout=5
    ).raise_for_status()
    rows = response.json()["data"]["result"]
    if len(rows) != 1:
        raise RuntimeError("Missing or ambiguous observation")
    return float(rows[0]["value"][1])


def controller(once=False, drain=False):
    # A worker holds at most one processor SQL connection. Keep ten slots in reserve.
    quiet = 0
    deadline = time.monotonic() + 180
    while True:
        backlog = metric(
            'iot_stream_entries{stream="ingress"} and on(instance) '
            'iot_probe_success{dependency="redis"} == 1 and on(instance) up == 1 '
            "and on(instance) (time()-timestamp(up)<20)"
        )
        with psycopg.connect(postgres_url()) as db:
            free = db.execute(
                "SELECT current_setting('max_connections')::int-count(*) FROM pg_stat_activity"
            ).fetchone()[0]
        current = int(k("get", "deploy", "processor", "-o", "jsonpath={.spec.replicas}"))
        quiet = quiet + 1 if backlog < 5 else 0
        target = 4 if backlog >= 100 else 2 if backlog >= 20 else 1
        if target > current and free < 10 + target - current:
            target = current
        if target > current or (quiet >= 3 and current > 1):
            print(
                "backlog", backlog, "free slots", free, "scale", current, "to", target, flush=True
            )
            scale(target)
        if drain and quiet >= 3:
            return
        if drain and time.monotonic() > deadline:
            raise TimeoutError("Backlog did not stabilize")
        if once:
            return
        time.sleep(6)


# Execute through the existing gateway using its constrained Redis account.
REPLAY = """
import asyncio,json,sys,time
from medical_iot.gateway.local import redis_client
from medical_iot.gateway.streams import StreamBuffer
async def run():
    record=json.load(sys.stdin)
    async with redis_client() as client:
        stream=StreamBuffer(client)
        start=time.monotonic()
        for _ in range(int(sys.argv[1])):
            await stream.append('ingress:v1',record)
        lag=await client.xlen('ingress:v1')
        while await client.xlen('ingress:v1'):
            if time.monotonic()-start>180:
                raise TimeoutError('ingress did not drain')
            await asyncio.sleep(.05)
        print(json.dumps([lag,time.monotonic()-start]))
asyncio.run(run())
"""


def batch(n, auto=False):
    with psycopg.connect(postgres_url(), autocommit=True) as db:
        event, record = db.execute(
            "SELECT event_id,ingress FROM telemetry.events "
            "WHERE device_id='PUMP-00001' ORDER BY ingress->>'received_at' DESC LIMIT 1"
        ).fetchone()
        proc = subprocess.Popen(
            [
                "docker",
                "exec",
                "-i",
                "medical-iot-stage11-gateway-1",
                "python",
                "-c",
                REPLAY,
                str(n),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        proc.stdin.write(json.dumps(record))
        proc.stdin.close()
        peak = 0
        while proc.poll() is None:
            peak = max(
                peak,
                db.execute(
                    "SELECT count(*) FROM pg_stat_activity WHERE usename='telemetry_processor'"
                ).fetchone()[0],
            )
            if auto:
                controller(True)
            time.sleep(0.15)
        if proc.returncode:
            raise RuntimeError("Replay failed")
        lag, elapsed = json.loads(proc.stdout.read())
        count = db.execute(
            "SELECT count(*) FROM telemetry.events WHERE event_id=%s", (event,)
        ).fetchone()[0]
        if count != 1:
            raise RuntimeError("Unexpected event count")
        print(
            dict(
                batch=n,
                lag_after_enqueue=lag,
                seconds=round(elapsed, 2),
                per_second=round(n / elapsed, 2),
                peak_sessions=peak,
                stored=count,
            ),
            flush=True,
        )


def verify():
    try:
        for replicas in (1, 2, 4):
            scale(replicas)
            print("replicas", replicas, flush=True)
            batch(100)
        scale(1)
        old = k("get", "pods", "-l", "app=processor", "-o", "jsonpath={.items[0].metadata.name}")
        k("delete", "pod", old, "--timeout=90s")
        k("rollout", "status", "deploy/processor", "--timeout=120s")
        new = k("get", "pods", "-l", "app=processor", "-o", "jsonpath={.items[0].metadata.name}")
        if old == new:
            raise RuntimeError("No replacement")
        print("replaced", old, new, flush=True)
        batch(500, True)
        if int(k("get", "deploy", "processor", "-o", "jsonpath={.spec.replicas}")) < 2:
            raise RuntimeError("No automatic growth observed")
        controller(drain=True)
    finally:
        scale(1)


if __name__ == "__main__":
    if sys.argv[1] == "verify":
        verify()
    elif sys.argv[1] == "watch":
        controller()
