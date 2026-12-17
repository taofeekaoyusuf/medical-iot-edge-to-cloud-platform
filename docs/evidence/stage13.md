# Stage 13 capacity and recovery

The largest authenticated delivery test used **50 concurrent pumps**. The 25,000 and 50,000 live-connection targets remain unverified. [Machine-readable measurements](stage13.json) separate the three profiles. Tests ran locally on an Apple M1 Pro with 16 GiB RAM, Docker Desktop 29.10.1 with 10 CPUs and 7.75 GiB, ARM64 Python 3.14.7 and Paho 2.2.0. The simulator used seed 42. The first profiles and regression run were recorded December 14, 2026. After Docker Desktop restarted, the remaining drills ran December 17.

## Capacity

The offline generator streamed one simulated minute per identity, two heartbeats, six operational samples and one diagnostic each. At 100, 1,000, 5,000, 25,000 and 50,000 identities it generated 900, 9,000, 45,000, 225,000 and 450,000 events respectively. The last two took 9.471 and 11.622 seconds. These timings include validation and hashing, with no network or persistence.

The isolated plaintext Mosquitto profile used one CPU, 256 MiB, a 1,100-connection broker limit and a 1,000-client harness cap. Each client subscribed and completed three self-echo rounds. An additional broker observer confirmed the connection count. Connections ramped at up to 100/s.

| Clients | Verified echoes | Round-trip p95 | Echoes/s during burst |
|---:|---:|---:|---:|
| 100 | 300 | 26 ms | 3,952 |
| 500 | 1,500 | 96 ms | 5,644 |
| 1,000 | 3,000 | 1,058 ms | 1,006 |

The authenticated path used one gateway, one processor, one relay and both health workers. The TLS broker allows 100 total connections including services. The live profile used the existing 50-device worker ceiling and paced distinct certificate connections at up to 20/s. Each step sent one heartbeat and one operational event per device, plus a byte-identical repeat of every tenth original. The diagnostic generated at tick zero was excluded from the sending manifest. This direct adapter test tracks receipts in memory. Spool crash recovery is covered separately by regression tests.

| TLS pumps | Originals | Repeats | Matching receipt IDs | Ingress to DB timestamp p95 / p99 | Drain after sends or resume |
|---:|---:|---:|---:|---:|---:|
| 10 | 20 | 2 | 20 | 1.092 / 1.109 s | 2.003 s |
| 25 | 50 | 5 | 50 | 2.281 / 2.314 s | 5.613 s |
| 50 | 100 | 10 | 100 | 3.344 / 3.816 s | 10.425 s |
| 50 with processor offline | 100 | 10 | 100 | 60.770 / 60.802 s | 7.816 s |

Every original matched its database payload and committed receipt. All four sorted identity hashes matched after restarting PostgreSQL, with 270 rows and 50 health snapshots for the test fleet. No unexplained IDs remained. Database timestamps are recorded inside the transaction. Receipt drain also includes relay work. The proposed two-second p95 was exceeded in both larger healthy bursts. After a cold token timeout the retry returned 100 correct authenticated reads at 10 scheduled requests/s in 9.929 seconds, p95 261 ms. The 1,000-device sustained API and ingestion targets remain untested.

## Failure and security evidence

- AC-03 and AC-15. The [registry suite](../../tests/registry/test_lifecycle.py) covered missing, expired and untrusted certificates, topic isolation, forged receipts, rotation, revocation and active disconnect. [API tests](../../tests/api/test_live.py) exercised real OIDC and denied lower-role changes.
- AC-05 and AC-06. The 27 duplicate sends left one stored row per original. [Processor tests](../../tests/processor/test_store.py) exercised conflicts and rollback. [Health tests](../../tests/health/test_rules.py) exercised stale replay and ordering. The burst did not independently count every semantic transition.
- AC-09 and AC-10. All 50 clients voluntarily disconnected and re-established TLS subscriptions in 8.546 seconds. With the processor stopped for 60 seconds Redis retained 110 entries. All 100 IDs reconciled after resume. [Broker restart tests](../../tests/simulator/test_recovery.py) cover actual session loss separately. Fleet-scale reconnection and five-minute drain guarantees remain open.
- AC-11 through AC-14. See [replica comparison](scaling.md), [stream limits](../../tests/gateway/test_streams.py), [spool limits](../../tests/simulator/test_spool.py), [incident tests](../../tests/health/test_incidents.py) and [monitoring verification](stage10-monitoring.md). The existing panels provide partial coverage. Per-connection, duplicate and disk-pressure dashboard coverage remains incomplete.
- AC-16. A consistent exported snapshot was dumped to a temporary file and restored into a fresh networkless PostgreSQL 18.1 container with 384 MiB tmpfs. The final snapshot was 2.473 seconds old at restore start. Creation, restore and verification took 8.818 seconds. Seven table counts and the ordered device, event and digest hash matched across 666 event keys including earlier harness data. The earlier drill matched 566 keys. No snapshot rows were lost. This measures a selected logical backup, excluding role grants, external keys, Redis, spool and full service restoration. Both disposable targets were removed.

The full suite passed 236 tests with one existing Starlette TestClient deprecation warning. Ruff checked 115 files. The dependency audit found no known vulnerabilities in matched Python dependencies and skipped the unpublished project. No container vulnerability scan or production security certification is implied.

## Repeat locally

Use an idle project harness with the Compose and kind demos stopped. The delivery drill registers up to 50 synthetic identities, preserves their private keys in ignored .local/stage13 and reconciles the test broker, restarting its sessions. Run these steps from the project root. Retain the generated JSON before rerunning because filenames are reused.

```sh
uv sync --locked
uv run --locked python -m experiments.capacity
make broker-up
for n in 100 500 1000
do
  uv run --locked python -m experiments.mqtt_clients --clients "$n" --output "artifacts/stage13/mqtt-$n.json"
done
make api-up
make test
uv run --locked python -m experiments.delivery
uv run --locked python -m experiments.lookups
uv run --locked python -m experiments.restore
make api-down gateway-down broker-down registry-down
```
