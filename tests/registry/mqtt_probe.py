"""Small blocking TLS probes; these are not the high-scale simulator."""

import queue
import ssl
from uuid import uuid4

import paho.mqtt.client as mqtt

from medical_iot.registry.local import runtime


class Probe:
    def __init__(
        self, certificate=None, key=None, *, hostname="localhost", ca=None, client_id=None
    ):
        self.connected = queue.Queue()
        self.published = queue.Queue()
        self.subscribed = queue.Queue()
        self.messages = queue.Queue()
        self.disconnected = queue.Queue()
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id or "stage4-" + uuid4().hex,
            protocol=mqtt.MQTTv5,
            reconnect_on_failure=False,
        )
        context = ssl.create_default_context(cafile=str(ca or runtime() / "broker/ca.pem"))
        if certificate:
            context.load_cert_chain(str(certificate), str(key))
        self.client.tls_set_context(context)
        self.client.on_connect = lambda c, u, f, reason, p: self.connected.put(reason)
        self.client.on_disconnect = lambda c, u, f, reason, p: self.disconnected.put(reason)
        self.client.on_publish = lambda c, u, mid, reason, p: self.published.put(reason)
        self.client.on_subscribe = lambda c, u, mid, reasons, p: self.subscribed.put(reasons)
        self.client.on_message = lambda c, u, message: self.messages.put(message)
        try:
            self.client.connect(hostname, 18884, keepalive=10)
            self.client.loop_start()
            result = self.connected.get(timeout=3)
            if result.is_failure:
                raise ConnectionError("MQTT authentication rejected")
        except BaseException:
            self.close()
            raise

    def publish(self, topic, payload=b"synthetic"):
        info = self.client.publish(topic, payload, qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            raise ConnectionError("publish not queued")
        return self.published.get(timeout=3)

    def subscribe(self, topic):
        self.client.subscribe(topic, qos=1)
        return self.subscribed.get(timeout=3)

    def close(self):
        self.client.disconnect()
        self.client.loop_stop()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
