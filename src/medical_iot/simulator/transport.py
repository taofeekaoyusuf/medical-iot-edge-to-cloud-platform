"""Bounded local TLS MQTT adapter; sockets share one asyncio loop, with no client threads."""

import asyncio
import ssl
from pathlib import Path

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties

from medical_iot.contracts.events import device_identity


class DeviceClient:
    def __init__(
        self,
        identity: str,
        ca: Path,
        certificate: Path,
        key: Path,
        *,
        on_receipt,
        status: dict | None = None,
    ):
        device_identity(identity)
        self.identity = identity
        self.on_receipt = on_receipt
        self.loop = asyncio.get_running_loop()
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=identity,
            protocol=mqtt.MQTTv5,
            reconnect_on_failure=False,
        )
        context = ssl.create_default_context(cafile=str(ca))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(certificate), str(key))
        self.client.tls_set_context(context)
        self.status = status
        if status:
            import json

            self.client.will_set(
                f"medical/v1/devices/{identity}/status",
                json.dumps({**status, "state": "offline"}).encode(),
                qos=1,
                retain=True,
            )
        self.client.on_socket_open = self._socket_open
        self.client.on_socket_close = self._socket_close
        self.client.on_socket_register_write = self._register_write
        self.client.on_socket_unregister_write = self._unregister_write
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.client.on_subscribe = self._on_subscribe
        self.client.on_publish = self._on_publish
        self.client.max_queued_messages_set(2)
        self.client.max_inflight_messages_set(1)
        self.client.connect_timeout = 2.0
        self.connected = False
        self.failure = None
        self._connected = self.loop.create_future()
        self._disconnected = self.loop.create_future()
        self._subscriptions = {}
        self._publications = {}
        self._timer = None
        self._closed = False
        self._started = False

    def _socket_open(self, client, userdata, sock):
        self.loop.add_reader(sock.fileno(), client.loop_read)

    def _socket_close(self, client, userdata, sock):
        self.loop.remove_reader(sock.fileno())
        self.loop.remove_writer(sock.fileno())

    def _register_write(self, client, userdata, sock):
        self.loop.add_writer(sock.fileno(), client.loop_write)

    def _unregister_write(self, client, userdata, sock):
        self.loop.remove_writer(sock.fileno())

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if self._connected.done():
            return
        if reason_code.is_failure:
            self._connected.set_exception(ConnectionError(str(reason_code)))
        else:
            self.connected = True
            self._connected.set_result(flags.session_present)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        if not self._disconnected.done():
            self._disconnected.set_result(None)

    def _on_message(self, client, userdata, message):
        # The trusted receipt path is the broker's ACL-protected topic over verified TLS.
        try:
            self.on_receipt(message.topic, message.payload, retained=message.retain)
        except Exception as exc:
            # Callback exceptions otherwise only reach asyncio's log handler. Preserve
            # the failure for the worker TaskGroup and stop accepting more receipts.
            self.failure = exc
            client.disconnect()

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        future = self._subscriptions.pop(mid, None)
        if future is not None and not future.done():
            if any(code.is_failure for code in reason_codes):
                future.set_exception(ConnectionError("Subscription rejected"))
            else:
                future.set_result(None)

    def _on_publish(self, client, userdata, mid, reason_code, properties):
        future = self._publications.pop(mid, None)
        if future is not None and not future.done():
            if reason_code.is_failure:
                future.set_exception(ConnectionError("Publish rejected"))
            else:
                future.set_result(None)

    def _misc(self):
        self.client.loop_misc()
        if not self._closed:
            self._timer = self.loop.call_later(1.0, self._misc)

    async def connect(self) -> None:
        if self._started:
            raise RuntimeError("Use a new adapter to resume a broker session")
        self._started = True
        properties = Properties(PacketTypes.CONNECT)
        properties.SessionExpiryInterval = 600
        # Synchronous TCP establishment is bounded to localhost and a 2-second timeout.
        # All subsequent socket I/O and keepalive use the shared event loop.
        self.client.connect(
            "127.0.0.1",
            18884,
            keepalive=30,
            clean_start=False,
            properties=properties,
        )
        self._timer = self.loop.call_later(1.0, self._misc)
        await asyncio.wait_for(self._connected, timeout=5)
        await self.subscribe(f"medical/v1/devices/{self.identity}/receipts")
        if self.status:
            import json

            await self.publish(
                f"medical/v1/devices/{self.identity}/status",
                json.dumps({**self.status, "state": "online"}).encode(),
                retain=True,
            )

    async def subscribe(self, topic: str) -> None:
        result, mid = self.client.subscribe(topic, qos=1)
        if result != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(mqtt.error_string(result))
        future = self.loop.create_future()
        self._subscriptions[mid] = future
        try:
            await asyncio.wait_for(future, timeout=5)
        finally:
            self._subscriptions.pop(mid, None)

    async def publish(self, topic: str, payload: bytes, *, retain: bool = False) -> None:
        info = self.client.publish(topic, payload, qos=1, retain=retain)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError(mqtt.error_string(info.rc))
        future = self.loop.create_future()
        self._publications[info.mid] = future
        try:
            await asyncio.wait_for(future, timeout=5)
        finally:
            self._publications.pop(info.mid, None)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._timer is not None:
            self._timer.cancel()
        if self.client.socket() is not None:
            self.client.disconnect()
            await asyncio.wait_for(self._disconnected, timeout=3)
