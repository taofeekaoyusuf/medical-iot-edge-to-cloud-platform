"""Role-protected version-one application API; no device-control routes."""

import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import Depends, FastAPI, Header, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from medical_iot.api import models
from medical_iot.api.auth import ApiError, Principal, Verifier
from medical_iot.api.errors import install_errors
from medical_iot.api.limits import BodyLimit, RateLimit
from medical_iot.api.local import postgres_url, runtime
from medical_iot.api.owners import Owners
from medical_iot.api.queries import Queries
from medical_iot.contracts.events import device_identity
from medical_iot.health.app import Acknowledgement
from medical_iot.monitoring import report
from medical_iot.registry.app import Disable, Register, Rotate


def create_app(reader=None, verifier=None, owners=None):
    reader = reader or Queries(postgres_url(), (runtime() / "cursor-key").read_text())
    verifier = verifier or Verifier()
    owners = owners or Owners()
    limiter = RateLimit()
    app = FastAPI(
        title="Synthetic Medical IoT API",
        version="1",
        responses={
            code: {"model": models.Failure}
            for code in (400, 401, 403, 404, 409, 413, 422, 429, 500, 503)
        },
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    @app.middleware("http")
    async def observe(request, call_next):
        started = time.monotonic()
        outcome = "failed"
        try:
            response = await call_next(request)
            status = response.status_code
            if status < 400:
                outcome = "ok"
            elif status in (401, 403):
                outcome = "denied"
            elif status < 500:
                outcome = "invalid"
            return response
        finally:
            report("api", outcome, duration=time.monotonic() - started)

    install_errors(app)
    app.add_middleware(BodyLimit)

    bearer = HTTPBearer(auto_error=False)

    def role(rank):
        def authenticate(
            credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
        ):
            principal = verifier.verify("Bearer " + credentials.credentials if credentials else "")
            if principal.rank < rank:
                raise ApiError("FORBIDDEN", 403)
            limiter.check(principal.actor)
            return principal

        return authenticate

    viewer, operator, administrator = role(1), role(2), role(3)

    @app.get("/v1/devices", response_model=models.Page[models.Device])
    def devices(
        principal: Annotated[Principal, Depends(viewer)],
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = None,
        health: Literal["healthy", "degraded", "offline", "unknown"] | None = None,
        connectivity: Literal["online", "offline", "unknown"] | None = None,
        firmware: str | None = Query(None, max_length=32),
    ):
        return reader.page(
            principal.actor,
            "devices",
            dict(health_state=health, connectivity_state=connectivity, firmware_version=firmware),
            limit,
            cursor,
        )

    @app.get("/v1/devices/{identity}", response_model=models.DeviceView)
    def device(identity: str, principal: Annotated[Principal, Depends(viewer)]):
        return reader.one(identity)

    @app.get("/v1/devices/{identity}/health", response_model=models.Health)
    def health(identity: str, principal: Annotated[Principal, Depends(viewer)]):
        return reader.one(identity, health=True)

    @app.get("/v1/devices/{identity}/telemetry", response_model=models.Page[models.Telemetry])
    def telemetry(
        identity: str,
        principal: Annotated[Principal, Depends(viewer)],
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = None,
        from_time: str | None = Query(None, alias="from", max_length=40),
        to: str | None = Query(None, max_length=40),
        event_type: Literal["heartbeat", "operational", "diagnostic", "firmware"] | None = None,
    ):
        if bool(from_time) != bool(to):
            raise ApiError("TIME_RANGE_REQUIRES_BOTH_BOUNDS", 400)
        return reader.page(
            principal.actor,
            "telemetry",
            dict(device_id=identity, **{"from": from_time, "to": to}, event_type=event_type),
            limit,
            cursor,
        )

    @app.get("/v1/fleet/summary", dependencies=[Depends(viewer)], response_model=models.Summary)
    def summary():
        return reader.summary()

    @app.get("/v1/notifications", response_model=models.Page[models.Notification])
    def notifications(
        principal: Annotated[Principal, Depends(viewer)],
        limit: int = Query(50, ge=1, le=200),
        cursor: str | None = None,
        device_id: str | None = None,
        severity: Literal["warning", "critical"] | None = None,
        state: Literal["open", "acknowledged", "resolved"] | None = None,
    ):
        if device_id:
            device_identity(device_id)
        return reader.page(
            principal.actor,
            "notifications",
            dict(device_id=device_id, severity=severity, state=state),
            limit,
            cursor,
        )

    @app.post("/v1/notifications/{incident}/acknowledgements", response_model=models.Incident)
    def acknowledge(
        incident: UUID,
        body: Acknowledgement,
        key: Annotated[UUID, Header(alias="Idempotency-Key")],
        principal: Annotated[Principal, Depends(operator)],
    ):
        return owners.request(
            "notifications",
            "POST",
            f"/notifications/{incident}/acknowledgements",
            principal.actor,
            key,
            body.model_dump(),
        )

    @app.post("/v1/devices", status_code=202, response_model=models.Accepted)
    def register(
        body: Register,
        key: Annotated[UUID, Header(alias="Idempotency-Key")],
        principal: Annotated[Principal, Depends(administrator)],
    ):
        device_identity(body.device_id)
        return owners.request(
            "registry", "POST", "/devices", principal.actor, key, body.model_dump()
        )

    @app.post("/v1/devices/{identity}/disable", status_code=202, response_model=models.Accepted)
    def disable(
        identity: str,
        body: Disable,
        key: Annotated[UUID, Header(alias="Idempotency-Key")],
        principal: Annotated[Principal, Depends(administrator)],
    ):
        device_identity(identity)
        return owners.request(
            "registry",
            "POST",
            f"/devices/{identity}/disable",
            principal.actor,
            key,
            body.model_dump(),
        )

    @app.post(
        "/v1/devices/{identity}/credentials/rotate", status_code=202, response_model=models.Accepted
    )
    def rotate(
        identity: str,
        body: Rotate,
        key: Annotated[UUID, Header(alias="Idempotency-Key")],
        principal: Annotated[Principal, Depends(administrator)],
    ):
        device_identity(identity)
        return owners.request(
            "registry",
            "POST",
            f"/devices/{identity}/credentials/rotate",
            principal.actor,
            key,
            body.model_dump(),
        )

    @app.get("/v1/operations/{oid}", response_model=models.Operation)
    def operation(oid: UUID, principal: Annotated[Principal, Depends(viewer)]):
        row = owners.request("registry", "GET", f"/operations/{oid}", principal.actor)
        if principal.rank < 3 and row.get("actor") != principal.actor:
            raise ApiError("NOT_FOUND", 404)
        return {k: v for k, v in row.items() if k != "actor"}

    @app.get("/v1/openapi.json", dependencies=[Depends(viewer)])
    def openapi():
        return app.openapi()

    @app.get("/health/live")
    def live():
        return {"status": "alive"}

    @app.get("/health/ready")
    def ready():
        with reader.connect() as conn:
            conn.execute("SELECT 1 FROM registry.devices LIMIT 1")
        try:
            if not verifier.fetch().get("keys"):
                raise ValueError("Missing issuer keys")
        except (ValueError, TypeError, AttributeError) as exc:
            raise ApiError("IDENTITY_UNAVAILABLE", 503) from exc
        return {"status": "ready"}

    return app
