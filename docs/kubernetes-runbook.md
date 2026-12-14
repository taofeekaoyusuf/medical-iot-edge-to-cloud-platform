# Local Kubernetes worker deployment

Stage 12 is a hybrid demonstration on Docker Desktop. Helm deploys the telemetry processor, health consumer and notification worker to a single ARM64 kind node. The [Compose project](demo.md) runs the simulator, MQTT broker, gateway, PostgreSQL, Redis, relay, APIs, Keycloak, collector, Prometheus and Grafana. Their persistent data remains in the Stage 11 volumes and spool. The launcher sets the three corresponding Compose workers to zero so they cannot mask a failed Kubernetes deployment.

## Start and inspect

Install kind, kubectl and Helm alongside the Compose prerequisites. Use the repository root and keep the standalone demo stopped. Allow Docker Desktop enough headroom for both stacks. If an initial issuer readiness check times out, check the Keycloak logs and repeat startup once it is ready.

```sh
make kind-up
make kind-status
make demo-smoke
```

The launcher creates medical-iot-12 with a private kubeconfig under .local/stage12, loads the locally built image, starts the shared services and connects only the dedicated node to the demo bridge. It obtains the database container's private address from Docker. A selectorless ClusterIP Service and managed EndpointSlice route PostgreSQL, Redis and UDP observations through this bridge. The node must remain attached. Rerun startup after replacing the database container. No Redis port is published to the host. This setup assumes a trusted local machine and bridge network.

Each worker requests 50 millicores and 64 MiB with limits of 500 millicores and 192 MiB. Pods use a read-only root filesystem, a non-root identity, no service account token and a role-specific Secret copied to a 1 MiB memory volume. The live probe checks PID 1. Readiness checks TCP reachability for the dependencies of each role. These probes cannot verify event delivery. Use the smoke command and the [Grafana panels](http://127.0.0.1:13000/d/iot-local) to check progress.

## Scaling and failure test

Run `make kind-verify` without a concurrent scaling controller. It performs a smoke check, scales through one, two and four processors, injects a fixed batch of 100 duplicate envelopes at each setting, deletes a processor pod and checks replacement. It then exercises scaling on a larger burst, restores one processor and checks fresh delivery and dashboard queries. These checks use the dedicated synthetic environment and intentionally produce repeated receipt work. They require a prior committed demo event.

Run `make kind-watch` in a foreground terminal for ongoing automatic scaling. Ctrl+C stops the controller. It reads Prometheus ingress depth, requires healthy Redis observations and a recent scrape, and checks PostgreSQL connection headroom before scaling up. At 20 retained entries it requests two processors and at 100 it requests four. Three samples below five entries allow a return to one. Each processor persists sequentially with one active SQL connection. The controller reserves ten database slots and caps growth at four. It uses the host's local kubectl credentials and exits on missing observations. Inspect the metrics and restart it after resolving an outage. This is a local controller, without a cluster-wide metrics adapter or HPA.

Replay rates include gateway admission and drain time. Lag is retained stream length after enqueue. Sampled SQL sessions can miss short transactions. A replay batch contends on a single device transaction lock. Use these measurements to inspect behavior, not to predict fleet capacity.

## Stop

```sh
make kind-down
```

This uninstalls the release, removes the three demo Secrets, detaches the node and stops Compose without deleting persistent volumes. The dedicated node can be reused. To remove just this demo cluster after shutdown, run `kind delete cluster --name medical-iot-12 --kubeconfig .local/stage12/config`. Avoid standalone demo restart and recovery commands during the Kubernetes run because they may start competing Compose consumers.
