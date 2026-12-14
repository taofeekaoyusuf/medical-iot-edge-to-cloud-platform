# Stage 12 local worker scaling

Docker Desktop ARM64, kind 0.33.0, Kubernetes 1.36.1, Helm 4.2.4. The dedicated single-node cluster used the medical namespace and a separate kubeconfig. See the [runbook](../kubernetes-runbook.md) for the hybrid topology. The three worker Deployments ran in kind with their Compose equivalents scaled to zero.

Helm lint, rendering and installation passed. The initial authenticated smoke test observed two fresh events, two receipts and an updated health record. The first cold issuer discovery timed out and succeeded after startup. Under contention the first four-replica rollout timed out. A container restart also exposed read-only Secret copies left in the memory volume. The revised chart replaces those files on startup and uses a shell liveness check. The following comparison used the revised chart, with the simulator, owner APIs, public API, Grafana and Keycloak stopped to reduce competing load. Prometheus remained active.

| Processors | Replays | Entries after enqueue | Seconds to drain including admission | Replays/s | Peak sampled SQL sessions | Stored copies |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 100 | 100 | 4.14 | 24.14 | 1 | 1 |
| 2 | 100 | 100 | 3.14 | 31.80 | 2 | 1 |
| 4 | 100 | 100 | 9.26 | 10.80 | 4 | 1 |

A single processor pod was deleted. Its replacement became ready under a new name. During 500 additional replays the controller observed 469 queued entries and 89 free SQL slots, grew from one replica to four and returned to one after drain. The burst drained in 75.38 seconds with four peak sampled processor sessions. The event remained stored once. Readiness timeouts occurred under load. These are single runs of duplicate work for one device and include host contention. No claim of linear speedup or fleet throughput follows.

Ruff passed on 111 files. The independent suite passed 163 tests with 73 infrastructure cases deselected and the existing TestClient deprecation warning. The full standalone harness suite was not repeated.

After the replay test all three Deployments returned to one ready replica. Broker reconciliation exceeded 30 seconds during service restoration and succeeded on retry. The standard ten-second viewer token and dashboard requests timed out under CPU contention. A separate functional check with a 60-second HTTP timeout returned numeric data from all eight dashboard queries. With Grafana then stopped, the same extended client timeout confirmed anonymous denial, a fresh viewer token, HTTP 200 on telemetry and health, a new health update and a new application receipt. No application timeout was relaxed. These split checks do not establish simultaneous low-latency operation under load. No unrelated clusters were paused.
