# Stage 10 verification

Local Docker Desktop, macOS ARM64, 2026-12-14. See the [runbook](../monitoring.md) for reproduction and limits.

- With monitoring enabled, 236 regression tests passed in 150.78 seconds. The independent selection passed 163 with 73 deselected. Both reported the existing Starlette TestClient deprecation warning.
- Ruff passed on 107 project Python files and the verification script. Wheel and source builds passed. pip-audit found no known issues in auditable Python dependencies and skipped the unpublished project. Container images were digest-pinned, not vulnerability-scanned.
- Prometheus 3.5.0 validated the configuration and three rules. Both probes returned 1. Grafana 12.1.1 served eight panels through its dashboard API. Their data source queries returned 3, 3, 2, 2, 5, 14, 2 and 1 numeric series respectively. An earlier CPU query was unavailable on macOS and was replaced by scrape duration. This checks data availability, not browser rendering.
- Suspending the collector changed CollectorDown from clear to firing. Resuming restored up=1 and cleared the alert. promtool scenarios verified pressure above 80% for one minute, inhibition while Redis was unavailable, and dependency failure and recovery.
- Sample observed during fault testing was `{"timestamp":"2026-12-14T11:17:55.300732+00:00","level":"warning","service":"gateway","reason":"rejected","count":1}`. Malformed labels were rejected in tests.
- All project test and monitoring containers were removed without deleting named data volumes. No cloud deployment or fleet-scale performance test was performed.
