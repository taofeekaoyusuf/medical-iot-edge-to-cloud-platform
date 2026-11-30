"""Run from the repository root. All network traffic is pinned to loopback TLS port 18884."""

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from medical_iot.simulator.devices import identities
from medical_iot.simulator.runner import Worker, manifest
from medical_iot.simulator.spool import Spool


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("manifest", "run"):
        child = sub.add_parser(command)
        child.add_argument("--first", type=int, default=1)
        child.add_argument("--count", type=int, default=10)
        child.add_argument("--seconds", type=int, default=60)
        child.add_argument("--seed", type=int, default=42)
        if command == "manifest":
            child.add_argument("--start", default="2026-11-30T00:00:00Z")
        else:
            child.add_argument("--credentials", type=Path, required=True)
            child.add_argument("--ca", type=Path, default=Path(".local/registry/broker/ca.pem"))
            child.add_argument("--spool", type=Path, required=True)
            child.add_argument("--outage-at", type=int, default=0)
            child.add_argument("--outage-seconds", type=int, default=0)
    args = parser.parse_args()
    if args.command == "manifest":
        report = manifest(
            args.first, args.count, args.seconds, args.seed, datetime.fromisoformat(args.start)
        )
    else:
        with Spool(args.spool, identities(args.first, args.count), args.seed) as spool:
            report = asyncio.run(
                Worker(spool, args.credentials, args.ca, args.seed).run(
                    seconds=args.seconds,
                    outage_at=args.outage_at,
                    outage_seconds=args.outage_seconds,
                )
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
