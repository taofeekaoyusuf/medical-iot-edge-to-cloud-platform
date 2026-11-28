# Stage 4 device identity evidence

Verified locally on 2026-11-28. No cloud resources were used.

## Results

- Full regression suite: **116 passed**, no skips, in 26.15 seconds.
- Stage 4 contributes 28 tests: 17 PKI/API boundary cases and 11 real infrastructure lifecycle cases.
- Fresh non-editable installation: built-package registry imports and repository runtime paths verified; all 17 PKI/API tests passed.
- Ruff lint/format checks passed; wheel and source distribution built successfully.
- Python dependency audit: zero known vulnerabilities reported after upgrading cryptography from 47.0.0 to 50.0.2. The local project itself is not on PyPI and was excluded from package advisory matching. This is not a container-image or comprehensive source-security audit.

## Exercised behavior

| Check | Observed result |
|---|---|
| Registration durability | Pending operation survived a real PostgreSQL container restart |
| Idempotency | Matching retry and two concurrent requests returned one operation; changed content conflicted |
| Invalid CSR | Registration transaction rolled back; no partial device remained |
| Failed broker apply | Operation stayed pending; retry enforced policy and completed it |
| Topic isolation | Device could publish its own event, but not another device's event or a forged receipt |
| Receipt access | Other-device receipt not delivered; own receipt delivered |
| Rotation | Old live session disconnected; old credential rejected; replacement credential published successfully |
| Disable | Replacement live session disconnected; all device credentials rejected on reconnect |
| Certificate validation | Missing, untrusted and expired credentials rejected; hostname mismatch rejected |
| Unregistered certificate | CA signature alone did not grant publish permissions |
| MQTT client-ID spoofing | Reproduced cross-device disconnection, then verified certificate-derived client IDs prevent it |
| Database permissions | Runtime role could neither create a schema nor delete audit records |
| API boundary | Admin token required, large bodies rejected, invalid input not echoed, private keys never returned |

## Issues found and resolved

The initial local certificate profile lacked key-identifier extensions required by strict Python TLS verification. A failing regression test was added, then CA/leaf/CRL profiles were corrected. Verification was never disabled. Generated public certificates were refreshed while preserving private keys and CA identity.

A test proved that a valid device could otherwise displace another by reusing its MQTT client ID. The broker now derives the client ID from the authenticated certificate identity, and the regression passes. This intentionally permits one live connection per identity in this small local profile.

The inherited cryptography dependency bound selected a version with known advisories. The version range and lockfile were updated to a patched version; the complete suite was rerun with that version.

## Environment and limits

Python 3.14.7; cryptography 50.0.2; psycopg 3.3.9; Alembic 1.20.1. PostgreSQL 18.1 and Mosquitto 2.0.22 images are digest-pinned in the Stage 4 Compose file. PostgreSQL is bounded to 512 MiB/1 CPU and Mosquitto to 128 MiB/1 CPU. Synthetic tests use a handful of clients, not a TLS capacity benchmark.

The internal administration API uses a generated local bearer token, not the future public OIDC service. Reconciliation is an explicit operator command. Rotation has zero overlap and restarts the one local broker shard; no zero-downtime or automatic renewal claim is made. No simulator buffering, telemetry persistence pipeline or 25,000–50,000-device result is included.

Both disposable test harnesses were stopped after verification. The Stage 4 named PostgreSQL volume and ignored local credentials were retained so restart preserves identity state. No CA/private key, token, database password or generated certificate was added to Git.
