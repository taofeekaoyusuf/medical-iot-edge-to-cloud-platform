"""Local gateway CLI. Run initialization after the Stage 4 registry is up."""

import argparse
import asyncio
import json

from medical_iot.gateway.local import initialize
from medical_iot.gateway.runner import Gateway


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "run"))
    parser.add_argument("--seconds", type=int, default=60)
    args = parser.parse_args()
    if args.action == "init":
        initialize()
        print("Local gateway credentials and read-only registry role initialized.")
    else:
        print(json.dumps(asyncio.run(Gateway().run(args.seconds)), indent=2))


if __name__ == "__main__":
    main()
