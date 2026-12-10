"""Local health, incident processing and operator acknowledgement commands."""

import argparse
import asyncio
import json
import subprocess

from medical_iot.health.incidents import Incidents
from medical_iot.health.local import initialize, postgres_url
from medical_iot.health.runner import run
from medical_iot.health.store import Store
from medical_iot.registry.local import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "consume", "notify", "show", "list", "ack"))
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--device-id")
    parser.add_argument("--incident-id")
    parser.add_argument("--actor")
    args = parser.parse_args()
    if args.action == "init":
        initialize()
        base = ["docker", "compose", "-f", str(ROOT / "tests/gateway/compose.yaml")]
        subprocess.run([*base, "restart", "redis"], check=True)
        subprocess.run([*base, "up", "-d", "--wait", "redis"], check=True)
        result = "Local health and notification roles configured; credentials remain ignored."
    elif args.action in ("consume", "notify"):
        result = asyncio.run(run(args.action, args.seconds))
    else:
        store = Incidents(postgres_url("notifications"))
        if args.action in ("show", "list"):
            if not args.device_id:
                parser.error("show/list requires --device-id")
            result = (
                Store(postgres_url()).get(args.device_id)
                if args.action == "show"
                else store.list(args.device_id)
            )
        else:
            if not args.incident_id or not args.actor:
                parser.error("ack requires --incident-id and --actor")
            result = dict(acknowledged=store.acknowledge(args.incident_id, args.actor))
    print(json.dumps(result, default=str, indent=2))


if __name__ == "__main__":
    main()
