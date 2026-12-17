"""Exercise the actual demo observer against a writer holding a transaction."""

import sqlite3
import subprocess
import sys
from contextlib import closing

import httpx
import pytest

from demo import check


def test_spool_snapshot_reads_only_committed_work(tmp_path):
    spool = tmp_path / ".local/spool"
    spool.mkdir(parents=True)

    def compose(*args, capture):
        assert capture and args[:5] == ("exec", "-T", "simulator", "python", "-c")
        return subprocess.check_output([sys.executable, "-c", args[5]], cwd=tmp_path)

    with closing(sqlite3.connect(spool / "spool.sqlite")) as db:
        db.executescript("""
            CREATE TABLE counters(name TEXT,value INTEGER);
            CREATE TABLE events(id TEXT);
            INSERT INTO counters VALUES('committed',1);
            INSERT INTO events VALUES('pending');
        """)
        db.execute("DELETE FROM events")
        db.execute("UPDATE counters SET value=2")
        assert check.snapshot(compose) == (1, {"pending"})
        db.commit()
        assert check.snapshot(compose) == (2, set())


@pytest.mark.parametrize("status", [401, 403, 200])
def test_retry_stops_at_definitive_response(monkeypatch, status):
    calls = []

    def serve(request):
        calls.append(request)
        return httpx.Response(
            503 if len(calls) == 1 else status, json={"code": "IDENTITY_UNAVAILABLE"}
        )

    monkeypatch.setattr(check.time, "sleep", lambda delay: None)
    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        assert check.read(client, "http://localhost/device").status_code == status
    assert len(calls) == 2


def test_persistent_failure_is_bounded(monkeypatch):
    waits = []
    monkeypatch.setattr(check.time, "sleep", waits.append)
    with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(503, json={}))) as c:
        with pytest.raises(httpx.HTTPStatusError):
            check.read(c, "http://localhost/device")
    assert waits == [6, 6, 6]


def test_recovery_restarts_processor_after_observer_error(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".local/api").mkdir(parents=True)
    (tmp_path / ".local/api/viewer-token").write_text("synthetic")
    calls = []

    def compose(*args, capture=False):
        if capture:
            raise subprocess.CalledProcessError(1, ["observer"])
        calls.append(args)

    def serve(request):
        return httpx.Response(200 if "Authorization" in request.headers else 401)

    client = httpx.Client(transport=httpx.MockTransport(serve))
    monkeypatch.setattr(check.httpx, "Client", lambda **kwargs: client)
    with pytest.raises(subprocess.CalledProcessError):
        check.check(compose, lambda *args: None, True)
    assert calls == [("stop", "processor"), ("start", "processor")]
