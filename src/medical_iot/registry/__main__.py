"""Explicit local administrative actions; never provisions cloud resources."""

import argparse
import os
import subprocess

import psycopg
from psycopg import sql

from medical_iot.registry.local import ROOT, database_url, initialize, runtime
from medical_iot.registry.pki import Authority
from medical_iot.registry.reconcile import reconcile
from medical_iot.registry.store import Registry


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["init", "migrate", "reconcile"])
    args = parser.parse_args()
    if args.action == "init":
        initialize()
        print("Local runtime initialized; credentials are in ignored .local/registry files.")
    elif args.action == "migrate":
        env = os.environ.copy()
        env["REGISTRY_DATABASE_URL"] = database_url(owner=True)
        subprocess.run(
            ["alembic", "-c", str(ROOT / "alembic.ini"), "upgrade", "head"],
            env=env,
            check=True,
            cwd=ROOT,
        )
        with psycopg.connect(database_url(owner=True)) as conn:
            if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname='registry_app'").fetchone():
                conn.execute("CREATE ROLE registry_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE")
            conn.execute(
                sql.SQL("ALTER ROLE registry_app PASSWORD {}").format(
                    sql.Literal((runtime() / "app-password").read_text())
                )
            )
            conn.execute("GRANT CONNECT ON DATABASE registry TO registry_app")
            conn.execute("GRANT USAGE ON SCHEMA registry TO registry_app")
            conn.execute(
                "GRANT SELECT,INSERT,UPDATE ON registry.devices,registry.operations,"
                "registry.credentials TO registry_app"
            )
            conn.execute("GRANT SELECT,INSERT ON registry.audit TO registry_app")
            conn.execute("GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA registry TO registry_app")
    else:
        registry = Registry(database_url(), Authority.load(runtime() / "ca"))
        print(f"Enforced {reconcile(registry)} pending operation(s).")


if __name__ == "__main__":
    main()
