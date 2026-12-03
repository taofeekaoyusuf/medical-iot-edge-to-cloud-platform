import asyncio
import time

import pytest

from medical_iot.gateway.runner import Gateway


def test_cancellation_waits_for_connection_setup_before_closing(monkeypatch):
    async def scenario():
        actions = []
        started = asyncio.Event()
        loop = asyncio.get_running_loop()

        class Session:
            def open(self):
                loop.call_soon_threadsafe(started.set)
                time.sleep(0.1)
                actions.append("opened")

            def close(self):
                actions.append("closed")

        monkeypatch.setattr("medical_iot.gateway.runner.GatewaySession", Session)
        task = asyncio.create_task(Gateway(buffer=object()).run(1))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert actions == ["opened", "closed"]

    asyncio.run(scenario())
