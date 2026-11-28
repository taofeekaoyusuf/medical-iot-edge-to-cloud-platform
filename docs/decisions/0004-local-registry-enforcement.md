# ADR-0004: Durable local registration with explicit broker enforcement

Status: implemented for Stage 4; cloud and public application authentication remain deferred.

## Context

Identity changes must survive a process/database restart, isolate devices and invalidate existing MQTT sessions when a credential is revoked. The local portfolio does not yet have the public API/OIDC deployment or a high-availability broker.

## Decision

Use PostgreSQL transactions and constrained tables for device/operation/certificate/audit state. Psycopg executes parameterized SQL directly to make the state transitions explicit; Alembic uses SQLAlchemy for schema migrations. Serialize local enrollment and reconciliation with a database advisory lock.

Issue client certificates only from validated device CSRs; private keys remain with the caller. Use an internal loopback HTTP administration API with a generated token and fixed local administrator principal until the public OIDC API stage. The database service role is separate from migration administration.

Generate device-specific ACLs and a signed CRL from committed desired state. Restart the owned local broker to enforce revocations on existing sessions, verify its TLS/MQTT response, then mark operations complete. A failed apply remains pending and can be retried. Use immediate credential replacement only. Derive MQTT client IDs from certificate identities to prevent cross-device session displacement.

## Alternatives and consequences

Acknowledging the HTTP request as complete before applying policy would misrepresent security state. Reloading a CRL alone would not prove existing sessions were terminated. A broker plugin or replicated broker could reduce disruption but introduces another implementation/availability boundary; that remains future work.

Every policy reconciliation currently restarts the small local shard, including an explicit CRL refresh. Clients are disconnected and must reconnect. There is one active connection per identity, and multiple future gateway workers need distinct service identities. Registry operations are durable but automatic reconciliation scheduling, expiry monitoring and production key custody are not implemented in this stage.

The runtime broker runs as root inside a constrained read-only local test container so it can read owner-only host certificate files. It has no capabilities, privileged mode or Docker socket mount. Deployment UID/GID alignment and full production hardening remain separate work.
