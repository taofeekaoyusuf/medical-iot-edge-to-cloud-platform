# Stage 7 telemetry verification

Final package, audit and cleanup checks: 2026-12-10, local macOS ARM64, Python 3.14.7. No cloud resources were used.

## Final test results

The full regression report recorded on 2026-12-08 contains **188 passed**, zero failures, errors or skips, in **141.986 seconds**. Stage 7 adds 27 tests to the 161-test baseline. The JUnit report remains in ignored `artifacts/stage7-tests.xml`.

Ruff lint and formatting passed across 71 Python files. Wheel and source distribution builds passed again on 2026-12-10. The exact wheel was installed without dependencies over a separate environment populated from the unchanged lockfile; imports resolved from that environment's site-packages.

Two installed-wheel integration tests passed in **16.47 seconds**: the complete simulator/gateway/Redis/PostgreSQL/receipt pipeline and dropped-receipt regeneration. The pipeline persisted four events and cleared the source spool. Separate three-second consume and relay CLI runs completed with zero retries. Initial smoke runs while services were stopped correctly reported retries; these are not counted as successful connectivity checks.

## Dependency audit

The [dependency audit](stage7-dependency-audit.json), refreshed on 2026-12-10, reports no known vulnerabilities across 35 auditable packages. The unpublished local project is excluded from advisory matching. Stage 7 adds no runtime dependency and does not change the lockfile. This is a Python advisory check, not a container-image or comprehensive security audit.

## Recovery and correctness evidence

| Boundary | Verified behavior |
|---|---|
| Concurrent duplicate delivery | One immutable event and one domain intent; receipt can be regenerated |
| Changed content or sequence reuse | Durable conflict quarantine preserves the first accepted event |
| Transaction failure | Injected outbox failure rolls back payload, identity, ordering and publication intent |
| Real process termination before commit | Disposable worker is killed inside its transaction; no partial event remains; pending recovery commits once |
| Real process termination after commit | Disposable worker is killed before Redis ACK; reclaimed delivery leaves exactly one SQL event |
| Pending ownership | An old consumer cannot acknowledge another owner's reclaimed entry |
| Additional consumer groups | Unread or pending entries prevent deletion and byte-budget release |
| Lost receipt | Real TLS publication is dropped before source processing; replay regenerates the receipt and clears the spool |
| Relay interruption | Publication followed by injected completion failure is retried after lease expiry; duplicate publication is expected |
| Outbox concurrency | Claims are exclusive; revision/token checks fence stale completion |
| Database restart | Original event identity and timestamp survive a clean restart |
| Validation and capacity | Clock, integer-overflow, malformed-envelope and all SQL budget limits fail without partial admission |
| Runtime permissions | Processor cannot modify immutable telemetry or registry identities; relay cannot read registry identities |
| Infrastructure startup failure | Redis unavailability is retried with bounded backoff |

Tests exposed and fixed three issues during implementation: an earlier rejection intent needed its payload replaced after a later valid commit; an already committed duplicate needed to retain its durable outcome after device disable; and consumer-group initialization needed to occur inside the infrastructure retry loop. Their regression tests pass.

## Documentation and limitations

The [runbook](../telemetry.md) explains startup, transaction boundaries, leases, receipt delivery, roles and cleanup. The README, delivery design and stage checklist now identify Stage 7 as implemented.

This is bounded local correctness evidence, not a 25,000–50,000 concurrent-device benchmark. SQL history/outbox retention and generalized multi-group cleanup are not automated. Domain delivery is at least once and later consumers must deduplicate effects. The shared budget row limits throughput; the receipt relay uses a single local MQTT identity. Redis AOF has a recent-write loss window, and PostgreSQL backup/restore validation remains future work.

All three test Compose projects were stopped and their containers/networks removed after verification. Named database/Redis volumes, ignored credentials and source spools were retained. No cloud operations were performed. Stage 8 health and notification work requires separate permission.
