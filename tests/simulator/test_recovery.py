import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest

from medical_iot.registry.local import ROOT, runtime
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.runner import Worker
from medical_iot.simulator.spool import Spool
from tests.registry.test_lifecycle import enroll, identity, registry  # noqa: F401

pytestmark = pytest.mark.registry


def test_worker_recovers_from_real_broker_restart(registry, identity, tmp_path):  # noqa: F811
    enroll(registry, identity, tmp_path)
    reconcile(registry)
    with Spool(tmp_path / "worker", [identity], 42) as spool:
        worker = Worker(spool, tmp_path, runtime() / "broker/ca.pem", 42)

        async def scenario():
            async def disrupt():
                await asyncio.sleep(2)
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        "docker",
                        "compose",
                        "-f",
                        str(ROOT / "tests/registry/compose.yaml"),
                        "restart",
                        "broker",
                    ],
                    check=True,
                    capture_output=True,
                )

            task = asyncio.create_task(disrupt())
            try:
                report = await worker.run(seconds=12)
                await task
                return report
            finally:
                if not task.done():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)

        report = asyncio.run(scenario())
        assert report["successful_connections"] >= 2
        assert report["peak_connected_clients"] == 1
        assert report["pending"] >= 4
        assert report["committed"] == 0


def test_killed_cli_preserves_original_events_and_advances_boot(registry, identity, tmp_path):  # noqa: F811
    enroll(registry, identity, tmp_path)
    reconcile(registry)
    spool_path = tmp_path / "killed"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "medical_iot.simulator",
            "run",
            "--first",
            str(int(identity[5:])),
            "--count",
            "1",
            "--seconds",
            "60",
            "--credentials",
            str(tmp_path),
            "--spool",
            str(spool_path),
        ],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=os.environ.copy(),
    )
    original = {}
    try:
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            assert process.poll() is None
            db_path = spool_path / "spool.sqlite"
            if db_path.exists():
                try:
                    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as db:
                        original = dict(db.execute("SELECT id,payload FROM events"))
                        attempts = db.execute(
                            "SELECT value FROM counters WHERE name='attempts'"
                        ).fetchone()
                        if len(original) >= 3 and attempts and attempts[0] >= 3:
                            break
                except sqlite3.OperationalError:
                    pass
            time.sleep(0.05)
        assert len(original) >= 3
        process.kill()
        process.communicate(timeout=5)
        with Spool(spool_path, [identity], 42) as spool:
            report = asyncio.run(
                Worker(spool, tmp_path, runtime() / "broker/ca.pem", 42).run(seconds=2)
            )
            remaining = dict(spool.db.execute("SELECT id,payload FROM events"))
            assert all(remaining[key] == value for key, value in original.items())
            boots = {json.loads(payload)["boot_sequence"] for payload in remaining.values()}
            assert boots == {1, 2}
            assert report["peak_connected_clients"] == 1
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=5)
