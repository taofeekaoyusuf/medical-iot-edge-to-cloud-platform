# Stage 8 health and operational notification verification

Verified locally on 2026-12-10, macOS ARM64, Python 3.14.7. No cloud resources or external notification channels were used.

## Final tests

The full regression suite passed **208 tests**, with no failures or skips, in **151.09 seconds**. Stage 8 adds 20 tests. The original JUnit report is retained in ignored `artifacts/stage8-tests.xml`.

Ruff lint and formatting passed across 84 Python files. The wheel and source distribution built successfully. No runtime dependencies or lockfile versions changed.

The exact built wheel was installed over a separate environment populated from the lockfile. Imports resolved from site-packages. Seven rule tests and the local worker integration test passed against that wheel (**8 passed in 6.99 seconds**). Both three-second worker CLI smoke runs completed with zero retries and zero invalid records.

## Dependency audit

The [Python dependency audit](stage8-dependency-audit.json) reports no known vulnerabilities across 35 auditable packages. The unpublished local package is excluded from advisory matching. This does not constitute a container-image scan or comprehensive security audit.

## Verified behavior

| Area | Evidence |
|---|---|
| Ordered health | Older events and prior boots cannot reverse current battery/health state |
| Heartbeat freshness | Late ingress, delayed processing and stale replay cannot falsely restore online status |
| Offline expiry | Boundary tests cover 89 versus 90 seconds; duplicate traffic cannot defer expiry |
| Battery hysteresis | Below 20 opens, 20–24 preserves state, 25 or above recovers |
| Diagnostic recovery | Critical simulated fault remains until an ordered informational SELF_TEST_OK |
| Connection hints | Old wills cannot replace new connections; hints do not change authoritative liveness |
| Timestamp precision | Fractional-second connection times preserve temporal order; future hints are rejected |
| Concurrent processing | Duplicate health input yields one transition; concurrent sweepers do not duplicate expiry |
| SQL atomicity | Injected health/incident failures roll back state, incident and transition delivery together |
| Incidents | Duplicate consumers preserve one open incident; acknowledgement is idempotent and does not resolve |
| Recurrence | Recovery resolves once; a later fault opens a new incident |
| Pending recovery | A committed health update replayed before Redis ACK creates no second transition |
| Worker integration | Real Redis domain/status observations reach restricted-role PostgreSQL health and incident workers and are safely retired |
| Permissions | Health cannot modify telemetry, notifications cannot read telemetry, and health Redis credentials cannot write ingress keys |
| Capacity | Exhausted transition budget rolls back admission without creating partial state |

## Implementation refinements and fixes

The notification worker consumes the durable SQL health outbox directly, in device-version order, rather than adding another Redis transition stream. Claim, incident effects, audit and delivery marking share one transaction; crash recovery uses database rollback and skip-locked row claims. The [runbook](../health.md) explains this local topology refinement.

An integration test exposed a backlog delay when an idle status stream blocked each domain read. Nonblocking, fair polling removed that delay. Timestamp normalization prevents string-format precision from reversing connection order. Expiry is also evaluated during event processing so repeated stale observations cannot defer the sweeper indefinitely.

The first installed-wheel integration run exposed a test assumption that three seconds would drain the shared domain queue. Inspection found 33 unread records, zero pending records and no worker errors. The test now waits for its own domain/status IDs and incident within bounded deadlines; it does not truncate earlier traffic.

Persistent local fixtures eventually exceeded one sweep batch. Tests now drain bounded batches instead of assuming fewer than 100 tracked devices; retained user/test data was not truncated to obtain passing results.

## Limits

These tests demonstrate local correctness, not 25,000–50,000-device throughput or fleet-wide timeout latency. Only observed devices are tracked. Snapshot count is bounded by the identity namespace and retained transitions are capped at 100,000; history retention is not automated. Invalid transport records remain pending for operator inspection.

Redis recent-write loss can leave downstream health incomplete after outbox delivery is recorded; no automatic SQL backfill/rebuild exists. Acknowledgement actor names are local audit labels, not public authenticated identities. Public API/OIDC, centralized monitoring and cloud operations remain later stages.

## Cleanup and publication

All three local test Compose projects were stopped after verification; their containers and networks were removed while named PostgreSQL/Redis volumes, ignored credentials and source spools were preserved. Final documentation and publication checks were completed on 2026-12-11. Stage 9 requires separate permission.
