"""Local Stage 7 setup and independently runnable consumer/receipt relay."""

import argparse
import asyncio
import json
import subprocess

from medical_iot.processor.local import initialize
from medical_iot.processor.runner import run
from medical_iot.registry.local import ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "consume", "relay"))
    parser.add_argument("--seconds", type=int, default=60)
    args = parser.parse_args()
    if args.action == "init":
        initialize()
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(ROOT / "tests/gateway/compose.yaml"),
                "restart",
                "redis",
            ],
            check=True,
        )
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(ROOT / "tests/gateway/compose.yaml"),
                "up",
                "-d",
                "--wait",
                "redis",
            ],
            check=True,
        )
        subprocess.run(
            ["uv", "run", "--locked", "python", "-m", "medical_iot.registry", "reconcile"],
            check=True,
            cwd=ROOT,
        )
        print("Local processor and receipt relay configured; credentials remain ignored.")
    else:
        print(json.dumps(asyncio.run(run(args.action, args.seconds)), indent=2))


if __name__ == "__main__":
    main()
