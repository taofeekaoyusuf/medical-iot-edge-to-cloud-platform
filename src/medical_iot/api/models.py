"""Public response schemas keep database-private fields outside the HTTP contract."""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel

from medical_iot.contracts.events import Event


class Failure(BaseModel):
    code: str
    message: str
    request_id: UUID


class Page[T](BaseModel):
    items: list[T]
    next_cursor: str | None
    as_of: datetime


class Device(BaseModel):
    device_id: str
    registration_status: str
    label: str
    firmware_version: str | None
    battery_level: int | None
    connectivity_state: Literal["online", "offline", "unknown"]
    health_state: Literal["healthy", "degraded", "offline", "unknown"]
    last_observed_at: datetime | None
    state_version: int | None
    telemetry_observed_at: datetime | None


class DeviceView(Device):
    as_of: datetime


class Telemetry(BaseModel):
    device_id: str
    event_id: UUID
    payload: Event
    received_at: datetime


class Health(BaseModel):
    device_id: str
    state: dict[str, Any]
    version: int
    updated_at: datetime
    next_check: datetime
    as_of: datetime


class Incident(BaseModel):
    incident_id: UUID
    device_id: str
    rule: str
    opened_at: datetime
    resolved_at: datetime | None
    acknowledged_at: datetime | None
    acknowledged_by: str | None


class Notification(Incident):
    state: Literal["open", "acknowledged", "resolved"]
    severity: Literal["warning", "critical"]


class Accepted(BaseModel):
    operation_id: UUID
    status: Literal["pending", "succeeded"]


class Operation(Accepted):
    device_id: str
    kind: Literal["register", "rotate", "disable"]
    created_at: datetime
    completed_at: datetime | None
    certificate: str | None


class Summary(BaseModel):
    registration: list[dict[str, str | int]]
    health: dict[str, int | datetime | None]
    as_of: datetime
