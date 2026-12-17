# Medical IoT edge-to-cloud platform

What happens to an infusion pump event when the network drops after delivery but before the device gets confirmation? This Python simulator keeps a local copy. When it retries, PostgreSQL recognizes the event and the platform can issue another receipt without recording a second measurement.

**Synthetic devices only.** Everything runs locally. No patient information, physical pump control or cloud account is involved.

[Run the demo](docs/walkthrough.md) · [Operate and troubleshoot](docs/runbook.md) · [Review the measurements](docs/evidence/stage14.md) · [Explore the code](src/medical_iot)

## What was measured

| Workload | Result | Scope |
|---|---|---|
| [Live MQTT](docs/evidence/stage14.md) | 50,000 simultaneous mTLS clients for over 80 seconds | Ten local Mosquitto brokers, Go probes, three rounds and a final ping per client |
| [Python delivery](docs/evidence/stage14.md) | 270 original events reconciled across four runs with 27 repeat sends | Up to 50 pumps per run. At 50 healthy pumps, receipt drain fell from 10.02 to 2.41 seconds |
| [Kubernetes](docs/evidence/scaling.md) | One, two and four processors, plus pod replacement | Single-node kind, duplicate workload for one identity |
| [Compose](docs/demo.md) | One pump from certificate enrollment to authenticated API reads | The quickest way to inspect the whole application |

**Open performance question** — Can the full pipeline sustain the target event rate? The 50,000-client test measured broker connections. In the 50-pump delivery run, p95 from gateway receipt to database timestamp was 2.12 seconds, above the two-second target.

## How the local platform fits together

```mermaid
flowchart TB
    Pump["Python pump and local spool"] <-->|"mTLS and MQTT"| Broker["Mosquitto"]
    Registry["Device registry"] -->|Broker policy| Broker
    Broker --> Gateway["Gateway"]
    Gateway -->|Check identity| DB[("PostgreSQL")]
    Gateway --> Streams[("Redis Streams")]
    Streams --> Processor["Telemetry processor"]
    Processor -->|Event and outbox| DB
    DB --> Relay["Outbox relay"]
    Relay -->|Commit receipts| Broker
    Relay -->|Domain events| Streams
    Streams --> Health["Health worker"]
    Health -->|Snapshots and transitions| DB
    DB --> Notify["Incident worker"]
    Notify -->|Incidents| DB
    Keycloak["Keycloak"] -->|Signing keys| API["FastAPI"]
    API -->|Read views| DB
    API -->|Administration| Owners["Registry and notification APIs"]
    Owners --> DB
    Collector["Collector"] --> Prometheus --> Grafana
```

The collector polls Redis and PostgreSQL and receives sampled operational signals from services. The [walkthrough](docs/walkthrough.md) follows one event across the acknowledgement boundaries. The [runbook](docs/runbook.md) shows which processes move into Kubernetes.

## First run

> **[Live demo retest](docs/evidence/stage15.md)** — Smoke and recovery passed with CPU headroom. A repeat login timed out under heavy Kubernetes contention. Check [workstation load](docs/runbook.md#preflight) before presenting.

On macOS with Docker Desktop running, Git, Make, uv and Python 3.14 available, use a fresh terminal. Initial downloads need network access.

```sh
git clone --branch docs/stage-15-walkthrough https://github.com/taofeekaoyusuf/medical-iot-edge-to-cloud-platform.git
cd medical-iot-edge-to-cloud-platform
uv sync --locked
make demo-up
make demo-status
make demo-smoke
```

If issuer discovery times out, follow the [cold start steps](docs/runbook.md#if-the-first-startup-times-out). Look for fresh telemetry, advancing receipts and updated health. Open [Grafana](http://127.0.0.1:13000/d/iot-local) after several scrapes. Finish with `make demo-down` to keep persistent data. Use one profile at a time.

## Read the design

[Walkthrough verification](docs/evidence/stage15.md) · [Earlier test and recovery results](docs/evidence/stage13.md)

| Document | What it explains |
|---|---|
| [Authorized application API](docs/api.md) | Local OIDC, roles, queries, administration and startup |
| [Health and notifications](docs/health.md) | Local workers, health rules, incidents and operator commands |
| [Telemetry and receipts](docs/telemetry.md) | Transaction boundaries, pending recovery and receipt delivery |
| [Device Gateway](docs/gateway.md) | Local startup, admission rules, buffering and recovery limits |
| [Device simulator](docs/simulator.md) | Deterministic manifests, local TLS workers and source replay |
| [Device identity and certificates](docs/registry.md) | Stage 4 setup, administration, rotation and revocation |
| [Local development](docs/development.md) | Setup, checks, service scaffolds and MQTT experiment |
| [Simulator evidence](docs/evidence/stage5-simulator.md) | 50,000-identity manifests, ten-device TLS replay and recovery tests |
| [MQTT evidence](docs/evidence/mqtt-feasibility.md) | Measured 10/100/1,000-client results and limits |
| [Implementation plan](tasks/plan.md) | Stages, tools, reasons, dependencies, and approval gates |
| [Task checklist](tasks/todo.md) | Small implementation tasks and verification requirements |
| [Local architecture](docs/architecture/local.md) | Services, trust boundaries, Compose and local Kubernetes |
| [Cloud architecture](docs/architecture/cloud.md) | Portable deployment, Azure mapping, optional IoT Hub, migration gates |
| [Event contracts](docs/contracts/events.md) | MQTT topics, field definitions, examples, receipts, ordering |
| [API contracts](docs/contracts/api.md) | Endpoints, authorization, errors, pagination, registration |
| [Data and delivery](docs/data-and-delivery.md) | Ownership, transactions, deduplication, queues, retention |
| [Security](docs/security.md) | Certificates, ACLs, application identity, secret handling |
| [Operations](docs/operations.md) | Monitoring, scaling, outages, recovery, resource limits |
| [Acceptance criteria](docs/acceptance.md) | Proposed testable targets and evidence requirements |
| [Architecture decisions](docs/decisions/0001-platform-boundaries.md) | Rationale, alternatives, and consequences |
| [Source notes](docs/sources.md) | Official documentation used to check technical constraints |

## Separate development checks

Install the locked development environment and run the local checks:

```sh
uv sync --locked
make lint
make test-unit
make api-up
make broker-up
make test
make api-down
make gateway-down
make broker-down
make registry-down
```

See [development](docs/development.md) for prerequisites, scaffold startup and experiment commands. Stage 3 has a separate plaintext feasibility harness; Stage 4 has its own mutual-TLS broker. Both bind only to loopback.

[Portfolio repository](https://github.com/taofeekaoyusuf/MyPortfolioProjects/tree/docs/stage-15-walkthrough) · [Contributor instructions](AGENTS.md)
