# Stage 11 verification

Docker Desktop on ARM64, 2026-12-14. [Reproduction steps](../demo.md).

The first bootstrap created isolated volumes, migrated the schema and enrolled PUMP-00001. The processor tried to open a relay credential during startup. The launcher now initializes the outbox only for relay mode. Rebuilding against that state brought all 16 services to healthy status. The first cold token request timed out. The smoke harness now allows three bounded attempts. No unrelated Kubernetes workloads were paused.

| Check | Observation |
|---|---|
| Smoke | Anonymous request denied, viewer authenticated, one fresh event and one new receipt, health updated |
| Recovery | Stopped processor, observed one new pending event, restarted Redis, started processor, confirmed that ID once via API and absent from pending spool, one new receipt |
| Monitoring | Eight provisioned Grafana queries returned numeric series, collector alert clear |
| Full recreation | Removed containers and network, reused volumes, verified a prior event exactly once, then two fresh events and two new receipts with updated health |
| Shutdown | No remaining demo containers, all four named volumes and nonempty spool retained |
| Python | 163 independent tests passed, 73 integration cases deselected, existing Starlette warning. Ruff lint and format passed across 110 files |

This run exercised the Compose path with one live simulated device. It did not repeat the separate full harness suite, benchmark fleet throughput, prove recovery from disk loss or isolate whether Redis or simulator replay delivered the pending event. Runtime checks are local. Cloud and Kubernetes deployment were outside this stage.
