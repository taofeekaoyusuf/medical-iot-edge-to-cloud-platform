"""Small local request budgets; production-wide rate enforcement is not claimed."""

import threading
import time

from medical_iot.api.auth import ApiError
from medical_iot.api.errors import failure


class RateLimit:
    def __init__(self):
        self.rows = {}
        self.lock = threading.Lock()

    def check(self, actor):
        with self.lock:
            now = time.monotonic()
            self.rows = {k: v for k, v in self.rows.items() if now - v[0] < 60}
            start, count = self.rows.get(actor, (now, 0))
            if count >= 120 or (actor not in self.rows and len(self.rows) >= 1024):
                raise ApiError("RATE_LIMITED", 429)
            self.rows[actor] = (start, count + 1)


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
                return await failure("PAYLOAD_TOO_LARGE", 413)(scope, receive, send)
            if not message.get("more_body", False):
                break
        delivered = False

        async def replay():
            nonlocal delivered
            if not delivered:
                delivered = True
                return dict(type="http.request", body=bytes(body), more_body=False)
            return await receive()

        await self.app(scope, replay, send)
