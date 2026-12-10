# Stage 5 local simulator

The simulator emits synthetic infusion-pump observations, stores them before publication, and replays pending bytes over authenticated MQTT. It never controls real devices. The live local profile is capped at 50 devices per worker; 25,000 and 50,000 identity manifests are separate offline generation checks, not concurrent-connection benchmarks.

## Reproduce a deterministic manifest

From the repository root:

```sh
uv sync --locked
uv run --locked python -m medical_iot.simulator manifest --count 25000 --seconds 1
uv run --locked python -m medical_iot.simulator manifest --count 50000 --seconds 1
```

These commands stream events into a SHA-256 digest and print counts; they open no sockets and retain no fleet-sized payload list. The default seed is 42 and the fixed manifest start is 2026-11-30T00:00:00Z. A manifest is identical for the same seed, start, range and duration. Different shards use disjoint `--first` / `--count` ranges. Duration is 1–3,601 seconds.

| Observation | Schedule relative to each boot |
|---|---|
| Heartbeat, battery, firmware and reported connectivity | Every 30 seconds, including tick zero |
| Operational rate and remaining volume | Every 10 seconds, including tick zero |
| Diagnostic self-test or low-battery event | Every 300 seconds, including tick zero |
| Synthetic successful firmware change | Every 3,600 seconds after boot |

All measurements are synthetic scenario parameters. Each generated event passes the shared strict event validator. Sequence numbers increase within a boot; UUIDs derive from seed, identity, boot counter, start and sequence. Network jitter and real connection times are intentionally not part of deterministic manifest reproducibility.

## Enroll and run local devices

1. Run `make registry-up` to start PostgreSQL and the TLS broker and refresh its one-day CRL.
2. Enroll an unused device using the [registry enrollment example](registry.md#enrollment-example). Save the returned public certificate as `PUMP-00010.pem` next to `PUMP-00010.key` in `artifacts/enrollment`. Keep the private key mode 0600.
3. Start the worker below. Its spool directory is created with mode 0700. Reuse that exact directory for subsequent runs of the same device, seed and limits.

```sh
uv run --locked python -m medical_iot.simulator run \
  --first 10 --count 1 --seconds 70 \
  --credentials artifacts/enrollment \
  --spool .local/simulator/worker-00010 \
  --outage-at 5 --outage-seconds 3
```

For multiple devices, enroll every identity in the selected contiguous range and put its individual certificate/key pair in the same credential directory. Workers never self-register or use the service credential as a device. Do not assign overlapping ranges to different workers: the local broker allows one live connection per certificate identity, and overlapping workers would displace each other.

Traffic is pinned to loopback TLS port 18884. Certificate validation and hostname verification are enabled. Each device subscribes only to its receipt topic, publishes QoS 1 events, and emits a retained online status with a corresponding offline will. A will describes an ungraceful disconnect; normal shutdown does not issue a will. Status remains advisory, not an authoritative health implementation.

The run reports configured identities, peak simultaneous connections confirmed by MQTT CONNACK, successful connection count including reconnects, errors, Python threads added and spool accounting. Final connected count is zero after cleanup. Five connection attempts/second and twenty event publications/second are shared limits for the worker. Status publications occur during the paced connection setup. Runtime is capped at one hour.

The scheduled outage closes the worker's connections and suspends reconnect attempts for the selected interval. Real broker restart and process-kill recovery have separate automated tests. Reconnect uses seeded full jitter with exponential delay capped at 60 seconds. MQTT sessions request a ten-minute expiry; correctness relies on source replay rather than broker persistence.

## Source durability and limits

SQLite uses FULL synchronous commits with rollback journaling. A local advisory file lock prevents two processes sharing the same spool. Configuration is persisted and checked on reopen. A new process run advances each device's durable boot counter before producing anything. Unreceipted payloads from prior boots retain their original IDs and bytes.

| Limit | Behavior |
|---|---|
| 10,000 pending events or 64 MiB of payload per worker | Retain existing entries; count each skipped scheduled sample as `overflow` |
| 24-hour event age | Delete expired payloads and increment persistent `expired` summary |
| 128 MiB SQLite database ceiling | Storage failure stops the worker; no success claim or silent eviction |
| Rollback journal | May temporarily add up to another database-sized file; allow roughly 256 MiB plus filesystem overhead |
| Replay batch | At most ten per device per pass, within the shared publication rate |
| Receipt timeout | Original payload becomes eligible again 60 seconds after its attempt |
| Fresh heartbeat slot | One replay-batch slot favors a heartbeat generated within 90 seconds; remaining slots drain oldest entries |

At capacity the scheduled sample is counted but not admitted; the implementation does not store every skipped event ID. Summary counters are bounded by a fixed set of categories. Expired and rejected counts survive process restart. Sequence gaps caused by skipped samples remain visible. Generation and publication are separate: buffering continues during a network outage until the cap.

PUBACK does **not** retire an event. Only a strictly validated, non-retained receipt on the matching protected device topic removes the matching event. Committed receipts require a timestamp; permanent rejections require one of the documented reason codes. Unknown fields, duplicate JSON keys, wrong identities, unmatched IDs and retained receipts are ignored. Authentication is provided by mutual TLS and broker receipt-publisher ACLs, not by a signature inside JSON.

Stage 6 implements gateway buffering; the [Stage 7 processor](telemetry.md) implements telemetry persistence and real database commit receipts. Run the gateway, processor and receipt relay alongside the simulator to clear committed events. Without these workers, demo runs accumulate pending events and eventually overflow/expire. Simulator-only test fixtures publish synthetic receipts to test its boundary; Stage 7 integration tests additionally verify real database commits.

## Recovery and cleanup

Restart the same command against the same spool after a process failure. A pending attempt may wait up to 60 seconds before replay. Do not delete the spool to reset a provisioned device: losing its persisted boot counter requires an explicit reprovision/reset procedure. Back up source state if it matters; losing the source disk is outside the delivery guarantee.

A receipt-storage exception is propagated out of the MQTT callback to the worker, stops its task group and preserves pending events. An unexpected SQLite failure also stops the run. There is no automatic repair of corruption or disk exhaustion.

After a run:

```sh
make registry-down
```

This preserves the named registry volume and ignored credentials/spools. Do not use volume deletion for routine cleanup.

## Scope and implementation notes

The transport uses Paho's external socket callbacks on one asyncio loop. TCP/TLS establishment is synchronous with a two-second connection timeout, and SQLite commits are synchronous. These simplify bounded local correctness testing but can stall the loop. The 50-device cap is a guardrail, not evidence that 50 devices have been benchmarked. Large TLS fleets, sustained throughput, event-loop latency and aggregate worker resource budgets require later measured work.

The original Stage 3 adapter remains an isolated plaintext feasibility experiment. The packaged Stage 5 transport carries its own bounded TLS/receipt behavior, so installed wheels do not import experiment code.

References: [Paho client API](https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html), [Python SQLite API](https://docs.python.org/3.14/library/sqlite3.html), [event contracts](contracts/events.md), [delivery design](data-and-delivery.md).
