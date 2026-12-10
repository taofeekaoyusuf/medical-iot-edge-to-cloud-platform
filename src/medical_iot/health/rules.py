"""Pure health rules: event order controls measurements; trusted time controls liveness."""

from copy import deepcopy
from datetime import datetime


def initial(now):
    return dict(
        order=[0, 0],
        boot_id=None,
        battery_low=False,
        faults=[],
        online=False,
        offline=False,
        first_seen=now.isoformat(),
        heartbeat=None,
        connection=None,
        connection_state=None,
    )


def expire(state, now):
    result = deepcopy(state)
    last = datetime.fromisoformat(state["heartbeat"] or state["first_seen"])
    if (now - last).total_seconds() >= 90:
        result.update(online=False, offline=True)
    return result


def apply_event(state, event, received, now):
    order = [event["boot_sequence"], event["sequence"]]
    if order <= state["order"]:
        return state
    result = deepcopy(state)
    result.update(order=order, boot_id=event["boot_id"])
    battery = event["battery_level"]
    if battery < 20:
        result["battery_low"] = True
    elif battery >= 25:
        result["battery_low"] = False
    generated = datetime.fromisoformat(event["timestamp"])
    if (
        event["event_type"] == "heartbeat"
        and -30 <= (received - generated).total_seconds() <= 90
        and 0 <= (now - received).total_seconds() < 90
    ):
        # Never move the trusted heartbeat observation backwards across replay.
        previous = result["heartbeat"]
        if previous is None or received > datetime.fromisoformat(previous):
            result.update(heartbeat=received.isoformat(), online=True, offline=False)
    if event["event_type"] == "diagnostic":
        code, severity = event["data"]["code"], event["data"]["severity"]
        faults = set(result["faults"])
        if severity == "critical" and code in ("SENSOR_TEST_FAILED", "OCCLUSION_SIMULATED"):
            faults.add(code)
        elif code == "SELF_TEST_OK" and severity == "info":
            # In this synthetic contract SELF_TEST_OK recovers both simulated faults.
            faults.clear()
        result["faults"] = sorted(faults)
    return expire(result, now)


def apply_status(state, status):
    """Hints do not prove liveness. An offline hint is terminal for its connection."""
    result = deepcopy(state)
    boot = status["boot_sequence"]
    if boot < state["order"][0] or (
        boot == state["order"][0] and status["boot_id"] != state["boot_id"]
    ):
        return state
    connection = state["connection"]
    connected = datetime.fromisoformat(status["connected_at"]).isoformat(timespec="microseconds")
    key = [boot, connected, status["connection_id"]]
    if connection:
        # UUIDs have no temporal ordering; equal-time different connections are ambiguous.
        if key[:2] < connection[:2] or (key[:2] == connection[:2] and key[2] != connection[2]):
            return state
        if key == connection and state["connection_state"] == "offline":
            return state
    if status["state"] == "offline" and key != connection:
        return state
    result.update(connection=key, connection_state=status["state"])
    return result


def conditions(state):
    return sorted(
        (["OFFLINE"] if state["offline"] else [])
        + (["BATTERY_LOW"] if state["battery_low"] else [])
        + state["faults"]
    )
