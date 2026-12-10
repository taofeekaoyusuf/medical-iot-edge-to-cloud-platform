# Stage 6 local Device Gateway

The gateway validates MQTT observations, checks current device registration and appends accepted observations to bounded Redis Streams. It acknowledges its MQTT subscription only after Redis admission succeeds. This is asynchronous buffering, not a telemetry database commit.

## Run locally

From the repository root:

```sh
uv sync --locked
make gateway-up
uv run --locked python -m medical_iot.gateway run --seconds 60
```

In another terminal, run an enrolled [Stage 5 simulator](simulator.md). The gateway duration is bounded to 1–3,600 seconds. Its final JSON report contains successful connections, retries, peak sampled queue depth, enqueued observations, acknowledgements queued to MQTT and rejection counts. An acknowledgement count does not prove that the broker received the ACK before a connection failed.

`gateway-up` starts the Stage 4 identity harness, refreshes the broker CRL, initializes local gateway credentials and starts the separate Stage 6 Redis harness. Repeat it after a long pause; CRLs last one day. The CLI worker is the implemented gateway; the original generic HTTP service scaffold still does not represent gateway readiness.

Only one gateway instance should use this local service certificate. The broker derives its client ID from the certificate identity. Horizontal replication requires distinct service identities and a separately verified subscription strategy in later work.

## Admission contract

1. Receive through mutual TLS on loopback port 18884. The broker enforces device topic permissions.
2. Validate the topic, the 8 KiB application payload limit and the strict event/status schema. Event identity must match the topic. Events more than 30 seconds in the future or older than 24 hours are rejected.
3. Read the registry with the dedicated `gateway_reader` role. Only active or rotating devices are admitted; disabling/disabled, pending and unknown identities are rejected. There is no authorization cache.
4. Add server-owned metadata: arrival time, topic, authenticated device ID, local broker shard and a fresh ingress UUID.
5. Atomically admit into `ingress:v1` for telemetry or `status:v1` for advisory connection hints. Each entry has an `observation` JSON field containing the original UTF-8 payload and trusted metadata.
6. Queue the QoS 1 subscriber ACK only after the append succeeds.

Malformed, disabled, retained telemetry and non-QoS-1 traffic are counted by bounded reason codes and excluded from the streams. Rejected QoS 1 packets are ACKed to avoid an endless poison-message loop. These counters are process-local; this stage does not persist quarantine records or publish permanent-rejection receipts. Status hints may be retained and are not telemetry events.

A registry check can race a later administrative change. The Stage 7 processor revalidates registration before authoritative persistence. This gateway does not claim that a registry read and Redis append are one transaction.

## Bounds and recovery

| Boundary | Local policy |
|---|---|
| MQTT receive window | 20 in-flight QoS 1 packets |
| Gateway application queue | 20 packets plus one being processed |
| MQTT packet ceiling | 16 KiB including protocol/topic overhead |
| Application payload ceiling | 8 KiB |
| Redis stream admission | 100,000 entries or 256 MiB encoded observation bytes per stream |
| Redis memory | 384 MiB with no eviction, under a 512 MiB container limit |
| Redis connections | Runtime pool capped at four; no automatic client retries |
| Redis operations | Two-second connect and socket timeouts |
| Registry reads | One sequential async read; three-second connection/statement limits |
| Reconnect | Jittered exponential backoff capped at 60 seconds |

The gateway uses one Paho network thread and one sequential asyncio admission worker. Blocking connection setup/teardown uses the asyncio executor. There is no thread per device. Cancelling during connection setup waits for that bounded setup before closing, preventing a connection from opening after cleanup.

Overflow, Redis errors, registry errors or an interrupted MQTT session close the subscription without acknowledging unadmitted traffic. Redis admission checks limits inside a Lua script. It reserves bytes before XADD because Lua errors do not roll back earlier writes: a failed append may conservatively overcount, but must not undercount stored entries. Missing accounting for an existing stream blocks further admission.

Do not independently delete byte-accounting keys or trim streams. No consumer, trimming job or automatic accounting repair exists yet. Capacity exhaustion requires diagnosis and later coordinated consumption/retention, not blind deletion of unprocessed events.

If enqueue succeeds but the ACK is lost, redelivery can create another Redis entry for the same event. The [Stage 7 processor](telemetry.md) supplies database deduplication and commit receipts. Simulators retain events in their source spools and replay them after their receipt timeout until an application receipt arrives.

## Persistence and security

Redis is bound on the host only to 127.0.0.1:16379, uses generated passwords and AOF with `appendfsync everysec`. The named volume survives routine shutdown. Clean restart persistence is tested; the every-second profile still permits recent-write loss on abrupt host/power failure. Source replay remains essential.

The runtime Redis user can access ingress/status keys and admission commands, but cannot delete streams or write unrelated keys. The PostgreSQL role can read registry devices but cannot mutate them. Bootstrap alone uses administrative credentials. Secrets live under ignored `.local/gateway`, with mode 0600 files in a mode 0700 directory.

Redis 7.4 AOF transaction replay can incorrectly recheck the disabled default user's command permissions. The configuration keeps that user **off**, with internal replay permissions; tests verify both persistence and denial of anonymous/default-user authentication. See the [upstream issue and workaround](https://github.com/redis/redis/issues/14156).

The Redis container runs as root to read restricted local config files, with all capabilities dropped, no-new-privileges and a read-only root filesystem. A separate short-lived initializer has only CHOWN capability to set the dedicated data-volume owner. It does not mount host directories. This is a local development profile, not a production container-hardening claim. The Redis container receives no registry database password.

The inherited platform-gateway MQTT credential also has receipt-publication permission for earlier tests. This worker never publishes receipts. Separating gateway and future receipt-relay identities is later deployment work.

## Tests and cleanup

```sh
make gateway-up
make broker-up
make lint
make test
make build
make gateway-down
make broker-down
make registry-down
```

These shutdown commands preserve named volumes, certificates and simulator spools. Avoid volume deletion for routine cleanup.

See [Stage 6 evidence](evidence/stage6-gateway.md). No fleet-scale throughput, production availability, telemetry persistence, real commit receipts or cloud deployment is claimed.

Implementation references: [Paho manual acknowledgement API](https://eclipse.dev/paho/files/paho.mqtt.python/html/client.html), [Redis Lua execution](https://redis.io/docs/latest/develop/programmability/eval-intro/), [Redis Python client](https://redis.io/docs/latest/develop/clients/redis-py/).
