# Local monitoring

Use this view to check whether collection is healthy, which stage is rejecting work, whether a queue is filling, and whether it drains after recovery.

## Start on Docker Desktop

From the project root, follow the [API prerequisites](api.md) and run:

```sh
make api-up
make monitoring-up
make monitoring-run
```

Leave the last command running. In each worker terminal set `export IOT_MONITOR=1` before starting existing simulator, gateway, processor, health, notification or API commands. For a small synthetic exercise use `IOT_MONITOR=1 make test-unit`. This intentionally mixes test observations into the local session. Restart the collector to reset its counters.

Open [Grafana](http://127.0.0.1:13000/d/iot-local) as a local anonymous viewer and [Prometheus alerts](http://127.0.0.1:19090/alerts). The Docker Desktop host alias must reach loopback port 19100. Use the Prometheus Targets page to diagnose reachability. Wait for several five-second scrapes before checking rates. Zero operations can mean idle or uninstrumented workers. A missing fleet panel should prompt a probe check before diagnosing devices.

## Interpret the signals

- The collector polls PostgreSQL through the API reader and Redis through the gateway account. Observed, online and offline are snapshot counts, not mutually exclusive categories. Each stream shows retained entries and the larger fraction of 100,000 entries or 256 MiB charged bytes. These limits assume default ingress and status configuration. No domain stream or disk usage is inferred.
- Simulator generated counts new spool inserts. Overflow counts refusals. Commit and reject count matching receipts that removed pending events. Expiry counts aged-out rows. Processor commits include successful duplicate deliveries. Latency measures persistence calls and API response preparation, not end-to-end delivery. Mean duration reads zero before the first sample.
- A local UDP socket on 127.0.0.1 port 19101 accepts fixed service and outcome names only. Observations can be dropped, spoofed by local processes or reset on restart. Reconcile using durable stores. The collector prints at most one JSON sample per service and reason every five seconds. Count describes that sample. No payload, actor, token, exception text or device identifier is forwarded. Use terminal output or a rotating sink if retaining logs.
- CollectorDown fires after ten seconds of failed scrapes. Check the foreground process and host alias. DependencyDown fires after fifteen seconds of failed polling. Check database readiness and local credentials. StreamPressure fires above 80% for one minute while Redis is observable. Check consumers and persistence before resuming producers. A failed Redis probe suppresses pressure, so confirm actual drain after recovery. Alerts stay local to Prometheus.

## Verify and stop

```sh
uv run python monitoring/verify.py
docker compose -f monitoring/compose.yaml run --rm --no-deps -v "$PWD/monitoring/scenarios.yml:/tmp/scenarios.yml:ro" --entrypoint promtool prometheus test rules /tmp/scenarios.yml
```

For a controlled interruption use `--pause-collector PID` with the Python collector PID from `lsof -nP -iTCP:19100 -sTCP:LISTEN`. The check suspends that collector, waits for firing, resumes it in a finally block and checks clearance. If interrupted externally, use `kill -CONT PID`. This can lose observations.

Stop the collector with Ctrl+C, then run `make monitoring-down`. Monitoring history is disposable. Prometheus retains up to 24 hours with a 256 MB retention target. Follow the [API shutdown steps](api.md) for dependencies started here. No cloud services are required.
