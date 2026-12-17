# Operating the local demonstration

Use this guide from the repository root. Start with [installation](../README.md#first-run) or go straight to the [presentation](walkthrough.md) if the stack is already healthy. All data should be synthetic.

## Preflight

The tested workstation was an Apple M1 Pro with 16 GiB RAM. Docker Desktop had access to 10 CPUs and about 7.75 GiB. This describes the test host, not a minimum requirement. Install Git, Make, uv, Python 3.14 and Docker Desktop with Compose support for include, !override and !reset. Go and a native Mosquitto installation are only needed for the separate [connection experiment](evidence/stage14.md).

```sh
git --version
make --version
uv --version
docker info --format '{{.ServerVersion}}'
docker compose version
uv sync --locked
uv run --locked python --version
docker ps --format 'table {{.Names}}\t{{.Ports}}'
```

Check for conflicts on 15432, 18884, 18080, 18083, 19100, 19090 and 13000. Stop any previous project profile with its own shutdown command. If an unrelated process owns a port, leave it running and resolve the conflict before launching. Use a regular user and a trusted workstation. The demo exposes loopback ports and stores development credentials under ignored local paths.

Before presenting, inspect `docker stats --no-stream` and reserve CPU and memory for the stack. If Docker itself stalls, address workstation load first. Use an idle Docker environment or coordinate with the owners of competing jobs. The launcher never pauses other projects. After startup, confirm all 16 services are healthy and smoke passes before injecting an outage. When several independent services become unhealthy together, check host saturation before changing credentials.

## Standalone Compose

| Step | Command | Expected result |
|---|---|---|
| Build and provision | `make demo-up` | Image built, schema migrated, broker policy reconciled, demo identity enrolled on first run |
| Inspect | `make demo-status` | 16 healthy long-running services. The one-time volume initializer exits |
| Prove progress | `make demo-smoke` | Fresh events, new receipts and updated health. Zero recovered is normal here |
| Check dashboards | `uv run --locked python monitoring/verify.py` | All eight dashboard queries return numeric samples after several scrapes. Grafana requests allow 60 seconds each |
| Exercise an outage | `make demo-recover` | Pending IDs appear once in telemetry and leave the spool |
| Check persistence | `make demo-restart` | After a successful smoke test, recreate the stack, find the stored event once and repeat smoke |
| Stop | `make demo-down` | Demo containers and network removed. Persistent state retained |

The last two drills interrupt the synthetic workload. Run them individually. After a source change rebuild with `make demo-up`. See [Compose details](demo.md) for limits and [previous recovery results](evidence/stage11-demo.md).

### If the first startup times out

If startup ends with the message `Local OIDC issuer readiness timed out`, the Compose launcher's 720-second discovery window elapsed. The issuer can still be building. Check its logs and wait for discovery without repeatedly rebuilding the stack.

```sh
docker logs --tail 30 medical-iot-stage11-oidc-1
uv run --locked python -m medical_iot.api wait --demo
```

Once discovery succeeds, rerun `make demo-up`, `make demo-status` and `make demo-smoke`. If discovery times out again, check `docker stats --no-stream` for CPU and memory pressure and look for issuer restart loops. Keep generated credentials and volumes together. A local discovery success can precede the first successful token request. The demo allows three attempts with a 90-second HTTP timeout per token request. A demo API GET allows four attempts for network errors or HTTP 503 with six seconds between attempts. Access denials do not enter that retry loop. IDENTITY_UNAVAILABLE points to signing keys. DEPENDENCY_UNAVAILABLE indicates an underlying dependency error. Inspect issuer and database readiness before retrying.

## Hybrid Kubernetes exercise

Stop standalone Compose first. Install kind, kubectl and Helm. The [measured configuration](evidence/scaling.md) used kind 0.33.0, Kubernetes 1.36.1 and Helm 4.2.4 on ARM64. The launcher creates a dedicated node and private kubeconfig. Never point these operations at a shared cluster.

```mermaid
flowchart LR
    subgraph Host["Workstation"]
        Watch["Optional scaling controller"]
    end
    subgraph Compose["Compose bridge"]
        Stack["Pump, broker, gateway, relay and APIs"]
        Stores["Redis and PostgreSQL"]
        Observe["Collector, Prometheus and Grafana"]
        Stack --> Stores
    end
    subgraph Kind["kind / medical namespace"]
        Endpoint["Service and EndpointSlice"]
        Workers["Processor, health and notification pods"]
        Workers --> Endpoint
    end
    Endpoint --> Stores
    Endpoint --> Observe
    Observe --> Watch
    Watch -->|Processor replicas| Workers
```

```sh
make kind-up
make kind-status
make demo-smoke
make kind-verify
make kind-status
```

Look for three ready worker deployments. Compose keeps the corresponding consumers at zero. The verification injects duplicates, varies processor replicas, deletes a processor pod and checks replacement. It also checks scaling and repeats smoke and dashboard checks. Readiness probes test dependency reachability. Only the delivery checks demonstrate forward progress.

Optionally run `make kind-watch` after verification. This foreground controller requests two processors at 20 retained ingress entries and four at 100, subject to database headroom. It scales down after three readings below five. Stop with Ctrl+C before verification or teardown. This is a local controller. See the [Kubernetes runbook](kubernetes-runbook.md) for probe details and node removal.

Run `make kind-down` to uninstall workers, detach the node and stop Compose. The node remains available for reuse. Never run standalone recovery or restart while kind owns the workers.

## Diagnose by symptom

| Symptom | First check | Recovery and proof |
|---|---|---|
| Startup stalls at issuer discovery | `docker logs --tail 30 medical-iot-stage11-oidc-1` | Wait for Keycloak startup, rerun the same profile's startup, then smoke. Never publish credentials or tokens |
| API unavailable | [Readiness](http://127.0.0.1:18083/health/ready) and service status | Restore unhealthy dependencies first. A protected device request without a token should be denied. Verify viewer access through smoke |
| Viewer token timeout or HTTP 503 | Check issuer discovery, API and issuer logs, database availability and Docker load | Wait for dependencies to stabilize. Retry smoke before an outage drill. Report a failed check if the authenticated read still fails |
| Read-only SQLite error during recovery | Confirm the processor restarted with `make demo-status`. Check simulator status, Docker exec access, spool ownership and file sharing | Preserve the spool and any journal files. Avoid deleting pending events or broadening permissions. Repeat smoke and recovery only when access is stable |
| Missing charts or CollectorDown | [Prometheus targets](http://127.0.0.1:19090/targets) and collector logs | Restore collection, wait several five-second scrapes, rerun panel verification. Missing samples cannot establish zero traffic |
| DependencyDown or StreamPressure | [Alerts](http://127.0.0.1:19090/alerts), Redis and database health, processor logs | Restore dependencies, then consumers. Confirm falling depth and advancing receipts before increasing load. A failed Redis poll can hide pressure |
| Telemetry appears but pending work grows | Relay logs, broker health and certificate dates | Check the [receipt path](telemetry.md) and [identity lifecycle](registry.md). For pending registry changes in standalone Compose use `make demo-reconcile`. This restarts the broker |
| Pods unready after database recreation | `make kind-status` and the bridge endpoint | Rerun `make kind-up` to refresh addressing, then smoke. Avoid launching a second consumer stack |

For example, inspect the last 30 log lines locally with `docker logs --tail 30 medical-iot-stage11-processor-1`. Substitute relay or collector as needed. [Grafana](http://127.0.0.1:13000/d/iot-local) provides a local viewer. Sampled logs and UDP counters can miss events. Use stored event IDs and matching receipts for reconciliation.

## Protect state

Keep registry-data, redis-data, oidc-data and metrics volumes paired with .local/stage11, including device certificates, secrets and spool. Avoid volume removal and global Docker cleanup. If keys and volumes diverge, stop the demo and locate the matching state before attempting recovery. Never commit generated files. The [restore drill](evidence/stage13.md) covered selected logical data only. It did not establish complete disaster recovery. See [monitoring limits](monitoring.md) and [security assumptions](security.md) before sharing any output.
