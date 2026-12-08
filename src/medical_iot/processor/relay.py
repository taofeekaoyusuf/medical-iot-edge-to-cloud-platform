"""Publish committed outbox intent, then mark the exact claimed revision delivered."""

import asyncio
import json
import queue
import ssl

import paho.mqtt.client as mqtt

from medical_iot.gateway.streams import StreamBuffer
from medical_iot.processor.local import runtime
from medical_iot.registry.local import runtime as registry_runtime


class ReceiptPublisher:
    def __init__(self):
        self.connected = queue.Queue(maxsize=1)
        self.published = queue.Queue(maxsize=1)
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="platform-receipts",
            protocol=mqtt.MQTTv5,
            reconnect_on_failure=False,
        )
        self.client.connect_timeout = 2
        self.client.max_inflight_messages_set(1)
        self.client.max_queued_messages_set(1)
        context = ssl.create_default_context(cafile=str(registry_runtime() / "broker/ca.pem"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(runtime() / "receipts.pem"), str(runtime() / "receipts.key"))
        self.client.tls_set_context(context)
        self.client.on_connect = lambda c, u, f, r, p: self.connected.put_nowait(r)
        self.client.on_publish = lambda c, u, mid, r, p: self.published.put_nowait((mid, r))

    def open(self):
        try:
            self.client.connect("127.0.0.1", 18884, keepalive=30)
            self.client.loop_start()
            if self.connected.get(timeout=5).is_failure:
                raise ConnectionError("Receipt publisher rejected")
        except BaseException:
            self.close()
            raise

    def publish(self, identity, payload):
        info = self.client.publish(
            f"medical/v1/devices/{identity}/receipts",
            json.dumps(payload).encode(),
            qos=1,
            retain=False,
        )
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("Receipt publication unavailable")
        mid, reason = self.published.get(timeout=5)
        if mid != info.mid or reason.is_failure:
            raise ConnectionError("Receipt PUBACK rejected")

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()


class Relay:
    def __init__(self, outbox, redis, publisher):
        self.outbox, self.redis, self.publisher = outbox, redis, publisher

    async def deliver(self, row):
        if row["kind"] == "domain":
            await StreamBuffer(self.redis).append("domain:v1", row["payload"])
        else:
            await asyncio.to_thread(self.publisher.publish, row["device_id"], row["payload"])
        # If publication succeeded but this update fails, lease recovery republishes.
        return await asyncio.to_thread(self.outbox.complete, row)

    async def once(self, *, device_id=None):
        rows = await asyncio.to_thread(self.outbox.claim, device_id=device_id, limit=1)
        if not rows:
            return False
        await self.deliver(rows[0])
        return True
