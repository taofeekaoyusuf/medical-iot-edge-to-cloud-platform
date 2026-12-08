"""Atomic admission without trimming unprocessed stream entries."""

import json

from redis.asyncio import Redis

ADMIT = """
local count = redis.call('XLEN', KEYS[1])
local raw = redis.call('GET', KEYS[2])
if count > 0 and not raw then return redis.error_reply('ACCOUNTING_MISSING') end
local used = tonumber(raw or '0')
if not used or used < 0 then return redis.error_reply('ACCOUNTING_INVALID') end
local size = string.len(ARGV[3])
if count >= tonumber(ARGV[1]) or used + size > tonumber(ARGV[2]) then return false end
-- Reserve bytes FIRST: Lua errors do not roll back earlier writes. A failed
-- XADD can conservatively overcount, but must never undercount retained data.
redis.call('SET', KEYS[2], used + size)
return redis.call('XADD', KEYS[1], '*', 'observation', ARGV[3])
"""


class BufferFull(RuntimeError):
    pass


class StreamBuffer:
    def __init__(self, client: Redis, *, prefix="", max_events=100000, max_bytes=256 * 1024 * 1024):
        if not 1 <= max_events <= 100000 or not 1 <= max_bytes <= 256 * 1024 * 1024:
            raise ValueError("Buffer limits exceed local design")
        self.client, self.prefix = client, prefix
        self.max_events, self.max_bytes = max_events, max_bytes

    async def append(self, stream: str, record: dict[str, object]) -> bytes:
        if stream not in ("ingress:v1", "status:v1", "domain:v1"):
            raise ValueError("Unsupported ingress stream")
        payload = json.dumps(record, separators=(",", ":"), ensure_ascii=False).encode()
        key = self.prefix + stream
        result = await self.client.eval(
            ADMIT, 2, key, key + ":bytes", self.max_events, self.max_bytes, payload
        )
        if result is None:
            raise BufferFull("STREAM_CAPACITY")
        return result
