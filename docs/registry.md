# Stage 4 device identity and certificate lifecycle

Stage 4 implements a local Device Registry backed by PostgreSQL, a development certificate authority, an authenticated internal administration API, and Mosquitto mutual TLS with per-device topic rules. Later stages add the simulator, telemetry persistence and [authorized application API](api.md); cloud deployment remains unimplemented.

## Start, verify and stop

Run from this repository root with uv and Docker available:

```sh
uv sync --locked
make registry-up
make broker-up
make lint
make test
make broker-down
make registry-down
```

The two broker harnesses have separate ports/projects: Stage 3 uses plaintext loopback 18883; Stage 4 uses TLS loopback 18884. PostgreSQL is bound to loopback 15432. The full suite fails if either harness is absent; `make test-unit` explicitly excludes MQTT and registry infrastructure tests.

`registry-up` creates ignored local credentials if absent, starts digest-pinned containers, migrates the database, grants a limited runtime role and reconciles pending operations. `registry-down` stops/removes only this Compose project's containers/network and **retains** its named database volume. Never delete `.local/registry` while retaining that volume: its database passwords and CA must stay paired with the persisted identities. No reset or volume deletion runs automatically.

The test database is dedicated to synthetic data. Integration tests allocate unused IDs from PUMP-40001 through PUMP-49999 and preserve existing records. They restart this project's database/broker and create durable synthetic test records. Do not point these tests at another deployment.

## Internal administration API

Start in a separate terminal:

```sh
uv run --locked uvicorn medical_iot.registry.app:create_app --factory --host 127.0.0.1 --port 8001
```

The generated bearer token is read from `.local/registry/admin-token`. Every `/internal/v1` route checks this token. The default actor is `local-admin`; the authenticated Stage 9 API service may delegate its verified actor using `X-Platform-Actor`. This header is trusted only behind the internal service-token boundary; the public API ignores caller-supplied actor headers. There is no public anonymous registration endpoint. Local HTTP is loopback-only; do not expose this service over a network. See the [Stage 9 guide](api.md) for the public OIDC role-based API.

| Method / path | Request | Result |
|---|---|---|
| POST `/internal/v1/devices` | device_id, optional label, CSR PEM | 202 operation ID; pending until policy enforcement |
| GET `/internal/v1/devices/{id}` | None | Registry state or 404 |
| POST `/internal/v1/devices/{id}/credentials/rotate` | CSR PEM, overlap_seconds=0 | 202 immediate-replacement operation |
| POST `/internal/v1/devices/{id}/disable` | Required reason | 202 disabling operation |
| GET `/internal/v1/operations/{uuid}` | None | Status, timestamps, and public certificate when issued |

All mutations require a UUID `Idempotency-Key`. Same request/key returns the original operation; a different request under that key returns 409. Completed idempotency entries expire after 24 hours on reuse; pending operations retain their key until resolved. Operation and audit history are retained for this local stage. Registration rejects an existing device even after an idempotency key expires.

Malformed requests return 422 without echoing input; request bodies are capped at 32 KiB and CSR input at 16 KiB. Missing/wrong token returns 401, conflicts 409, unknown records 404 and database outages 503. Health liveness is separate from database readiness. This registry has functional routes; the other named Stage 3 scaffolds remain explicitly not ready.

## Enrollment example

With the API running, this creates a private key locally and sends only its CSR. Use an unused device ID. Output files and keys stay outside Git; exclusive creation refuses overwrite.

```python
from pathlib import Path
from uuid import uuid4
import httpx
from medical_iot.registry.pki import new_csr, key_bytes, write_private

identity = "PUMP-00010"
output = Path("artifacts/enrollment")
output.mkdir(mode=0o700, parents=True, exist_ok=True)
key, csr = new_csr(identity)
write_private(output / f"{identity}.key", key_bytes(key))
headers = {
    "Authorization": "Bearer " + Path(".local/registry/admin-token").read_text(),
    "Idempotency-Key": str(uuid4()),
}
response = httpx.post("http://127.0.0.1:8001/internal/v1/devices", headers=headers,
                      json={"device_id": identity, "csr": csr.decode()}, timeout=10)
response.raise_for_status()
print(response.json())
```

Run `make registry-reconcile`, then GET the operation using the same Authorization header. Once status is `succeeded`, save the returned public `certificate` beside the private key. MQTT clients must trust `.local/registry/broker/ca.pem`, verify the server name (`localhost` or 127.0.0.1), and present that device certificate/key. Device keys never cross the registration API.

## Durable operations and enforcement

PostgreSQL owns device, operation, certificate and audit records. Each submit transaction atomically validates state, persists the certificate/desired revocation and records the requested action. A shared advisory lock serializes local mutation/reconciliation; this is a correctness-first enrollment implementation, not a measured high-throughput service.

Reconciliation reads committed desired state, writes a complete ACL and signed CRL atomically per file, restarts the dedicated broker, probes mutual TLS plus MQTT CONNACK, and only then marks pending operations succeeded in a database transaction. A failed apply leaves operations pending. Retrying reuses persisted certificates and operation IDs rather than issuing another credential. Database crashes preserve requests. If the process fails after broker enforcement but before completion, a retry safely reapplies policy.

The restart intentionally terminates all sessions on this one local shard. This is how the stage demonstrates that revoked devices lose **existing** connections as well as future access. Zero-downtime revocation, automatic retries and fleet reconnection are not claimed. Operators run reconciliation explicitly; no daemon or cloud worker is deployed.

## Certificates and trust

The local CA uses ECDSA P-256, one-year validity and constrained CA usage. Device certificates are client-auth only and valid for 30 days; the broker certificate is server-auth only, valid for 90 days, and includes localhost DNS/IP SANs. Standard subject/authority key identifiers support strict TLS verification. Keys are generated with mode 0600, the runtime directory is mode 0700, and existing authorities are never silently replaced.

The CSR boundary verifies its signature, exact device CN, P-256 key and absence of requested extensions. Device IDs must be PUMP-00001 through PUMP-50000. A caller cannot request CA privileges or another identity through a CSR. Broker ACLs use certificate identity, not the MQTT username supplied by a client. MQTT client IDs are also replaced with that certificate-derived identity, preventing one device from disconnecting another by spoofing its client ID. This local profile allows one connection per certificate identity; future replicated gateway workers need distinct service identities.

Devices may publish only their own events/status and read only their own receipt topic. They cannot forge receipt messages. The local platform-gateway service identity has separately scoped read/event and write/receipt permissions. CA trust alone permits TLS authentication but grants no device topic permissions without a registry-generated ACL entry. Consequently, an unregistered CA-signed identity may establish a TLS/MQTT session but cannot publish device telemetry; registration is enforced at topic access.

Stage 4 supports **immediate rotation only**, with no overlap; nonzero overlap is rejected. This is within the design's maximum overlap limit but does not implement scheduled overlap. The old serial is placed on the CRL and live sessions are disconnected before the operation succeeds. Disable revokes all of a device's credentials and removes its ACL entry.

CRLs expire after one day. Run reconciliation before expiry for a continuing demo; stale CRLs can block new connections. Existing sessions require a broker restart for enforcement. Automatic CRL refresh, CA/server renewal, expiry alerts and the wider certificate lifecycle are future operational work, not claims made by this stage.

## Database and container boundaries

Migrations use the generated registry_owner administrative credential. The running API/reconciler uses registry_app, which has only schema usage, needed table SELECT/INSERT/UPDATE, and sequence usage. It cannot create schemas, delete audit rows or administer database roles. SQL uses bound parameters; fixed role-management statements use safe SQL literals for generated passwords.

Only broker certificates/ACL/CRL files are mounted into Mosquitto; the CA private key and admin token are not. The local test broker runs as container root to read host-owned mode-0600 files, but has all Linux capabilities dropped, a read-only filesystem, no Docker-socket mount and no privileged mode. This documented test-only compromise is not a production container hardening claim. Production UID/GID alignment belongs in deployment packaging.

No patient data, production keys or cloud services are involved. See [Stage 4 evidence](evidence/stage4-identity.md).
