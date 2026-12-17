# Stage 14 local capacity measurements

On 17 December 2026 the Mac sustained **50,000 simultaneous authenticated MQTT connections** across ten independent native Mosquitto listeners for at least 80 seconds. The [checkpoint and delivery measurements](stage14.json) cover two different workloads.

## Connection test

The Go driver uses a fresh P-256 client key, short-lived test certificate and MQTT 3.1.1 clean session for each synthetic pump. Each TLS 1.3 connection verifies the broker certificate. The private test CA is temporary and independent of registry enrollment. The Python harness restricts each publisher to its certificate identity's events topic. It starts one Paho observer per broker before the ramp. No device reconnects or gets replaced.

| Pumps | Broker count per shard including observer | Unique publishers seen in each round | Elapsed from reaching size through final PINGRESP |
|---:|---:|---:|---:|
| 100 | 11 | 100 | 0.011 s |
| 1,000 | 101 | 1,000 | 0.083 s |
| 5,000 | 501 | 5,000 | 0.239 s |
| 25,000 | 2,501 | 25,000 × 3 | 68.36 s |
| 50,000 | 5,001 | 50,000 × 3 | 80.28 s |

Each round requires a QoS 1 PUBACK on every socket and independent delivery of every distinct ID on the expected shard and topic. The last two sizes include two 30-second pauses. The driver requires a PINGRESP on every original socket after the last round. Broker counts come from $SYS/broker/clients/connected. Subtract ten observers from the aggregate. The ramp used groups of 100 at up to 400 connections/s. The driver reached 50,000 after 214.22 seconds including earlier holds.

This test exercises short JSON probes with MQTT keepalive disabled and explicit final pings. It measures concurrent broker sessions on loopback. It does not establish single-broker capacity, long-duration stability, failover between shards, or sustained processing of a 50,000-pump telemetry stream. The recorded ps RSS sums are point samples of the driver and brokers only. They exclude kernel socket memory, compressed pages and Python observers and cannot size the host. The ten brokers are isolated test processes outside Compose and kind.

## Python delivery with the existing backend

The gateway now keeps one database session per sequential worker and reads current registration status on each packet. Processor, relay, health and notification workers reuse role-specific connections with a fresh transaction per operation. The lock prevents shutdown racing a background SQL call. Broken connections are replaced on retry. Default independent store callers retain their original connection lifecycle.

Same Stage 13 Python workload before and after the change, one run per version on the same host. Times are seconds. Drain starts after sending or resuming processing and ends when receipts reconcile and the ingress stream empties. The p95 measures gateway receipt to the database timestamp inside the transaction.

| mTLS pumps | p95 before | p95 after | Drain before | Drain after |
|---|---:|---:|---:|---:|
| 10 | 1.561 | 0.960 | 2.609 | 2.022 |
| 25 | 1.898 | 2.586 | 4.410 | 3.011 |
| 50 | 4.081 | 2.116 | 10.021 | 2.406 |
| 50 with processor offline for 60 s | 65.972 | 61.681 | 12.633 | 2.204 |

Each version reconciled all 270 original payloads and receipts with 27 duplicate sends. The recovery step queued 110 observations. At 50 healthy pumps drain fell 76%. At 25 pumps p95 increased. Both larger healthy bursts exceeded the proposed two-second p95. Host load and timestamp differences can affect the measurements. These single runs do not establish a sustained throughput guarantee.

## Repeat locally

Tested on macOS ARM64, M1 Pro, 16 GiB, Go 1.25.4, Mosquitto 2.1.4 and the locked Python environment. Run from the project root. For 50,000 clients allow more than 50,000 descriptors per driver and over 100,000 available system-wide for both endpoints. Reserve loopback listeners 28000–28009 and source ports 32000–36999. Darwin SO_REUSEPORT allows each source port to serve ten distinct destinations without changing host settings. Start at 100 on a smaller machine. The harness stops its processes and removes temporary keys on exit.

```sh
uv sync --locked
mkdir -p artifacts
go vet experiments/live/main.go
go build -o artifacts/stage14-client experiments/live/main.go
uv run --locked python -m experiments.live_fleet 100
uv run --locked python -m experiments.live_fleet 50000
```

For delivery, use the dedicated disposable project test stack. The experiment enrolls synthetic devices, restarts the test broker and writes to artifacts/stage13. Save results between runs. Baseline revision 1c1bf5e uses the same delivery command.

```sh
make health-up
uv run --locked python -m experiments.delivery
make broker-up api-up
make lint test
make api-down gateway-down broker-down registry-down
```

The full suite passed 238 tests with one Starlette TestClient deprecation warning. Ruff passed on 116 Python files. Go vet and a rebuilt 100-client smoke test passed. The rollback test was rerun after strengthening its SQL assertion.
