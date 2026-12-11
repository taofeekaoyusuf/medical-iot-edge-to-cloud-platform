"""Short-lived signed keyset cursors bound to the authenticated subject and filters."""

import hashlib
import json
import time

import jwt

from medical_iot.api.auth import ApiError


class Cursors:
    def __init__(self, key):
        if len(key) < 32:
            raise ValueError("Cursor key too short")
        self.key = key

    def scope(self, actor, route, filters):
        return hashlib.sha256(
            json.dumps([actor, route, filters], sort_keys=True).encode()
        ).hexdigest()

    def encode(self, scope, last, as_of):
        return jwt.encode(
            dict(scope=scope, last=last, as_of=as_of, exp=int(time.time()) + 900),
            self.key,
            algorithm="HS256",
        )

    def decode(self, token, scope):
        try:
            if len(token) > 4096:
                raise ValueError("Oversized cursor")
            value = jwt.decode(
                token,
                self.key,
                algorithms=["HS256"],
                options={"require": ["exp", "scope", "last", "as_of"]},
            )
            if value["scope"] != scope or not isinstance(value["last"], list):
                raise ValueError("Cursor scope mismatch")
            return value
        except (jwt.PyJWTError, ValueError, TypeError) as exc:
            raise ApiError("INVALID_CURSOR", 400) from exc
