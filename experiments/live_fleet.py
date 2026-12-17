"""Run a private loopback-only broker fleet and verify every client independently."""

import json
import subprocess
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

import paho.mqtt.client as mqtt
from cryptography.hazmat.primitives.asymmetric import ec

from medical_iot.registry.pki import Authority, key_bytes, write_private


def stop(process):
    if process.poll() is None:
        process.kill()
    process.wait()


def run(root, stack, limit):
    ca = Authority.create(root)
    for name in ("localhost", "observer"):
        key = ec.generate_private_key(ec.SECP256R1())
        write_private(root / f"{name}.key", key_bytes(key))
        write_private(
            root / f"{name}.pem", ca.issue(name, key.public_key(), server=name == "localhost")
        )
    (root / "acl").write_text("""user observer
topic read $SYS/broker/clients/connected
topic read medical/v1/devices/+/events
pattern write medical/v1/devices/%u/events
""")
    counts = [0] * 10
    seen = [{} for _ in counts]
    brokers = []

    def receive(client, shard, msg):
        if msg.topic.startswith("$SYS/"):
            counts[shard] = int(msg.payload)
            return
        data = json.loads(msg.payload)
        name = data["device_id"]
        index = int(name[5:]) - 1
        n = data["checkpoint"]
        if (
            0 <= index < n
            and index % 10 == shard
            and name == f"PUMP-{index + 1:05d}"
            and msg.topic == f"medical/v1/devices/{name}/events"
        ):
            seen[shard].setdefault((n, data["round"]), set()).add(index)

    for i in range(10):
        conf = root / f"{i}.conf"
        conf.write_text(f"""listener {28000 + i} 127.0.0.1
allow_anonymous false
require_certificate true
use_identity_as_username true
use_username_as_clientid true
cafile {root}/ca.pem
certfile {root}/localhost.pem
keyfile {root}/localhost.key
acl_file {root}/acl
max_connections 5100
sys_interval 1
connection_messages false
log_type error
log_type warning
max_queued_messages 10000
""")
        broker = subprocess.Popen(["mosquitto", "-c", str(conf)])
        brokers.append(broker)
        stack.callback(stop, broker)
    time.sleep(1)
    for i in range(10):
        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2, userdata=i, reconnect_on_failure=False
        )
        client.tls_set(*(str(root / f) for f in ("ca.pem", "observer.pem", "observer.key")))
        client.on_message = receive
        client.connect("127.0.0.1", 28000 + i)
        client.subscribe([("$SYS/broker/clients/connected", 0), ("medical/v1/devices/+/events", 1)])
        client.loop_start()
        stack.callback(client.loop_stop)
        stack.callback(client.disconnect)
    time.sleep(3)
    if counts != [1] * 10:
        raise RuntimeError(counts)
    driver = subprocess.Popen(
        [str(Path("artifacts/stage14-client").resolve()), str(limit)],
        cwd=root,
        stdout=subprocess.PIPE,
        text=True,
    )
    stack.callback(stop, driver)
    for line in driver.stdout:
        print(line.strip(), flush=True)
        event, size, *_ = line.split()
        if event != "pingresp":
            continue
        n = int(size)
        time.sleep(2)
        totals = [
            sum(len(s.get((n, r), ())) for s in seen) for r in range(1, 4 if n >= 25000 else 2)
        ]
        rss = subprocess.check_output(
            ["ps", "-o", "rss=", "-p", ",".join(str(p.pid) for p in [driver, *brokers])], text=True
        )
        print(
            json.dumps(
                dict(
                    devices=n,
                    including_observers=counts,
                    unique_per_round=totals,
                    rss_kib=sum(map(int, rss.split())),
                )
            ),
            flush=True,
        )
        if (
            counts != [n // 10 + 1] * 10
            or any(total != n for total in totals)
            or driver.poll() is not None
        ):
            raise RuntimeError("live checkpoint failed")
    if driver.wait() != 0:
        raise RuntimeError("driver failed")


if __name__ == "__main__":
    with TemporaryDirectory() as directory, ExitStack() as cleanup:
        run(Path(directory), cleanup, int(sys.argv[1]))
