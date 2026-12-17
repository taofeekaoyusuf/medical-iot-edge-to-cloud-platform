# Medical IoT edge-to-cloud platform

A staged Python platform for 25,000–50,000 simulated infusion pumps, with authenticated MQTT ingestion, asynchronous processing, device health, operational notifications, and an authorized API. All device data is synthetic; the project does not control real equipment or contain patient information.

**Status: Stage 13 local testing completed.** [Measurements](docs/evidence/stage13.md) cover 50 authenticated pumps, 1,000 plaintext MQTT clients and 50,000 offline identities. **Live fleet capacity remains unverified.** FastAPI exposes bounded fleet queries and role-protected administration using local Keycloak access tokens. Registry and notification owner APIs retain mutation and audit responsibilities. [Local monitoring](docs/monitoring.md) adds Prometheus, Grafana and sampled JSON logs. Future cloud architecture is documented; no cloud resources are provisioned.

For the hybrid kind and Compose profile, see the [Kubernetes runbook](docs/kubernetes-runbook.md) and [scaling measurements](docs/evidence/scaling.md). Use one profile at a time.

Start with the [Compose runbook](docs/demo.md) and [verification results](docs/evidence/stage11-demo.md). Run `make demo-up`, `make demo-smoke` and `make demo-down` from the repository root. Stop this stack before using the separate development harnesses below.

## Read the design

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

## Getting started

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

See [development](docs/development.md) for prerequisites, scaffold startup and experiment commands. Stage 3 has a separate plaintext feasibility harness; Stage 4 has its own mutual-TLS broker. Both bind only to loopback. Architecture diagrams describe the eventual platform, not completed capabilities.

The repository is public under [taofeekaoyusuf](https://github.com/taofeekaoyusuf/medical-iot-edge-to-cloud-platform), and is linked from [MyPortfolioProjects](https://github.com/taofeekaoyusuf/MyPortfolioProjects) as a submodule. See [AGENTS.md](AGENTS.md) for project rules. Stage 14 and later stages require new permission.
