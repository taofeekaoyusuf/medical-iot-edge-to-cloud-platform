# Stage 7 telemetry persistence and commit receipts

The processor turns validated Redis ingress observations into immutable PostgreSQL telemetry. A transactional outbox publishes domain observations and application receipts. The simulator removes an event only after the matching receipt, closing the source-to-database acknowledgement path.

## Run locally

Run setup from the repository root before starting workers:

```sh
uv sync --locked
make processor-up
```

Setup applies the additive telemetry migration, creates dedicated runtime roles and a receipt-relay certificate, updates Redis ACLs and reconciles the broker. It restarts the local Redis/broker harnesses; do not run setup during a demonstration that needs uninterrupted connections.

Start each worker in a separate terminal:

```sh
uv run --locked python -m medical_iot.gateway run --seconds 120
uv run --locked python -m medical_iot.processor consume --seconds 120
uv run --locked python -m medical_iot.processor relay --seconds 120
```

Then run an enrolled [simulator](simulator.md). Commands above are separate foreground processes, not a single shell pipeline. The consume/relay commands accept 1–3,600 seconds and print processed/retry counts at shutdown. The generic Stage 3 HTTP scaffolds do not represent these implemented workers.

## PostgreSQL transaction

Migration `0002_telemetry` adds the telemetry schema without dropping registry data.

| Table | Stored invariant |
|---|---|
| event_keys | Global primary key (device_id, event_id), canonical-content digest and original acceptance/commit timestamp |
| events | First accepted payload and trusted ingress metadata, one row per event identity |
| boots | One boot UUID for each device/boot counter |
| sequences | One event identity for each device/boot counter/sequence |
| quarantine | Bounded digest, reason and safely known identifiers; no raw malformed sample |
| outbox | Receipt/domain publication intent with revision, claim token, lease and delivery time |
| budget | Transactional count and payload-budget reservations |

For a new event the processor validates the ingress envelope and event again, checks both ingress-time and current-time replay limits, and confirms active/rotating registration. It shares the registry's advisory lock with readers while administrative changes take the exclusive lock. A per-device transaction lock serializes competing event/sequence decisions.

The same transaction reserves capacity, records boot/sequence identity, inserts the global event key and immutable payload, and creates both domain and receipt intents. Any failure rolls all of them back. SQL transactions are bounded to 30 seconds; statements have a five-second limit and lock waits three seconds.

Same-key/same-content replay produces no extra telemetry row and reactivates the receipt intent with the original timestamp. Canonical serialization makes JSON formatting/key order irrelevant. Same-key/different-content, a conflicting boot UUID or a reused sequence is quarantined as EVENT_CONFLICT; the original event is unchanged.

A previously committed duplicate retains its committed outcome even if the device has since been disabled. This reports an existing durable fact; it does not admit new disabled-device data. New events from disabled, pending or unknown identities are rejected. A later valid commit also replaces any earlier rejection intent for the same content.

Boot and sequence counters must fit positive signed 64-bit integers for storage. Excessive values are permanently rejected as SCHEMA_INVALID rather than causing an endless database-overflow retry.

## Redis consumer recovery and cleanup

The processor uses group `telemetry-v1` on `ingress:v1`. It reads one observation at a time and reclaims pending work after 60 seconds with XAUTOCLAIM. A SQL failure leaves Redis work pending. If the process dies after SQL commit but before Redis acknowledgement, another consumer repeats the transaction's duplicate path and regenerates the receipt.

Cleanup runs only after a committed PostgreSQL outcome, including a durable quarantine decision. A Lua operation checks pending ownership, acknowledges the entry, and examines every consumer group's delivered position and pending entries. It deletes the entry and releases its recorded byte usage only if every group has finished with it. An old consumer cannot acknowledge an entry reclaimed by another owner.

No blind stream trimming is used. Missing/insufficient byte accounting fails closed. Byte release follows deletion, so a partial Redis script failure may conservatively overcount, never undercount retained data.

The current profile has one telemetry group. If another group is added, retained entries need a later cleanup invocation after that group finishes; this stage does not include a general periodic multi-group retention sweeper. Status and domain streams are consumed separately by the [Stage 8 health worker](health.md).

## Outbox and receipt delivery

The relay claims pending rows with FOR UPDATE SKIP LOCKED, assigns a 60-second lease/token, commits the claim, then performs network I/O outside the SQL transaction. The runtime loop claims one row at a time.

- Domain records go to bounded `domain:v1`, with schema version, device/event IDs, original event payload, trusted received_at and committed_at.
- Receipts go to the device's protected MQTT receipt topic using QoS 1, without retention, under the separate `platform-receipts` certificate identity.
- Only a successful publication is followed by a delivery update matching the claimed token and revision.

If publication succeeds but the delivery update fails, lease recovery republishes. Duplicate domain/receipt delivery is expected. The Stage 8 health worker deduplicates domain effects through ordered state watermarks. A simulator ignores an already-retired receipt.

A duplicate event reactivates receipt publication even if the prior row was already marked delivered. Revision/token checks prevent an older relay completion from marking a newer request delivered. A lost receipt therefore does not require reinserting telemetry.

Permanent rejection receipts contain a reason code and no committed_at. They are issued only when both identifiers were safely validated. Unidentifiable malformed observations are quarantined without a receipt; their source may eventually expire within its bounded policy. Deterministic validation failures are quarantined immediately; infrastructure failures are retried rather than being classified as poison data after an arbitrary retry count.

## Local resource and security boundaries

| Limit | Behavior |
|---|---|
| 100,000 retained telemetry events | Stop new SQL admission at capacity |
| 64 MiB canonical event payload bytes | Conservative local payload budget, excluding index/outbox overhead |
| 10,000 quarantine records | Stop rejection admission instead of silently evicting evidence |
| 200,000 outbox rows, including delivered rows | Stop new intent creation at capacity |
| Redis streams | Existing 100,000-entry/256 MiB admission bounds and server noeviction limit |
| Pending/outbox lease | 60 seconds; crash tests shorten or expire leases explicitly |
| Worker network/database work | Sequential bounded operations, with jittered backoff on infrastructure/capacity errors |

These are small demonstration limits, not a measured physical-disk budget or 50,000-device throughput claim. The budget row serializes reservations and is a deliberate local throughput bottleneck. Retention/expiry of SQL history, delivered outbox records and quarantine is not automated; do not delete deduplication state while source replay is possible.

The processor database role may insert telemetry and update budget/outbox state but cannot alter immutable event payloads or registry identities. The relay database role can only read/update outbox state. Redis processor and relay users have separate ingress/domain permissions. The receipt certificate can publish only receipt topics and does not displace the gateway connection.

Keys/passwords stay under ignored `.local/processor`; administrative setup alone accesses the CA and database owner. The inherited gateway service credential still has receipt permissions for earlier tests, but the Stage 7 relay uses its dedicated identity. Certificate renewal and automated lifecycle monitoring remain later work.

Redis AOF every-second flushing still permits recent-write loss on abrupt host failure. Source replay covers missing ingress within its finite window; PostgreSQL receipts prove a committed transaction, not immunity to later disk loss. Backups and restore testing remain a separate stage.

## Verification and cleanup

```sh
make processor-up
make broker-up
make lint
make test
make build
make gateway-down broker-down registry-down
```

Shutdown preserves registry/telemetry and Redis volumes, source spools and credentials. See [Stage 7 evidence](evidence/stage7-telemetry.md) for measured test results. Health and notifications are implemented in Stage 8; monitoring and cloud deployment remain later work.

References: [PostgreSQL locking clauses](https://www.postgresql.org/docs/18/sql-select.html), [Psycopg transactions](https://www.psycopg.org/psycopg3/docs/basic/transactions.html), [Redis pending recovery](https://redis.io/docs/latest/commands/xautoclaim/).
