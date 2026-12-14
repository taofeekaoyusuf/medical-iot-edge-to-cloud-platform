# Stage 9 authorized API verification

Verified locally on 2026-12-13, macOS ARM64, Python 3.14.7. No cloud resources were provisioned.

## Final regression and package checks

The complete suite passed **234 tests**, with no failures or skips, in **170.55 seconds**. Stage 9 adds 26 tests. The original JUnit report remains in ignored `artifacts/stage9-tests.xml`.

Ruff lint and formatting passed across 105 Python files. Wheel and source distribution builds passed. The independent test selection also passed 161 tests with 73 infrastructure cases explicitly deselected; this is separate from the complete 234-test run.

The exact built wheel was installed over a separate environment populated from the lockfile. Imports resolved from site-packages. All 20 infrastructure-independent API tests passed against that wheel in 4.11 seconds. Both real-OIDC/owner-HTTP integration tests also passed against the installed wheel in 11.56 seconds.

The suite reports one Starlette warning about future removal of its httpx TestClient integration. Tests still pass; no warning filter hides it, and no unrelated dependency upgrade was made to suppress it.

## Dependency and configuration checks

The [Python dependency audit](stage9-dependency-audit.json) reports no known vulnerabilities across **36 auditable packages**. The unpublished local package is excluded from advisory matching. PyJWT 2.15.1 is the new JWT dependency; httpx 0.29.0 is now declared for runtime owner-service calls. Existing package versions were not upgraded.

The local Keycloak 26.8.2 image is digest-pinned in the test Compose file. This Python audit is not a container-image scan or comprehensive security audit. Realm credentials, cursor keys and token files remain ignored and are excluded from publication.

## Verified behavior

| Boundary | Evidence |
|---|---|
| Real identity provider | Keycloak discovery and token endpoints issue access tokens for all three synthetic roles; signatures validate against real JWKS |
| Token validation | Invalid signature, algorithm, issuer, audience, expiry, future not-before, subject, token type and malformed role claims are rejected |
| Signing keys | Missing/malformed key data fails closed; repeated unknown-key requests cannot trigger unbounded refresh |
| Role matrix | Viewer reads; operator acknowledges; administrator provisions, rotates and disables; unauthenticated reads and lower-role mutations fail |
| Actor trust | Public caller actor headers cannot override the verified subject; operation details are hidden from unrelated viewers |
| Read-only storage | API database principal cannot mutate registry rows |
| Pagination | Signed cursors bind actor/route/filters; tampering and cross-actor use fail; new telemetry does not duplicate or extend an existing page's commit-time ceiling |
| Query bounds | Limits and time windows are validated; typed responses cover device, telemetry, health and incident reads |
| Administrative retries | Same request/key returns the original operation; changed content conflicts; lifecycle operations complete through the existing reconciler |
| Broker failure | Failed broker application leaves the operation pending and retryable; later reconciliation succeeds |
| Notification retries | Concurrent duplicate requests produce one acknowledgement/audit; changed comments conflict; keys are actor-scoped |
| Transaction rollback | Injected acknowledgement audit failure leaves neither acknowledgement nor request response committed |
| Internal authentication | Direct notification-owner calls without the separate service token are rejected |
| Failure responses | Owner outages return sanitized 503 responses, without internal exception details |
| Resource bounds | Body limit, per-actor rate limit and Retry-After behavior are exercised |
| Token files | Repeated token issuance replaces a private mode-0600 file without printing its contents |

## Infrastructure interruption and recovery

Earlier live runs timed out at Keycloak token issuance and the existing 30-second Docker broker-restart boundary. The project containers were running, not paused, and not OOM-killed. Docker statistics showed substantial CPU use from seven unrelated Kubernetes nodes. Those failures were not counted as successful tests, and timeouts were not increased to make them pass.

With explicit user permission, only those seven nodes were temporarily paused. Issuer readiness and broker reconciliation recovered, and the full suite then passed. All seven nodes were resumed afterward. This is controlled local correctness evidence, not a loaded-machine latency benchmark.

## Scope and limits

See the [runbook](../api.md) and [exported OpenAPI](../contracts/openapi.json) for the actual local contract. This is a single synthetic fleet with loopback HTTP and development-only password-grant test accounts. There is no Internet-facing TLS deployment, browser authorization-code/PKCE flow, multi-tenant isolation, distributed rate limiting or fleet-scale API latency result.

The registry still requires explicit local reconciliation; broker failures remain pending rather than becoming a new terminal failed state. Cross-request pagination is keyset-based, not a held MVCC snapshot. Health and incident history retain earlier-stage recovery/retention limitations. Stage 10 monitoring requires separate permission.

## Cleanup and publication checks

All four project Compose stacks were stopped and their containers/networks removed after verification. Named PostgreSQL, Redis and Keycloak volumes, private credentials and source spools were retained. The seven temporarily paused Kubernetes nodes were explicitly inspected afterward: all were running and unpaused, and the restoration journal was empty.

The exported OpenAPI exactly matches the application schema. Markdown links/fences, JSON parsing, Git whitespace and generated-password/token/private-key exclusion checks passed across 157 project files. Publication uses the Stage 9 feature branch under `taofeekaoyusuf`; default branches remain unchanged.
