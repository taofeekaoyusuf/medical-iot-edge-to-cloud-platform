from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from medical_iot.api.auth import ApiError
from medical_iot.health.incidents import Incidents
from medical_iot.health.local import postgres_url
from medical_iot.health.requests import Requests
from medical_iot.health.store import Store
from tests.health.test_store import commit
from tests.processor.test_store import registered  # noqa: F401
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.processor


def test_ack_requests_are_atomic_scoped_and_audited(registered):  # noqa: F811
    item, now = commit(registered)
    Store(postgres_url()).process(item, now=now)
    incidents = Incidents(postgres_url("notifications"))
    incidents.once(device_id=registered)
    incident = str(incidents.list(registered)[0]["incident_id"])
    service = Requests(postgres_url("notifications"))
    key = str(uuid4())
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda _: service.acknowledge_request(incident, "oidc:alice", key, "seen"), range(2)
            )
        )
    assert results[0] == results[1]
    assert results[0]["acknowledged_by"] == "oidc:alice" and results[0]["resolved_at"] is None
    with pytest.raises(ApiError) as error:
        service.acknowledge_request(incident, "oidc:alice", key, "changed")
    assert error.value.status == 409
    service.acknowledge_request(incident, "oidc:bob", key, "other actor")
    with service.connect() as conn:
        assert (
            conn.execute(
                "SELECT count(*) AS n FROM notifications.requests WHERE key=%s", (key,)
            ).fetchone()["n"]
            == 2
        )
        assert (
            conn.execute(
                "SELECT count(*) AS n FROM notifications.audit "
                "WHERE incident_id=%s AND action='acknowledged'",
                (incident,),
            ).fetchone()["n"]
            == 1
        )


def test_ack_request_failure_rolls_back(registered, monkeypatch):  # noqa: F811
    item, now = commit(registered)
    Store(postgres_url()).process(item, now=now)
    service = Requests(postgres_url("notifications"))
    service.once(device_id=registered)
    incident = str(service.list(registered)[0]["incident_id"])
    key = str(uuid4())

    def fail(*args):
        raise RuntimeError("injected audit failure")

    monkeypatch.setattr(service, "audit", fail)
    with pytest.raises(RuntimeError):
        service.acknowledge_request(incident, "oidc:alice", key, "seen")
    assert service.list(registered)[0]["acknowledged_at"] is None
    with service.connect() as conn:
        assert (
            conn.execute("SELECT 1 FROM notifications.requests WHERE key=%s", (key,)).fetchone()
            is None
        )
