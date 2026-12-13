"""Consistent sanitized errors; never echo token, CSR or database exception details."""

from uuid import uuid4

import httpx
import psycopg
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from medical_iot.api.auth import ApiError


def failure(code, status):
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else {}
    if status == 429:
        headers["Retry-After"] = "60"
    return JSONResponse(
        dict(code=code, message=code.replace("_", " ").capitalize(), request_id=str(uuid4())),
        status,
        headers=headers,
    )


def install_errors(app):
    @app.exception_handler(ApiError)
    async def api_error(request, exc):
        return failure(exc.code, exc.status)

    @app.exception_handler(RequestValidationError)
    async def invalid_fields(request, exc):
        return failure("INVALID_REQUEST", 422)

    @app.exception_handler(ValueError)
    async def invalid_value(request, exc):
        return failure("INVALID_PARAMETER", 400)

    @app.exception_handler(psycopg.Error)
    @app.exception_handler(httpx.HTTPError)
    async def unavailable(request, exc):
        return failure("DEPENDENCY_UNAVAILABLE", 503)

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return failure("HTTP_ERROR", exc.status_code)

    @app.exception_handler(Exception)
    async def unexpected(request, exc):
        return failure("INTERNAL_ERROR", 500)
