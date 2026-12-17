"""Local setup, issuer readiness and private token files for API demonstrations."""

import argparse
import time

import httpx

from medical_iot.api.auth import ISSUER
from medical_iot.api.local import initialize, runtime, save_token


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "wait", "token"))
    parser.add_argument("--role", choices=("viewer", "operator", "administrator"), default="viewer")
    parser.add_argument("--demo", action="store_true", help="Allow slow local Docker startup")
    args = parser.parse_args()
    if args.action == "init":
        initialize()
        print("Local API configuration initialized; credentials remain ignored.")
    elif args.action == "wait":
        deadline = time.monotonic() + (720 if args.demo else 180)
        with httpx.Client(timeout=15 if args.demo else 3, trust_env=False) as client:
            while time.monotonic() < deadline:
                try:
                    response = client.get(ISSUER + "/.well-known/openid-configuration")
                    if response.status_code == 200 and response.json().get("issuer") == ISSUER:
                        print("Local OIDC issuer ready.")
                        return
                except httpx.HTTPError, ValueError:
                    pass
                time.sleep(1)
        raise SystemExit("Local OIDC issuer readiness timed out")
    else:
        with httpx.Client(timeout=90 if args.demo else 10, trust_env=False) as client:
            response = client.post(
                ISSUER + "/protocol/openid-connect/token",
                data=dict(
                    grant_type="password",
                    client_id="medical-iot-api",
                    username=args.role,
                    password=(runtime() / (args.role + "-password")).read_text(),
                    scope="openid",
                ),
            )
            if response.status_code != 200:
                raise SystemExit("Local token request failed")
            save_token(args.role, response.json()["access_token"])
            print("Short-lived token saved to ignored .local/api/" + args.role + "-token")


if __name__ == "__main__":
    main()
