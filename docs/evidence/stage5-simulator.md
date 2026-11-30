# Stage 5 simulator evidence

Verified locally on 2026-11-30. No cloud operations were performed.

## Automated checks

- Full suite: **139 passed**, no skips, in 66.16 seconds; Stage 5 adds 23 tests.
- Ruff lint and formatting: passed across 38 Python files.
- Wheel and source distribution: built successfully.
- New generation, spool, transport and runner tests first failed because their modules were absent, then passed after implementation.
- No runtime dependency was added or upgraded; the existing lockfile is unchanged.

Tests cover deterministic event manifests, all four event types, unique fleet ranges, persisted boot counters, abrupt process exit, a killed simulator CLI, real broker restart, scheduled disconnection, byte/count admission caps, expiry, replay fairness, pacing, immutable replay, rejected forged/malformed/retained receipts and PUBACK versus application-receipt retirement.

A review identified that an exception in the receipt callback could merely be logged by asyncio while the worker continued. A real TLS regression reproduced that behavior. The transport now preserves the exception and disconnects; the worker propagates the storage failure through its task group. Pending events remain on disk.

## Bounded live demonstration

[Machine-readable results](stage5-demo.json) record Python 3.14.7 on ARM64, ten separately enrolled device identities and a 70-second run against the local Stage 4 TLS broker. A scheduled outage began at second 5 and lasted 3 seconds.

| Measurement | Result |
|---|---:|
| Configured live identities | 10 |
| Peak simultaneous MQTT-CONNACK-confirmed clients | 10 |
| Successful connections, including reconnects | 20 |
| Connection errors | 0 |
| Added Python threads in the worker | 0 |
| Publication attempts | 140 |
| Pending distinct events after run | 110 |
| Pending payload bytes | 42,500 |
| Committed / rejected / overflow / expired | 0 / 0 / 0 / 0 |
| Final connected clients after cleanup | 0 |
| Elapsed time | 70.031 seconds |
| Whole demonstration process peak RSS | 62,324,736 bytes |

There is no telemetry processor or real commit-receipt publisher yet. The 30 extra attempts are replay of unreceipted source events after the 60-second interval. Retaining all 110 events is expected behavior, not a failed drain. The process RSS includes enrollment and manifest generation; it is not a per-connection memory estimate. Thread accounting uses Python's active thread count. This is a short local correctness demonstration, not a sustained capacity benchmark or broker-side connection census.

## Offline identity manifests

| Identities | Events at tick zero | Generation time | Actual MQTT connections |
|---|---:|---:|---:|
| 25,000 | 75,000 | 2.767 seconds | 0 |
| 50,000 | 150,000 | 5.993 seconds | 0 |

The fixed seed is 42 and the fixed start is 2026-11-30T00:00:00Z. Digests are in the JSON record. The automated test generates the 50,000-identity manifest twice and checks identical output. These numbers establish identity generation and deterministic content, not 25,000–50,000 concurrent TLS connections.

## Package verification

An initial non-editable environment sync reused an older cached local build with the same package version; simulator imports failed. Inspection confirmed the newly built wheel contains all six simulator modules. Installing that exact wheel with `uv pip install --no-deps --reinstall dist/medical_iot_platform-0.1.0-py3-none-any.whl` avoids confusing source-cache state with artifact contents. The exact installed wheel imported from site-packages and passed all 18 non-infrastructure simulator tests (five infrastructure tests were deliberately deselected in this package-only check). Its manifest CLI also ran successfully. The separate full suite passed all 139 tests without skips.

## Limits and retained state

The live worker cap is 50 devices; only ten were used in the measured demonstration. Synchronous local TCP/TLS setup and SQLite commits can stall the event loop. Worker resource aggregation, thousands of TLS connections, backend persistence, real receipts, monitoring and load scaling remain later work.

Test-created registry records and the named PostgreSQL volume are retained. Demo credentials and spool state remain under ignored `.local/`; test keys are temporary. No private keys, tokens or generated certificates are committed. The source spool is not a substitute for backups.

Both local test Compose projects were stopped after the final run. The registry volume and ignored demo spool were retained.
