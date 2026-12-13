"""Loopback administration boundary; public OIDC application APIs are a later stage."""

import secrets
from typing import Annotated
from uuid import UUID, uuid4

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from medical_iot.registry.local import database_url, runtime
from medical_iot.registry.pki import Authority
from medical_iot.registry.store import Registry, RegistryError


class Register(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    device_id: str = Field(pattern=r"^PUMP-[0-9]{5}$")
    label: str = Field(default="Simulated infusion pump", min_length=1, max_length=80)
    csr: str = Field(max_length=16384)


class Rotate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    csr: str = Field(max_length=16384)
    overlap_seconds: int = Field(default=0, ge=0, le=0)


class Disable(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reason: str = Field(min_length=1, max_length=256)


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            body.extend(message.get("body", b""))
            if len(body) > 32768:
                return await JSONResponse({"code": "PAYLOAD_TOO_LARGE"}, 413)(scope, receive, send)
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)


def create_app(registry: Registry | None = None, token: str | None = None) -> FastAPI:
    if registry is None:
        registry = Registry(database_url(), Authority.load(runtime() / "ca"))
    if token is None:
        token = (runtime() / "admin-token").read_text().strip()
    if len(token) < 32 or not token.isascii():
        raise ValueError("admin token must contain at least 32 ASCII characters")
    app = FastAPI(title="Local Device Registry", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(BodyLimit)

    def admin(authorization: str = Header(default="")):
        # Authenticate the owner-service caller before accepting its delegated actor header.
        if not secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            raise HTTPException(401, "Authentication required")

    def failure(code, status):
        return JSONResponse({"code": code, "request_id": str(uuid4())}, status)

    @app.exception_handler(RegistryError)
    async def registry_error(request, exc):
        return failure(exc.code, exc.status)

    @app.exception_handler(psycopg.Error)
    async def database_error(request, exc):
        return failure("REGISTRY_UNAVAILABLE", 503)

    @app.exception_handler(ValueError)
    async def invalid_value(request, exc):
        return failure("INVALID_REQUEST", 422)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        return failure("INVALID_REQUEST", 422)

    def submit(kind, identity, payload, key, actor):
        result = registry.submit(
            kind,
            identity,
            payload,
            str(key),
            actor=actor,
            scope="register" if kind == "register" else None,
        )
        return {"operation_id": str(result["operation_id"]), "status": result["status"]}

    @app.post("/internal/v1/devices", status_code=202, dependencies=[Depends(admin)])
    def register(
        body: Register,
        idempotency_key: Annotated[UUID, Header()],
        x_platform_actor: Annotated[str, Header(min_length=1, max_length=100)] = "local-admin",
    ):
        return submit(
            "register", body.device_id, body.model_dump(), idempotency_key, x_platform_actor
        )

    @app.post(
        "/internal/v1/devices/{identity}/credentials/rotate",
        status_code=202,
        dependencies=[Depends(admin)],
    )
    def rotate(
        identity: str,
        body: Rotate,
        idempotency_key: Annotated[UUID, Header()],
        x_platform_actor: Annotated[str, Header(min_length=1, max_length=100)] = "local-admin",
    ):
        return submit("rotate", identity, body.model_dump(), idempotency_key, x_platform_actor)

    @app.post(
        "/internal/v1/devices/{identity}/disable", status_code=202, dependencies=[Depends(admin)]
    )
    def disable(
        identity: str,
        body: Disable,
        idempotency_key: Annotated[UUID, Header()],
        x_platform_actor: Annotated[str, Header(min_length=1, max_length=100)] = "local-admin",
    ):
        return submit("disable", identity, body.model_dump(), idempotency_key, x_platform_actor)

    @app.get("/internal/v1/operations/{oid}", dependencies=[Depends(admin)])
    def operation(oid: UUID):
        row = registry.operation(oid)
        return {
            key: row[key]
            for key in [
                "operation_id",
                "actor",
                "device_id",
                "kind",
                "status",
                "created_at",
                "completed_at",
                "certificate",
            ]
        }

    @app.get("/internal/v1/devices/{identity}", dependencies=[Depends(admin)])
    def device(identity: str):
        return registry.device(identity)

    @app.get("/health/live")
    def live():
        return {"service": "registry", "status": "alive"}

    @app.get("/health/ready")
    def ready():
        with registry.connect() as conn:
            conn.execute("SELECT device_id FROM registry.devices LIMIT 1")
        return {"service": "registry", "status": "ready"}

    return app
