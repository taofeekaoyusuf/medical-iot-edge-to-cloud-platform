# Walkthrough verification

The [presentation](../walkthrough.md) and [operating guide](../runbook.md) use the existing demonstration commands. The review used a clean Git export of bef4467 with a fresh locked environment. The temporary Compose project name and application image tag were changed to isolate the test from the workstation's saved demo. No application logic or resource limits changed.

The initial build and enrollment succeeded. Local issuer discovery exceeded its 180-second deadline under heavy Docker load. The [cold start steps](../runbook.md#if-the-first-startup-times-out) cover this failure.

The three new diagrams passed Mermaid 11 parsing. Local Markdown links, code fences and Make targets were checked. Helm lint and shell syntax checks passed. The [Kubernetes measurements](scaling.md), [capacity results](stage14.md) and [previous Compose verification](stage11-demo.md) come from earlier runs. This documentation pass did not rerun Kubernetes failure injection or the fleet benchmark.

## Clean export results

Discovery succeeded after Keycloak finished starting. Repeating startup brought all 16 services to healthy status. The standard smoke test timed out obtaining a viewer token and the standard panel query timed out. In the temporary export only, diagnostic HTTP client timeouts were increased from 10 to 60 seconds. All eight dashboard queries then returned numeric results. No timeout change is included in the repository.

One extended recovery attempt obtained a viewer token and reached the processor outage. Reading the pending IDs failed with a read-only SQLite error. The processor restarted. Subsequent authenticated reads returned HTTP 503 even after the review stack's Grafana and Prometheus were stopped. The cause was not isolated. **End-to-end smoke and recovery did not pass this review.** Recheck both before presenting live. Use the earlier evidence for a recorded-results discussion if the workstation cannot complete the checks.
