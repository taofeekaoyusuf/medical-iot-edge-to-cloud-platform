"""One MQTT network thread and a fixed queue per gateway, never one thread per device."""

import queue
import ssl
import threading
from dataclasses import dataclass
from datetime import UTC, datetime

import paho.mqtt.client as mqtt
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from paho.mqtt.subscribeoptions import SubscribeOptions

from medical_iot.registry.local import runtime


@dataclass(frozen=True)
class Packet:
    topic: str
    payload: bytes
    received: datetime
    mid: int
    qos: int
    retain: bool
    dup: bool


class GatewaySession:
    def __init__(self, *, clean_start=False):
        self.incoming = queue.Queue(maxsize=20)
        self.ready = threading.Event()
        self.stopped = threading.Event()
        self.overflow = threading.Event()
        self.clean_start = clean_start
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="platform-gateway",
            protocol=mqtt.MQTTv5,
            manual_ack=True,
            reconnect_on_failure=False,
        )
        self.client.connect_timeout = 2
        context = ssl.create_default_context(cafile=str(runtime() / "broker/ca.pem"))
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(str(runtime() / "gateway.pem"), str(runtime() / "gateway.key"))
        self.client.tls_set_context(context)
        self.client.on_connect = self._connect
        self.client.on_subscribe = self._subscribe
        self.client.on_disconnect = self._disconnect
        self.client.on_message = self._message

    def _connect(self, client, userdata, flags, reason, properties):
        if reason.is_failure:
            self.stopped.set()
            return
        result, _ = client.subscribe(
            [
                ("medical/v1/devices/+/events", SubscribeOptions(qos=1, retainAsPublished=True)),
                ("medical/v1/devices/+/status", SubscribeOptions(qos=1, retainAsPublished=True)),
            ]
        )
        if result != mqtt.MQTT_ERR_SUCCESS:
            client.disconnect()

    def _subscribe(self, client, userdata, mid, reasons, properties):
        if any(reason.is_failure for reason in reasons):
            client.disconnect()
        else:
            self.ready.set()

    def _disconnect(self, client, userdata, flags, reason, properties):
        self.ready.clear()
        self.stopped.set()

    def _message(self, client, userdata, message):
        packet = Packet(
            message.topic,
            message.payload,
            datetime.now(UTC),
            message.mid,
            message.qos,
            message.retain,
            message.dup,
        )
        try:
            self.incoming.put_nowait(packet)
        except queue.Full:
            # Do not ACK the overflowing packet or schedule unbounded asyncio callbacks.
            self.overflow.set()
            self.ready.clear()
            client.disconnect()

    def open(self):
        properties = Properties(PacketTypes.CONNECT)
        properties.SessionExpiryInterval = 600
        properties.ReceiveMaximum = 20
        properties.MaximumPacketSize = 16384
        try:
            self.client.connect(
                "127.0.0.1",
                18884,
                keepalive=30,
                clean_start=self.clean_start,
                properties=properties,
            )
            self.client.loop_start()
            if not self.ready.wait(timeout=5):
                raise ConnectionError("Gateway MQTT subscription unavailable")
        except BaseException:
            self.close()
            raise

    def ack(self, packet: Packet):
        if not self.ready.is_set():
            raise ConnectionError("MQTT session ended before ACK")
        if self.client.ack(packet.mid, packet.qos) != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("MQTT ACK not queued")

    def close(self):
        self.ready.clear()
        self.client.disconnect()
        self.client.loop_stop()
        self.stopped.set()
