"""Validate wire content; trusted identity comes only from the broker-enforced topic."""

import json
import re
from datetime import datetime
from typing import Literal
from uuid import uuid4

from medical_iot.contracts.events import (
    DeviceId,
    EventValidationError,
    PositiveInteger,
    StrictModel,
    UtcTimestamp,
    UuidString,
    unique_object,
    validate_event,
)


class Status(StrictModel):
    schema_version: Literal[1]
    device_id: DeviceId
    boot_id: UuidString
    boot_sequence: PositiveInteger
    connection_id: UuidString
    state: Literal["online", "offline"]
    connected_at: UtcTimestamp


def observation(topic: str, payload: bytes, received: datetime) -> tuple[str, dict[str, str]]:
    match = re.fullmatch(r"medical/v1/devices/(PUMP-[0-9]{5})/(events|status)", topic)
    if not match:
        raise EventValidationError("TOPIC_INVALID")
    identity, kind = match.groups()
    if len(payload) > 8192:
        raise EventValidationError("PAYLOAD_TOO_LARGE")
    if kind == "events":
        validate_event(payload, expected_device_id=identity, received_at=received)
    else:
        try:
            raw = json.loads(payload, object_pairs_hook=unique_object)
            if type(raw["schema_version"]) is not int:
                raise ValueError("Invalid version")
            status = Status.model_validate(raw)
            if status.device_id != identity:
                raise ValueError("Invalid identity")
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise EventValidationError("STATUS_INVALID") from exc
    return ("ingress:v1" if kind == "events" else "status:v1"), {
        "payload": payload.decode(),
        "authenticated_device_id": identity,
        "topic": topic,
        "received_at": received.isoformat().replace("+00:00", "Z"),
        "broker_shard": "local-stage4",
        "ingress_id": str(uuid4()),
    }
