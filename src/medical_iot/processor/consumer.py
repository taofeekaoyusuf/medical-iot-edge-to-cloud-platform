"""Recover pending Redis work; only retire observations after a PostgreSQL outcome."""

import asyncio
import hashlib
import json
import time
from uuid import uuid4

from redis.exceptions import ResponseError

from medical_iot.contracts.events import unique_object
from medical_iot.monitoring import report

RETIRE = """
local pending = redis.call('XPENDING',KEYS[1],ARGV[1],ARGV[3],ARGV[3],1)
if #pending > 0 and pending[1][2] ~= ARGV[2] then return 0 end
local entries = redis.call('XRANGE',KEYS[1],ARGV[3],ARGV[3])
if #entries == 0 then return 0 end
local size = 0
for i=1,#entries[1][2],2 do
    size = size + string.len(entries[1][2][i+1])
end
local used = tonumber(redis.call('GET',KEYS[2]) or '-1')
if used < size then return redis.error_reply('ACCOUNTING_INVALID') end
redis.call('XACK',KEYS[1],ARGV[1],ARGV[3])
-- Compare decimal components without floating-point precision loss.
local function decimal_less(a,b)
    if string.len(a) ~= string.len(b) then return string.len(a)<string.len(b) end
    return a<b
end
local function id_less(a,b)
    local am,as = string.match(a,'(%d+)%-(%d+)')
    local bm,bs = string.match(b,'(%d+)%-(%d+)')
    if am ~= bm then return decimal_less(am,bm) end
    return decimal_less(as,bs)
end
local groups = redis.call('XINFO','GROUPS',KEYS[1])
for _,group in ipairs(groups) do
    local name,last
    for i=1,#group,2 do
        if group[i]=='name' then name=group[i+1] end
        if group[i]=='last-delivered-id' then last=group[i+1] end
    end
    if id_less(last,ARGV[3]) then return 1 end
    if #redis.call('XPENDING',KEYS[1],name,ARGV[3],ARGV[3],1)>0 then return 1 end
end
-- Delete before releasing bytes: a later error may overcount, never undercount.
if redis.call('XDEL',KEYS[1],ARGV[3])==1 then redis.call('SET',KEYS[2],used-size) end
return 2
"""


class Consumer:
    def __init__(
        self,
        client,
        store,
        *,
        stream="ingress:v1",
        consumer=None,
        lease_ms=60000,
        group="telemetry-v1",
        block_ms=500,
    ):
        if not 0 <= lease_ms <= 60000:
            raise ValueError("Invalid pending lease")
        self.client, self.store, self.stream = client, store, stream
        self.consumer = consumer or "processor-" + uuid4().hex
        self.group = group
        self.block_ms = block_ms
        self.lease_ms = lease_ms
        self.cursor = "0-0"

    async def initialize(self):
        try:
            await self.client.xgroup_create(self.stream, self.group, "0", mkstream=True)
        except ResponseError as exc:
            if "BUSYGROUP" not in str(exc):
                raise

    async def next(self):
        result = await self.client.xautoclaim(
            self.stream, self.group, self.consumer, self.lease_ms, self.cursor, count=1
        )
        self.cursor = result[0]
        if result[1]:
            return result[1][0]
        rows = await self.client.xreadgroup(
            self.group, self.consumer, {self.stream: ">"}, count=1, block=self.block_ms
        )
        return rows[0][1][0] if rows else None

    async def persist(self, item):
        _, fields = item
        raw = fields.get(b"observation", b"")
        try:
            if set(fields) != {b"observation"} or len(raw) > 32768:
                raise ValueError("Invalid observation")
            record = json.loads(raw, object_pairs_hook=unique_object)
        except ValueError, TypeError, RecursionError:
            # No untrusted sample is persisted; retain an immutable digest for diagnosis.
            record = {"invalid_wire_sha256": hashlib.sha256(raw).hexdigest()}
        return await asyncio.to_thread(self.store.process, record)

    async def retire(self, message_id):
        return await self.client.eval(
            RETIRE, 2, self.stream, self.stream + ":bytes", self.group, self.consumer, message_id
        )

    async def handle(self, item):
        started = time.monotonic()
        try:
            outcome = await self.persist(item)
        except Exception:
            if self.group == "telemetry-v1":
                report("processor", "failed")
            raise
        if self.group == "telemetry-v1":
            report(
                "processor",
                "committed" if outcome == "committed" else "rejected",
                duration=time.monotonic() - started,
            )
        await self.retire(item[0])
        return outcome
