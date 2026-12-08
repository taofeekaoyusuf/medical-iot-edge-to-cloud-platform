from concurrent.futures import ThreadPoolExecutor

import pytest

from medical_iot.processor.outbox import Outbox
from medical_iot.processor.store import Store
from medical_iot.registry.local import database_url
from tests.processor.test_store import record, registered  # noqa: F401

pytestmark = pytest.mark.processor


def test_claims_are_exclusive_and_duplicate_regenerates_receipt(registered):  # noqa: F811
    store = Store(database_url(owner=True))
    outbox = Outbox(database_url(owner=True))
    item = record(registered)
    store.process(item)
    with ThreadPoolExecutor(max_workers=2) as pool:
        batches = list(pool.map(lambda _: outbox.claim(device_id=registered), range(2)))
    rows = [r for batch in batches for r in batch]
    assert len(rows) == 2
    assert len({r["outbox_id"] for r in rows}) == 2
    receipt = next(r for r in rows if r["kind"] == "receipt")
    for row in rows:
        assert outbox.complete(row)
    assert not outbox.claim(device_id=registered)
    store.process(item)
    pending = outbox.claim(device_id=registered)
    assert len(pending) == 1 and pending[0]["kind"] == "receipt"
    assert pending[0]["payload"] == receipt["payload"]


def test_new_revision_fences_stale_relay_completion(registered):  # noqa: F811
    store = Store(database_url(owner=True))
    outbox = Outbox(database_url(owner=True))
    item = record(registered)
    store.process(item)
    rows = outbox.claim(device_id=registered)
    receipt = next(r for r in rows if r["kind"] == "receipt")
    store.process(item)
    assert not outbox.complete(receipt)
    pending = outbox.claim(device_id=registered)
    assert len(pending) == 1
    assert pending[0]["revision"] > receipt["revision"]
    assert outbox.complete(pending[0])
