# Local device health and operational notifications

Stage 8 consumes persisted domain events and advisory MQTT status, maintains PostgreSQL health snapshots, and generates durable operational incidents. This is a synthetic local demonstration; it sends no email, SMS or external notifications.

## Start and inspect

From the project root, run `make health-up`. Setup applies the additive migration and configures separate health and notification database roles plus a restricted Redis health user. Setup restarts Redis, so finish setup before starting workers.

Run these foreground commands in separate terminals alongside an enrolled simulator:

```sh
uv run --locked python -m medical_iot.gateway run --seconds 120
uv run --locked python -m medical_iot.processor consume --seconds 120
uv run --locked python -m medical_iot.processor relay --seconds 120
uv run --locked python -m medical_iot.health consume --seconds 120
uv run --locked python -m medical_iot.health notify --seconds 120
```

Inspect an actual enrolled identity, substituting its ID below:

```sh
uv run --locked python -m medical_iot.health show --device-id PUMP-00001
uv run --locked python -m medical_iot.health list --device-id PUMP-00001
```

`show` returns one snapshot or null; `list` returns at most 100 incidents, including resolved incidents, newest first. To acknowledge an open incident, use its returned UUID:

```sh
uv run --locked python -m medical_iot.health ack --incident-id <incident-uuid> --actor local-operator
```

The actor is an audit label supplied by the local operator, not an authenticated public identity. File-protected local credentials authorize these commands. The [Stage 9 application API](api.md) provides OIDC-authorized access and derives acknowledgement actors from verified tokens.

## Health rules

Only events already present in `telemetry.events` can affect telemetry-derived health. The health worker reads the authoritative SQL payload and ingress timestamp; it does not trust a replacement payload in Redis. Per-device locking and the stored `(boot_sequence, sequence)` watermark suppress duplicate and older events without a growing processed-event ledger.

| Condition | Open | Recovery |
|---|---|---|
| OFFLINE | No qualifying heartbeat for 90 seconds | A current ordered heartbeat, generated within 90 seconds of trusted ingress and processed less than 90 seconds after ingress |
| BATTERY_LOW | Battery below 20% | Battery at least 25%; values 20–24 preserve the current condition |
| SENSOR_TEST_FAILED | Ordered diagnostic with this code and critical severity | Ordered SELF_TEST_OK with info severity |
| OCCLUSION_SIMULATED | Ordered diagnostic with this code and critical severity | Ordered SELF_TEST_OK with info severity |

For this simulator contract, SELF_TEST_OK explicitly recovers both simulated critical diagnostic rules. It does not resolve a low-battery or offline condition. These are operational demonstration rules, not clinical alarms.

A device starts with unknown liveness (`online=false`, `offline=false`). Its first accepted observation starts the 90-second deadline if no qualifying heartbeat exists. Only observed devices are tracked; registry entries that have never produced a domain/status observation are not swept. Older heartbeat replay and queue delay cannot falsely restore online state. Duplicate traffic cannot postpone expiry.

Status hints establish a connection identity ordered by boot and connection time. An offline hint applies only to the same current connection; it is terminal for that connection, and an older will cannot replace a newer connection. Equal-time different connection IDs are ambiguous and cannot supersede each other. Timestamp precision is normalized before comparison. Future status observations beyond the 30-second clock allowance are rejected. Status never independently proves online/offline health; heartbeat expiry is authoritative.

## Transactions, recovery and incidents

The `health-v1` Redis consumer group reads both `domain:v1` and `status:v1`. A consumer commits its health snapshot and any changed condition set in one SQL transaction before acknowledging Redis. Pending work is reclaimed after 60 seconds. Cleanup reuses Stage 7 ownership checks and preserves entries still needed by any consumer group.

A version increments only when the active condition set changes. Each such version creates one row in `health.outbox`, uniquely keyed by device/version. The notification worker processes this durable outbox directly in PostgreSQL. This refines the earlier design's extra transition stream: no additional Redis publication hop is necessary for the current local, single-database topology. Separate runnable workers and database roles remain in place.

The notification transaction locks the earliest undelivered transition per device with `FOR UPDATE SKIP LOCKED`, updates incidents and audit records, then marks that transition delivered. Competing workers skip locked work without overtaking earlier transitions for the same device. Transaction rollback releases the claim; there is no network operation inside this transaction and no separate lease expiry is needed.

A partial unique index allows one open incident per device/rule. Repeated faults are suppressed while open; recovery resolves once, and a later recurrence creates a new incident. Acknowledgement records attention and an audit row without resolving the fault. Repeated acknowledgement is a no-op. No manual resolution command bypasses recovery rules.

Sweepers lock due snapshots in batches of at most 100 and skip rows claimed by another worker. Each device is scheduled for a check ten seconds later; full batches trigger another pass immediately. The 90-second rule plus nominal ten-second polling is not a measured fleet-scale latency guarantee.

## Bounds and failure behavior

- Device IDs bound snapshots to the configured 50,000-identity namespace.
- At 100,000 retained condition transitions, health admission fails closed and leaves stream work pending. This also bounds incident/audit growth by the finite four-rule transition set. This is a row-count bound, not a physical-disk budget.
- Incident queries return at most 100 rows. Worker runs accept 1–3,600 seconds; operations inherit SQL connection, lock and statement timeouts.
- Infrastructure/capacity errors trigger jittered retry. Invalid transport records remain pending with an `invalid` counter; no automatic deletion or repair is performed. Inspect and repair through an explicit operator action. Such records do not prevent reading later entries.
- Redis AOF can lose recently published domain/status records during abrupt host failure. A domain outbox row already marked delivered is not automatically replayed to rebuild health; no automatic SQL backfill/rebuild command is implemented.
- Domain events deleted from SQL before downstream consumption would be invalid; no SQL retention worker is implemented. Preserve authoritative history until consumers finish.
- The health database role cannot mutate telemetry; the notification role cannot read it. The Redis health user is restricted to domain/status keys. Credentials remain in ignored `.local/health`.
- Health/incident history and delivered transitions have no automated retention. Public API authorization is implemented in Stage 9; monitoring dashboards, cloud deployment and fleet load validation remain later work.

Stop local services with `make gateway-down broker-down registry-down`; named volumes and private credentials remain intact. See [Stage 8 evidence](evidence/stage8-health.md) for verified results.
