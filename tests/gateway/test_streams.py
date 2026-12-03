import asyncio
from uuid import uuid4

import pytest

from medical_iot.gateway.local import redis_client
from medical_iot.gateway.streams import BufferFull, StreamBuffer

pytestmark = pytest.mark.gateway


def test_atomic_limits_and_separate_streams():
    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        buffer = StreamBuffer(client, prefix=prefix, max_events=7, max_bytes=1000)

        async def append():
            try:
                await buffer.append("ingress:v1", {"payload": "synthetic"})
                return True
            except BufferFull:
                return False

        try:
            assert sum(await asyncio.gather(*(append() for _ in range(20)))) == 7
            assert await client.xlen(prefix + "ingress:v1") == 7
            await buffer.append("status:v1", {"payload": "status"})
            assert await client.xlen(prefix + "status:v1") == 1
        finally:
            await client.delete(
                *(
                    prefix + key
                    for key in ("ingress:v1", "ingress:v1:bytes", "status:v1", "status:v1:bytes")
                )
            )
            await client.aclose()

    asyncio.run(scenario())


def test_bytes_limit_and_missing_accounting_fail_closed():
    async def scenario():
        client = redis_client(admin=True)
        prefix = "test:" + uuid4().hex + ":"
        buffer = StreamBuffer(client, prefix=prefix, max_bytes=40)
        try:
            await buffer.append("ingress:v1", {"payload": "a"})
            with pytest.raises(BufferFull):
                await buffer.append("ingress:v1", {"payload": "b" * 30})
            assert await client.xlen(prefix + "ingress:v1") == 1
            await client.delete(prefix + "ingress:v1:bytes")
            with pytest.raises(Exception, match="ACCOUNTING"):
                await buffer.append("ingress:v1", {"payload": "a"})
        finally:
            await client.delete(prefix + "ingress:v1", prefix + "ingress:v1:bytes")
            await client.aclose()

    asyncio.run(scenario())
