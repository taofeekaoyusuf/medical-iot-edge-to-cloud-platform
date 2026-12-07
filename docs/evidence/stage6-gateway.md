# Stage 6 gateway verification

Final verification: 2026-12-07, local macOS ARM64, Python 3.14.7. No cloud resources were used.

## Results

- Full regression suite: **161 passed**, no skips, in **101.27 seconds**. Stage 6 adds 22 tests.
- Ruff lint and formatting passed across 53 Python files.
- Wheel and source distribution built successfully.
- The exact built wheel was installed in a separate non-editable environment. Imports resolved from site-packages; all 14 gateway tests that do not require infrastructure passed (eight infrastructure cases were deliberately deselected in this package-only check).
- The installed gateway CLI completed a three-second smoke run with one successful connection and no retries. A separate restricted-user Redis admission probe succeeded and its uniquely named test keys were removed.
- [Python dependency audit](stage6-dependency-audit.json): no known vulnerabilities across 35 auditable packages. The local project was excluded from advisory matching because it is not published on PyPI. Redis Python client version: 7.4.1.
- Redis server 7.4.12 uses a digest-pinned image. The audit above is not a container-image or comprehensive source-security audit.

The full-suite JUnit report and original audit output remain in ignored local artifacts. The earlier interrupted run was not counted as successful: its process output was unavailable, so final verification was rerun and recorded.

## Verified behavior

| Boundary | Evidence |
|---|---|
| Event validation | Topic/identity mismatch, malformed payloads, size limit and clock-age boundaries rejected |
| Status routing | Strict status observations enter a separate stream |
| Authorization | Desired disable is rejected before broker reconciliation; runtime PostgreSQL identity cannot mutate devices |
| Redis permissions | Runtime user cannot delete streams or write unrelated keys; anonymous/default-user authentication denied |
| Atomic capacity | Concurrent appends respect count limits; byte limits reject admission without trimming entries |
| Accounting integrity | Missing accounting for existing entries blocks admission |
| ACK ordering | Subscription ACK follows successful append; failures before enqueue withhold ACK |
| Post-enqueue failure | Real TLS reconnect redelivers the original payload with DUP; duplicate observations remain available for future deduplication |
| Redis outage | Supervisor reconnects and admits previously unacknowledged traffic after Redis returns |
| Restart persistence | Stream records survive a clean Redis restart with AOF |
| Memory admission | 1,000 injected arrivals cannot grow the application queue beyond 20 packets |
| Cancellation | Connection setup finishes before cleanup, preventing a connection opening after shutdown |

## Problems found and fixed

The first Redis startup failed because its image entrypoint attempted a user switch after capabilities were dropped. Direct server startup then exposed a data-volume ownership mismatch. A short-lived initializer now owns only the dedicated volume and has only the CHOWN capability; the Redis server retains no Linux capabilities.

A real persistence test found that Redis reported a successful restart while skipping AOF transaction records. Logs identified the disabled default user's command permissions during internal replay, matching the [upstream Redis issue](https://github.com/redis/redis/issues/14156). The default user remains disabled for authentication but has internal replay permissions. The same persistence test and authentication-denial tests subsequently passed. No AOF data was deleted to make the test pass.

A cancellation regression exposed cleanup racing a still-running connection-setup thread. The supervisor now shields setup and waits for it before closing.

The final whole-project run found duplicate pytest module names between gateway and simulator recovery tests. An explicit gateway test-package namespace fixed collection; the full 161-test run then passed.

## Limits

This stage demonstrates bounded local admission, not fleet throughput or horizontal scaling. The local profile uses one gateway certificate and one sequential admission worker. Redis AOF every-second flushing retains a recent-write loss window under abrupt host failure.

There is no telemetry database persistence, deduplication, consumer-group processing, real application receipt publisher or stream retention worker yet. Invalid traffic produces process-local reason counters rather than durable quarantine records. A successful Redis append is not a database commit; simulators continue retaining their source events.

All three local test Compose projects were stopped and their containers/networks removed after verification. Named Redis/PostgreSQL volumes, ignored credentials and source spools were retained. No private key, generated password or cloud resource was published.
