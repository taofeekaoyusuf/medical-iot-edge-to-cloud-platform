# Present the platform in ten minutes

Start with the [first run](../README.md#first-run) before presenting. Allow extra time for image downloads and issuer startup. Use the [operations guide](runbook.md) for preflight checks and recovery. Keep private terminals and generated credentials off screen.

## Minutes 0–2 · Introduce the failure

“Imagine a pump sends an event and loses connectivity. The broker may have received it, or the database may already have committed it. Retrying is necessary, but an extra database record would distort the history.”

Show the [simulator](../src/medical_iot/simulator) and [event contract](contracts/events.md). Point out that the device ID identifies a pump and the event ID identifies one observation. Two readings with the same battery value can still be different observations.

## Minutes 2–5 · Follow one successful event

```mermaid
sequenceDiagram
    participant P as Pump spool
    participant B as Mosquitto
    participant G as Gateway
    participant R as Redis
    participant W as Processor
    participant D as PostgreSQL
    participant L as Relay
    P->>B: Publish pending event at QoS 1
    B-->>P: MQTT PUBACK
    Note over P: Keep the pending copy
    B->>G: Deliver on authorized topic
    G->>D: Read current device status
    G->>R: Append validated observation
    G-->>B: Acknowledge subscriber delivery
    W->>R: Read consumer group
    W->>D: Deduplicate and commit event plus outbox
    W->>R: Acknowledge committed work
    L->>D: Claim receipt
    L->>B: Publish application receipt
    B-->>P: Matching committed receipt
    Note over P: Retire pending copy
```

The diagram shows a successful path. The relay can claim committed work independently of Redis cleanup. The two MQTT acknowledgements belong to different connections. Neither proves a database commit.

Run `make demo-smoke`. The [check](../demo/check.py) rejects anonymous access, obtains a private viewer token and checks fresh telemetry, health and receipt progress for PUMP-00001. Explain why a green container alone cannot demonstrate this.

## Minutes 5–8 · Interrupt processing

Open [Grafana](http://127.0.0.1:13000/d/iot-local) and run `make demo-recover` in the standalone Compose profile. Allow extra time on a busy machine. The drill stops the processor, records new pending IDs, restarts Redis and resumes processing. Look for pending work followed by fresh records, advancing receipts and updated health. A short backlog can disappear between scrapes.

Ask what would happen if the processor died just after SQL commit. The next consumer can reclaim the pending entry after 60 seconds. The [store](../src/medical_iot/processor/store.py) checks the device and event ID plus content digest. An identical retry can generate a receipt again. A conflicting payload must not replace the original. Source replay can also repair missing ingress, so this drill alone cannot prove Redis retained every write.

## Minutes 8–10 · Defend the measurements

Show the [before and after table](evidence/stage14.md) and [raw checkpoints](evidence/stage14.json). At the largest checkpoint each broker reported 5,001 clients. Subtract one observer per broker. Each observer also saw every expected pump in each round. The driver never replaced failed sockets.

| Interview question | Answer to demonstrate |
|---|---|
| Why keep an outbox? | A SQL transaction records both the measurement and publication intent. A relay outage delays the receipt without losing that intent. Publication may repeat. |
| Why reuse database sessions? | Reconnecting for each packet added overhead. Each worker now reuses a session while reading current authorization and keeping transaction boundaries. The 25-pump p95 increased in the measured run, so repeat the experiment before predicting latency. |
| Why can four processors disappoint? | A duplicate burst for one pump contends on the same lock. Compare independent devices and inspect database headroom before adding workers. |
| What is the next capacity test? | Step up sustained unique-device traffic through gateway, Redis, SQL and receipts. Measure pending age, p95, storage growth and reconciliation over time. The broker test bypasses these stages. |
| What prevents production use? | Workstation trust assumptions, finite replay, local keys, single-host storage and incomplete fleet testing. This is a synthetic engineering exercise. |

Finish with `make demo-down`. For a longer session, use the [Kubernetes exercise](runbook.md#hybrid-kubernetes-exercise) separately.
