"""Transactional operation submission. External broker work happens after commit."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import psycopg
from cryptography import x509
from psycopg.rows import dict_row

from medical_iot.registry.pki import Authority, device_id

# All local registry mutations and reconciliations share this advisory lock.
# Deliberately serialized at this stage; this is not a high-throughput enrollment service.
LOCK = 184004


class RegistryError(Exception):
    def __init__(self, code: str, status: int = 409):
        self.code, self.status = code, status
        super().__init__(code)


class Registry:
    def __init__(self, dsn: str, authority: Authority):
        self.dsn, self.authority = dsn, authority

    def connect(self):
        return psycopg.connect(
            self.dsn,
            row_factory=dict_row,
            connect_timeout=5,
            options="-c statement_timeout=15000 -c lock_timeout=10000",
        )

    def submit(
        self,
        kind: str,
        identity: str,
        payload: dict,
        key: str,
        actor: str = "local-admin",
        scope: str | None = None,
    ) -> dict:
        device_id(identity)
        key = UUID(key)
        if kind not in {"register", "rotate", "disable"}:
            raise ValueError("unknown operation")
        route = scope or f"{kind}:{identity}"
        digest = hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        with self.connect() as conn:
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK,))
            # Completed idempotency responses expire after 24h, while operation/audit history stays.
            conn.execute(
                """UPDATE registry.operations SET idempotency_key=NULL
                WHERE actor=%s AND route=%s AND idempotency_key=%s
                AND status='succeeded' AND created_at < now() - interval '24 hours'""",
                (actor, route, key),
            )
            prior = conn.execute(
                """SELECT * FROM registry.operations
                WHERE actor=%s AND route=%s AND idempotency_key=%s""",
                (actor, route, key),
            ).fetchone()
            if prior:
                if prior["request_hash"] != digest:
                    raise RegistryError("IDEMPOTENCY_CONFLICT")
                return prior
            device = conn.execute(
                "SELECT * FROM registry.devices WHERE device_id=%s", (identity,)
            ).fetchone()
            if kind == "register":
                if device:
                    raise RegistryError("DEVICE_EXISTS")
                label = payload["label"]
                if not isinstance(label, str) or not 1 <= len(label) <= 80:
                    raise ValueError("invalid label")
                conn.execute(
                    "INSERT INTO registry.devices VALUES (%s,%s,'pending',now())", (identity, label)
                )
            else:
                if not device:
                    raise RegistryError("NOT_FOUND", 404)
                if device["status"] != "active":
                    raise RegistryError("DEVICE_NOT_ACTIVE")
                conn.execute(
                    "UPDATE registry.devices SET status=%s WHERE device_id=%s",
                    ("rotating" if kind == "rotate" else "disabling", identity),
                )
            oid = uuid4()
            conn.execute(
                """INSERT INTO registry.operations
                (operation_id,actor,route,idempotency_key,request_hash,device_id,kind)
                VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (oid, actor, route, key, digest, identity, kind),
            )
            now = datetime.now(UTC)
            if kind == "disable":
                reason = payload.get("reason")
                if not isinstance(reason, str) or not 1 <= len(reason) <= 256:
                    raise ValueError("disable reason required")
                conn.execute(
                    "UPDATE registry.credentials SET revoked_at=%s "
                    "WHERE device_id=%s AND revoked_at IS NULL",
                    (now, identity),
                )
            else:
                pem = self.authority.issue_device(identity, payload["csr"].encode())
                cert = x509.load_pem_x509_certificate(pem)
                if kind == "rotate":
                    overlap = payload.get("overlap_seconds", 0)
                    if type(overlap) is not int or overlap != 0:
                        raise ValueError(
                            "Stage 4 supports immediate rotation only (overlap_seconds=0)"
                        )
                    # The replacement is persisted before any broker side effect.
                    conn.execute(
                        "UPDATE registry.credentials SET retire_at=%s "
                        "WHERE device_id=%s AND revoked_at IS NULL",
                        (now + timedelta(seconds=overlap), identity),
                    )
                conn.execute(
                    """INSERT INTO registry.credentials
                    (serial,device_id,operation_id,certificate,expires_at)
                    VALUES (%s,%s,%s,%s,%s)""",
                    (
                        str(cert.serial_number),
                        identity,
                        oid,
                        pem.decode(),
                        cert.not_valid_after_utc,
                    ),
                )
            conn.execute(
                "INSERT INTO registry.audit(operation_id,action,reason) VALUES (%s,%s,%s)",
                (oid, kind + "_requested", payload.get("reason")),
            )
            return conn.execute(
                "SELECT * FROM registry.operations WHERE operation_id=%s", (oid,)
            ).fetchone()

    def operation(self, oid: UUID) -> dict:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM registry.operations WHERE operation_id=%s", (oid,)
            ).fetchone()
            if row is None:
                raise RegistryError("NOT_FOUND", 404)
            row["certificate"] = None
            credential = conn.execute(
                "SELECT certificate FROM registry.credentials WHERE operation_id=%s", (oid,)
            ).fetchone()
            if credential:
                row["certificate"] = credential["certificate"]
            return row

    def device(self, identity: str) -> dict:
        device_id(identity)
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM registry.devices WHERE device_id=%s", (identity,)
            ).fetchone()
            if row is None:
                raise RegistryError("NOT_FOUND", 404)
            return row
