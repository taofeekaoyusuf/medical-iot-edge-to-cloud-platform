import asyncio
import json
from datetime import UTC, datetime

import pytest

from medical_iot.registry.local import runtime
from medical_iot.registry.reconcile import reconcile
from medical_iot.simulator.runner import Worker, manifest
from medical_iot.simulator.spool import Spool
from tests.registry.test_lifecycle import enroll, identity, registry  # noqa: F401


def test_manifest_has_no_connections_and_stable_hash():
    first = manifest(1, 50000, 1, 42, datetime(2026, 11, 30, tzinfo=UTC))
    assert first == manifest(1, 50000, 1, 42, datetime(2026, 11, 30, tzinfo=UTC))
    assert first["identities"] == 50000
    assert first["events"] == 150000
    assert first["connected_clients"] == 0


@pytest.mark.registry
def test_worker_reconnects_after_scheduled_outage(registry, identity, tmp_path):  # noqa: F811
    enroll(registry, identity, tmp_path)
    reconcile(registry)
    with Spool(tmp_path / "spool", [identity], 42) as spool:
        worker = Worker(spool, tmp_path, runtime() / "broker/ca.pem", 42)
        report = asyncio.run(worker.run(seconds=8, outage_at=2, outage_seconds=2))
        assert report["peak_connected_clients"] == 1
        assert report["connected_clients"] == 0
        assert report["successful_connections"] >= 2
        assert report["pending"] >= 3
        assert report["attempts"] >= 3
        assert report["committed"] == 0
        assert report["threads_added"] == 0
        payloads = spool.db.execute("SELECT payload FROM events").fetchall()
        assert all(json.loads(row[0])["device_id"] == identity for row in payloads)
