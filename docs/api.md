# Local authorized application API

Stage 9 exposes the synthetic fleet through FastAPI, local Keycloak access tokens, and viewer/operator/administrator roles. No cloud account is required. This is a loopback development profile, not an Internet deployment.

## Start locally

From the project root:

```sh
uv sync --locked
make api-up
```

This applies the additive API migration, creates a read-only database role, generates private local credentials and a synthetic Keycloak realm, then starts the pinned Keycloak container. A first Keycloak startup can take a few minutes. The standalone discovery command has a 180-second window. Compose passes `--demo` for a 720-second window and a longer viewer-token timeout. Existing realm data and keys remain in a named volume; realm import does not overwrite an existing realm.

Start each HTTP service in a separate terminal:

```sh
make registry-api-run
make notifications-api-run
make api-run
```

| Service | Loopback address |
|---|---|
| Keycloak issuer | http://127.0.0.1:18080/realms/medical-iot |
| Internal registry owner | http://127.0.0.1:18081 |
| Internal notification owner | http://127.0.0.1:18082 |
| Application API | http://127.0.0.1:18083 |

Generate a five-minute viewer access token without printing it:

```sh
uv run --locked python -m medical_iot.api token --role viewer
curl -H "Authorization: Bearer $(cat .local/api/viewer-token)" \
  http://127.0.0.1:18083/v1/devices
```

Use `--role operator` or `--role administrator` for the other generated synthetic accounts. Token refresh atomically replaces a mode-0600 file. Passwords, bearer tokens, signing configuration and cursor secrets remain under ignored `.local/api`. Do not copy those files into documentation or Git.

The local token helper uses Keycloak's direct-access password grant for these synthetic test accounts. It is not a production user-login flow. Browser authorization-code/PKCE login, HTTPS deployment and public account management are not implemented here.

## Authorization and routes

The API validates RS256 signatures against the fixed issuer's JWKS endpoint, exact issuer and audience (`medical-iot-api`), expiry, issued-at, not-before when present, subject and access-token type. ID tokens and device certificates cannot authorize API calls. Only verified realm roles determine permissions; caller-supplied actor or role headers are ignored at the public boundary.

| Minimum role | Routes |
|---|---|
| viewer | GET `/v1/devices`, `/v1/devices/{id}`, `/v1/devices/{id}/health`, `/v1/devices/{id}/telemetry`, `/v1/fleet/summary`, `/v1/notifications`, `/v1/openapi.json` |
| operator | Viewer routes plus POST `/v1/notifications/{uuid}/acknowledgements` |
| administrator | Operator routes plus POST `/v1/devices`, `/v1/devices/{id}/disable`, `/v1/devices/{id}/credentials/rotate` |
| Operation owner or administrator | GET `/v1/operations/{uuid}`; an unrelated viewer/operator receives 404 |

Typed response schemas and the HTTP bearer security scheme are available from the authenticated OpenAPI route and the [exported OpenAPI document](contracts/openapi.json). No Swagger UI is enabled. `/health/live` and `/health/ready` are unauthenticated loopback probes. Readiness checks the read database and issuer; it does not certify owner-service availability or telemetry freshness.

JWKS cache lifetime is five minutes. Unknown-key refresh attempts are limited to one per five seconds; keys come only from the fixed endpoint, never a token-supplied URL. Expired key caches fail closed if the issuer cannot be reached. A valid cached key may continue validating unexpired tokens during a short issuer outage. Logout/role changes do not immediately revoke an already issued access token; the demo token lifetime is five minutes.

## Queries and freshness

Pages use `limit` 1–200 (default 50), `next_cursor` and `as_of`. Cursors are signed, expire after 15 minutes, and are bound to actor, route and filters. Invalid, expired, changed-filter or cross-user cursors return 400. Treat cursors as opaque; signing is not encryption.

- Devices filter by `health`, `connectivity` and `firmware`. Their keyset order is device ID. Latest firmware/battery comes from the highest accepted boot/sequence, not arrival time.
- Telemetry accepts both `from` and `to` UTC timestamps ending in Z, or neither for the last hour. Intervals must be positive and no longer than 24 hours. An optional `event_type` filter applies. Ordering is trusted received time plus event UUID; pages retain the original commit-time ceiling.
- Notifications filter by `device_id`, `severity` (warning/critical) and `state` (open/acknowledged/resolved). Ordering is opening time plus incident UUID.
- Fleet summary counts use one repeatable-read transaction and return `as_of` and latest health observation time. No cached count is presented as current telemetry.

These are keyset pages, not a long-lived MVCC snapshot across HTTP requests. Device/incident state can change between pages. Health may lag telemetry; an unobserved device has unknown health, and its health-resource endpoint returns 404 until a snapshot exists. Telemetry for a valid identity with no matching events returns an empty page.

## Administrative operations

Every mutation requires an `Idempotency-Key` UUID. The public API forwards the verified `oidc:<subject>` actor and request key over a separate service-token-authenticated owner API. It has no direct write permission on registry, telemetry, health or incidents and never loads the device CA.

Registration requires `device_id`, `csr` (PEM, at most 16 KiB), and optional `label` (1–80 characters). The device generates and retains its private key; the API returns only the public certificate through the operation resource. Rotation takes `csr` and optional `overlap_seconds=0`; this inherits immediate rotation from Stage 4. Disable requires a reason of 1–256 characters.

Registration, rotation and disable return 202 with an operation ID. Enforce pending broker changes using the existing local administrative command:

```sh
make registry-reconcile
```

Then poll the operation resource. The inherited registry reports pending or succeeded. A broker-apply failure remains pending and retryable; Stage 9 does not invent a terminal failed state or claim enforcement before reconciliation succeeds. Local reconciliation can restart the broker and interrupt connections.

Identical actor/route/key retries return the same operation ID; its status can advance as reconciliation completes. A changed request under the same key returns 409. Registration keys are scoped to the registration collection, so changing the device ID under the same key also conflicts. Completed registry keys expire after 24 hours; pending keys remain retryable.

Acknowledgement accepts an optional comment up to 256 characters. The notification owner commits actor-scoped request hashing, response, acknowledgement and audit in one transaction. Duplicate calls cannot add a second acknowledgement; changed comments under the same key conflict. Acknowledgement does not resolve a fault. Already resolved incidents return 409. Request/comment records are retained for 24 hours and capped at 100,000; the incident audit itself remains durable under the Stage 8 retention policy.

## Limits and failure handling

Application-generated errors contain `code`, `message` and a generated `request_id`, without token, CSR or database exception details. Roles fail with 403; missing/invalid identity with 401; dependencies with 503. Requests are capped at 32 KiB. Per-process authenticated request limits are 120/minute/actor, with at most 1,024 active actor buckets; 429 includes Retry-After. These are local bounds, not distributed rate limiting.

The Make targets bind all HTTP services to loopback and cap concurrent requests. SQL statements and locks inherit bounded local timeouts. This stage has no multi-tenant isolation, Internet-facing TLS, fleet-scale query benchmark, automatic registry reconciler or cloud deployment. The test suite currently reports a Starlette/httpx TestClient deprecation warning; production HTTP uses httpx directly and no dependency was upgraded solely to suppress the warning.

Stop foreground servers with Ctrl-C, then run:

```sh
make api-down gateway-down broker-down registry-down
```

Named identity/database/Redis volumes and private credentials remain intact. See [Stage 9 verification](evidence/stage9-api.md).

Implementation references: [Keycloak OIDC endpoints](https://www.keycloak.org/securing-apps/oidc-layers), [Keycloak containers and realm import](https://www.keycloak.org/server/containers), [PyJWT validation API](https://pyjwt.readthedocs.io/en/stable/api.html).

## API readiness and authentication

The readiness endpoint checks SQL access and warms the same validated RSA signing-key cache used by the API. A cached set can satisfy readiness for up to five minutes even if the issuer later becomes unavailable. Readiness alone cannot prove that a new token can be issued. The demo checks a fresh viewer login and a protected read. Fetches use a fixed local issuer URL and a 12-second HTTP timeout. An expired set cannot authorize a request if refresh fails.
