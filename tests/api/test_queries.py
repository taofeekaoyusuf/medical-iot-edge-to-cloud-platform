import pytest

from medical_iot.api.auth import ApiError
from medical_iot.api.local import postgres_url
from medical_iot.api.queries import Queries
from tests.health.test_store import commit
from tests.processor.test_store import registered  # noqa: F401
from tests.registry.test_lifecycle import identity, registry  # noqa: F401

pytestmark = pytest.mark.processor


def test_read_only_pages_and_ingestion(registered):  # noqa: F811
    reader = Queries(postgres_url(), "x" * 64)
    item, now = commit(registered)
    commit(registered, sequence=2, battery=25)
    filters = dict(device_id=registered)
    first = reader.page("alice", "telemetry", filters, 1)
    assert len(first["items"]) == 1 and first["next_cursor"]
    commit(registered, sequence=3)
    second = reader.page("alice", "telemetry", filters, 1, first["next_cursor"])
    assert first["items"][0]["event_id"] != second["items"][0]["event_id"]
    assert second["next_cursor"] is None
    assert reader.one(registered)["battery_level"] == 10
    with pytest.raises(ApiError):
        reader.page("bob", "telemetry", filters, 1, first["next_cursor"])
    with pytest.raises(ApiError):
        reader.page(
            "alice",
            "telemetry",
            dict(
                device_id=registered,
                **{"from": "2026-01-01T00:00:00Z", "to": "2026-02-01T00:00:00Z"},
            ),
        )
    assert "as_of" in reader.summary()


def test_reader_cannot_mutate():
    import psycopg

    reader = Queries(postgres_url(), "x" * 64)
    with reader.connect() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE registry.devices SET status=status WHERE false")
