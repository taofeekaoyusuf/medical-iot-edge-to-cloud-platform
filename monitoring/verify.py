"""Check provisioned panels and optionally suspend only the named local collector."""

import argparse
import json
import os
import signal
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import urlopen


def get(path):
    with urlopen(
        "http://127.0.0.1:" + path, timeout=60 if path.startswith("13000/") else 10
    ) as response:
        return json.load(response)


def wait(firing):
    for _ in range(30):
        alerts = get("19090/api/v1/alerts")["data"]["alerts"]
        matching = [a["state"] for a in alerts if a["labels"]["alertname"] == "CollectorDown"]
        up = get("19090/api/v1/query?query=up")["data"]["result"]
        if (
            up
            and up[0]["value"][1] == str(int(not firing))
            and matching == (["firing"] if firing else [])
        ):
            print("CollectorDown", matching or "clear", flush=True)
            return
        time.sleep(2)
    raise RuntimeError("Unexpected alert state")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--pause-collector", type=int)
    pid = parser.parse_args().pause_collector
    wait(False)
    panels = get("13000/api/dashboards/uid/iot-local")["dashboard"]["panels"]
    assert len(panels) == 8
    for panel in panels:
        query = urlencode({"query": panel["targets"][0]["expr"]})
        rows = get("13000/api/datasources/proxy/uid/local/api/v1/query?" + query)["data"]["result"]
        assert rows and all(row["value"][1] != "NaN" for row in rows), panel["title"]
        print(panel["title"], len(rows), flush=True)
    if pid:
        command = subprocess.check_output(["ps", "-p", str(pid), "-o", "command="], text=True)
        if pid <= 1 or not command.strip().endswith(" -m medical_iot.monitoring"):
            raise ValueError("Expected a local monitoring process")
        try:
            os.kill(pid, signal.SIGSTOP)
            wait(True)
        finally:
            os.kill(pid, signal.SIGCONT)
        wait(False)
