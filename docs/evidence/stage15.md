# Walkthrough verification

## Operational fixes and retest · 17 December 2026

The revised Compose profile passed both `make demo-smoke` and `make demo-recover` with the full monitoring stack running. The check used a clean source copy, a locked environment, a distinct Compose project and a separate application image tag. The original demonstration volumes were left untouched.

| Check | Observed result |
|---|---|
| Startup | All 16 long-running containers healthy |
| Smoke | Anonymous request denied, viewer request accepted, one fresh event, one new receipt and updated health |
| Recovery | One newly pending event observed with the processor stopped. Redis restarted and the processor resumed. One fresh event and one new receipt, the pending ID recovered exactly once, cleared from the spool and health updated |
| Monitoring | CollectorDown clear and all eight Grafana queries returned numeric samples |
| Regression | 170 unit tests passed, 75 integration tests deselected. One existing Starlette deprecation warning |

### What changed

The API readiness check previously fetched keys independently of request authentication. Readiness now warms the same verified key cache. Cache expiry, issuer, audience, role and signature checks still apply. The demo gives cold discovery and token issuance separate bounded waits and retries transient authenticated GET failures. It does not retry an access denial as a transient outage.

The observer previously opened an actively written SQLite file from macOS across the container mount. It now runs inside the simulator via Compose exec and reads the committed counter and pending IDs in a single read-only transaction. Processor restoration also covers a failure during the stop command. Tests exercise concurrent writes, uncommitted write isolation, cache expiry, authorization denials, retry exhaustion and processor cleanup. The earlier logs did not identify a unique cause for each 503 or SQLite journal error.

### Resource limits

An initial clean run passed with two new receipts per check. After a stress test we reduced probe overhead and repeated the checks on the final revision. The table shows the final run. Worker probes check the init command line without launching Python. HTTP probes skip Python site initialization. Grafana verification allows 60 seconds per request and still requires all eight panels.

The successful run used Docker Desktop on the local Mac with four unrelated desktop Kubernetes nodes temporarily paused. A stress check after resuming those nodes exhausted all three token attempts. Docker reported 13 of 16 demo containers unhealthy, including the broker and simulator. The stress run's recovery check was gated on smoke and did not start in that state. After restoring headroom and recreating the application containers, both checks and dashboard verification passed. All four nodes were resumed after testing. Allow CPU and memory headroom as described in the [runbook](../runbook.md). These results do not guarantee delivery on an overloaded host.

## Original review before the fixes

The [presentation](../walkthrough.md) and [operating guide](../runbook.md) use the existing demonstration commands. The review used a clean Git export of bef4467 with a fresh locked environment. The temporary Compose project name and application image tag were changed to isolate the test from the workstation's saved demo. No application logic or resource limits changed.

The initial build and enrollment succeeded. Local issuer discovery exceeded its 180-second deadline under heavy Docker load. The [cold start steps](../runbook.md#if-the-first-startup-times-out) cover this failure.

The three new diagrams passed Mermaid 11 parsing. Local Markdown links, code fences and Make targets were checked. Helm lint and shell syntax checks passed. The [Kubernetes measurements](scaling.md), [capacity results](stage14.md) and [previous Compose verification](stage11-demo.md) come from earlier runs. This documentation pass did not rerun Kubernetes failure injection or the fleet benchmark.

### Original clean export results

Discovery succeeded after Keycloak finished starting. Repeating startup brought all 16 services to healthy status. The standard smoke test timed out obtaining a viewer token and the standard panel query timed out. In the temporary export only, diagnostic HTTP client timeouts were increased from 10 to 60 seconds. All eight dashboard queries then returned numeric results. That review did not publish the temporary timeout changes.

One extended recovery attempt obtained a viewer token and reached the processor outage. Reading the pending IDs failed with a read-only SQLite error. The processor restarted. Subsequent authenticated reads returned HTTP 503 even after the review stack's Grafana and Prometheus were stopped. The cause was not isolated. **End-to-end smoke and recovery did not pass this review.** Recheck both before presenting live. Use the earlier evidence for a recorded-results discussion if the workstation cannot complete the checks.
