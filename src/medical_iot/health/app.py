"""Loopback notification owner API authenticated with a separate service token."""

import secrets
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI, Header
from pydantic import BaseModel, ConfigDict, Field

from medical_iot.api.auth import ApiError
from medical_iot.api.local import runtime
from medical_iot.health.local import postgres_url
from medical_iot.health.requests import Requests
from medical_iot.registry.app import BodyLimit


class Acknowledgement(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    comment: str = Field(default="", max_length=256)


def create_app(store=None, token=None):
    from medical_iot.api.errors import install_errors

    store = store or Requests(postgres_url("notifications"))
    token = token or (runtime() / "notification-token").read_text()
    if len(token) < 32 or not token.isascii():
        raise ValueError("Notification service token must be at least 32 ASCII characters")
    app = FastAPI(title="Local notification owner", docs_url=None, redoc_url=None, openapi_url=None)
    install_errors(app)
    app.add_middleware(BodyLimit)

    def service(authorization: str = Header(default="")):
        if not secrets.compare_digest(authorization.encode(), ("Bearer " + token).encode()):
            raise ApiError("UNAUTHORIZED", 401)

    @app.post(
        "/internal/v1/notifications/{incident}/acknowledgements", dependencies=[Depends(service)]
    )
    def acknowledge(
        incident: UUID,
        body: Acknowledgement,
        idempotency_key: Annotated[UUID, Header()],
        x_platform_actor: Annotated[str, Header(min_length=1, max_length=100)],
    ):
        return store.acknowledge_request(
            str(incident), x_platform_actor, str(idempotency_key), body.comment
        )

    return app
