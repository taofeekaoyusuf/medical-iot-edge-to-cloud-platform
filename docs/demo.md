# Run the local Compose demonstration

This profile runs one synthetic pump, PUMP-00001, through mutual TLS, Mosquitto, gateway admission, Redis Streams, PostgreSQL, the receipt relay, health and notification workers, the owner APIs and the authenticated application API. Keycloak, Prometheus and Grafana run locally. The demonstration uses synthetic data only.

Use Docker Desktop with Compose supporting include, !override and !reset, Make, uv and Python 3.14 on macOS. Run as your regular user from the repository root. Allow network access for the initial image and package downloads. Stop earlier project harnesses first because they share loopback ports. Leave unrelated workloads alone.

```sh
uv sync --locked
make demo-up
make demo-status
make demo-smoke
```

The build installs hash-checked runtime packages from the lock export. The host launcher initializes private state, migrates PostgreSQL, grants roles, creates the demo identity on first use, reconciles broker policy and waits for issuer discovery and Compose health checks. Cold startup can take several minutes. All 16 long-running containers should be healthy. The one-time Redis volume initializer exits successfully.

Open [Grafana](http://127.0.0.1:13000/d/iot-local), [Prometheus](http://127.0.0.1:19090/alerts) and [API readiness](http://127.0.0.1:18083/health/ready). After several scrapes, run `uv run python monitoring/verify.py` to check every panel. The smoke check obtains a viewer token privately, verifies anonymous denial, queries fresh telemetry and checks health and the simulator's durable receipt counter. A quiet interval may last until the next heartbeat.

## Exercise recovery

```sh
make demo-recover
make demo-restart
make demo-down
```

The host runs a read-only SQLite observer inside the simulator container using Docker Compose exec. Each observation reads the receipt count and pending IDs in one transaction on the writer's filesystem. This avoids reading an active rollback journal through a separate host filesystem view. The simulator still owns writes. No Docker socket is mounted inside the container.

The first command stops the processor, records new pending event IDs, restarts Redis and starts the processor again in a cleanup block. It checks that those IDs appear in telemetry without duplicates and leave the spool, that receipts advance and that health updates. Source replay can also deliver pending events. This scenario does not distinguish Redis persistence from replay.

The second command requires a successful smoke run. It records an existing event, removes the project's containers and network, recreates the stack, verifies the same event still exists exactly once and runs another smoke test. Use demo-up after source changes to rebuild. The last command removes only this project's containers and network. Keep the named registry-data, redis-data, oidc-data and metrics volumes together with the ignored .local/stage11 directory containing generated credentials, configuration and SQLite spool. Removing one side can prevent subsequent startup.

## Operating boundaries

- PostgreSQL owns a shared network namespace for the application, broker, Redis and issuer so existing loopback trust settings work unchanged. Published host ports are loopback-only (15432, 18884, 18080, 18083, 19100, 19090 and 13000). Internal owner APIs and Redis have no host mapping. Recreate the group together if replacing its namespace owner. This topology targets a single trusted workstation.
- Each Python container gets 192 MiB, half a CPU, a 64-process limit and rotated Docker logs. Workers run in one-hour sessions with automatic restart. PostgreSQL and Redis each get 512 MiB and one CPU. Mosquitto gets 128 MiB and one CPU. Keycloak gets 1 GiB and two CPUs. Prometheus and Grafana each get 512 MiB and half a CPU.
- Worker checks verify process presence. HTTP, listener and database checks cover dependencies. Use smoke and recovery checks to confirm forward progress. Run `docker compose -p medical-iot-stage11 -f demo/compose.yaml` commands only with DEMO_UID and DEMO_GID set to your numeric user and group IDs. For simple diagnosis use `docker logs --tail 30 medical-iot-stage11-processor-1` or substitute the affected service.
- Use `make demo-reconcile` for pending registry operations. This restarts only the demo broker. Device keys and development certificates are persistent and time-limited. See [identity lifecycle](registry.md) before rotating credentials. The simulator expects its matching files in .local/stage11/.local/devices. No application container receives the Docker socket.
- The [monitoring limits](monitoring.md) and [development OIDC limits](api.md) apply. This demonstration measures functional delivery for one identity. Fleet performance and Kubernetes scaling remain separate stages.
