"""Only authenticated owner services mutate registry and incident data."""

import re

import httpx

from medical_iot.api.auth import ApiError
from medical_iot.api.local import runtime
from medical_iot.registry.local import runtime as registry_runtime


class Owners:
    def request(self, service, method, path, actor, key=None, body=None):
        if service == "registry":
            base = "http://127.0.0.1:18081"
            token = (registry_runtime() / "admin-token").read_text()
        elif service == "notifications":
            base = "http://127.0.0.1:18082"
            token = (runtime() / "notification-token").read_text()
        else:
            raise ValueError("Unknown owner")
        headers = {"Authorization": "Bearer " + token, "X-Platform-Actor": actor}
        if key:
            headers["Idempotency-Key"] = str(key)
        with httpx.Client(timeout=8, trust_env=False, follow_redirects=False) as client:
            response = client.request(
                method, base + "/internal/v1" + path, headers=headers, json=body
            )
        try:
            data = response.json()
            if not isinstance(data, dict):
                raise ValueError("Invalid owner response")
        except ValueError as exc:
            raise ApiError("OWNER_UNAVAILABLE", 503) from exc
        if response.status_code not in (200, 202):
            code = data.get("code", "OWNER_UNAVAILABLE")
            if not isinstance(code, str) or not re.fullmatch("[A-Z_]{1,60}", code):
                code = "OWNER_UNAVAILABLE"
            status = (
                response.status_code if response.status_code in (400, 404, 409, 413, 422) else 503
            )
            raise ApiError(code, status)
        return data
