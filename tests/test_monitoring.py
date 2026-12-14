import json

from prometheus_client import CollectorRegistry, generate_latest

from medical_iot.monitoring import Signals, report


def test_bounded_observations(capsys):
    registry = CollectorRegistry()
    signals = Signals(registry)
    for reason in ("expired", "rejected", "committed"):
        signals.accept(json.dumps(["simulator", reason, 3, None]))
        assert (
            registry.get_sample_value(
                "iot_events_total", {"service": "simulator", "outcome": reason}
            )
            == 3
        )
    for raw in (
        '["api","secret",1,null]',
        '["secret","ok",1,null]',
        "null",
        '["api","ok",1,NaN]',
        '["api","ok",true,null]',
        '["api","ok",1,"secret"]',
    ):
        signals.accept(raw)
    assert b"secret" not in generate_latest(registry)
    logs = capsys.readouterr().out.splitlines()
    assert [json.loads(line)["reason"] for line in logs] == ["expired", "rejected", "committed"]
    assert registry.get_sample_value("iot_events_total", {"service": "api", "outcome": "ok"}) == 0


def test_monitoring_failure_is_isolated(monkeypatch):
    def unavailable(*args):
        raise OSError("offline")

    monkeypatch.setenv("IOT_MONITOR", "1")
    monkeypatch.setattr("medical_iot.monitoring.socket.socket", unavailable)
    report("gateway", "enqueued")
