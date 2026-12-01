# Disposable non-superuser application identity for CG-01/C-01

**Status:** Implemented as disposable-test infrastructure; integrated CG-01/C-01 verification remains separately gated.
**Implementation baseline:** PR branch `r8-disposable-app-test-identity-20261129` (exact head recorded by its pull request).
**Scope:** Fresh disposable PostgreSQL databases only. No Alembic migration or production grant is introduced.

## 1. Purpose

The prior disposable runner used the bootstrap administrator as `TEST_DATABASE_URL` for the application-under-test sessions. That proved behavior but did not prove that the selected application paths can run under a non-superuser identity.

This change adds `watch_test_app`, a disposable-only login with narrowly scoped column privileges and fixed database-owned lock helpers. The existing `watch_test` bootstrap account remains responsible for test fixture setup, cleanup, and test-suite maintenance. `watch_migrator` remains the Alembic identity, and `watch_runtime` remains SELECT-only.

## 2. Identity topology

| Identity | Purpose | Privilege boundary |
|---|---|---|
| `watch_test` | Disposable bootstrap and fixture maintenance | Superuser, isolated to the ephemeral PostgreSQL container |
| `watch_owner` | Owns schema and application tables; owns fixed lock functions | NOLOGIN, NOSUPERUSER |
| `watch_migrator` | Alembic migration execution | NOINHERIT; may SET ROLE to owner only for migration execution |
| `watch_runtime` | Existing read-only role proof | SELECT-only; no DML or DDL |
| `watch_test_app` | Application-path identity available to explicitly selected tests | NOINHERIT, NOSUPERUSER, no role memberships, no DDL, no database creation |

`TEST_DATABASE_URL` intentionally remains the bootstrap URL for the broad existing test suite. `WATCH_TEST_APP_DATABASE_URL` is separate and is used only by the explicit `application_session_factory` fixture. That fixture sets `Session.info["watch_test_lock_helpers"] = True` and emits exactly one `APPLICATION_SESSION_ROLE_OBSERVATION=` from the first actual application Session connection in a test. Ordinary application sessions do not set the flag.

## 3. Application DML allow-list

The grant script runs after Alembic against the fresh disposable database. It fails closed unless `WATCH_DISPOSABLE_TEST_DB=1` is explicitly supplied and both the administrator and app URLs identify the same approved disposable target (`watch_local_disposable` for the PowerShell runner or `watch_ci` for hosted CI). The app URL must use `watch_test_app`; an arbitrary database name, host, port, or login is rejected before opening a database connection. The marker is set only by the disposable runner and CI job and is included in the runner's exact environment-restoration contract. It grants SELECT on application tables and only these write capabilities:

- Task: column-level INSERT for the frozen Task producer fields; UPDATE only `status`, `attempt_count`, and `completed_at`.
- Event: column-level INSERT only.
- Signal: column-level INSERT only.
- Plan: column-level INSERT for creation fields including its defaulted `status`; UPDATE only `status`, `stopped_reason`, and `successor_plan_id`.
- PlanAction: column-level INSERT only.
- Outcome: column-level INSERT only.
- EvidenceLink: column-level INSERT only.
- Hypothesis: column-level INSERT; UPDATE only `confidence`, `status`, and `last_touched_at`.

No INSERT/UPDATE is granted on Team, TeamPolicy, Thread, Objective, Event, Signal, or EvidenceLink beyond their listed append-only writer operations. No DELETE, TRUNCATE, schema CREATE, role administration, database CREATE, replication, or owner membership is granted to `watch_test_app). Triage-only Task identity columns and ConfidenceChange writes are withheld.

The allow-list is based on the source DML writer audit and is deliberately smaller than the full application's eventual runtime grant union. Any additional writer requires an updated call-site/column audit and review; do not broaden this role by table-level grants.

## 4. Row-lock capability without mutation grants

PostgreSQL requires UPDATE privilege on at least one column for direct row-locking SELECT modes. The selected paths lock several relations that are not writers in those paths. Giving the app role UPDATE on an arbitrary column would create mutation authority merely to acquire a lock, so it is not used.

The disposable grant script creates the `watch_test_locks` schema and fixed SECURITY DEFINER functions for:

- Team U/S locks.
- TeamPolicy pinned-version, latest-version, and ordered-set S locks.
- Thread U locks constrained by both Thread and Team identity.
- Objective U/S locks.
- Event U/S locks.

The functions are owned by NOLOGIN `watch_owner`, use a fixed `pg_catalog, public` search path and schema-qualified relations, contain no dynamic SQL, return only the locked rows, revoke PUBLIC privileges, and grant EXECUTE only to `watch_test_app). The schema is not installed by a migration and exists only in the disposable test database.

`core.database_locking.scalar_for_update` and `scalars_for_update` use these functions only when the explicit session-info flag is present. The default path remains the original native SQLAlchemy `FOR UPDATE` / `FOR SHARE` statement. This preserves production behavior and keeps the test-only branch scoped to the fixture that opts into it.

Task, Plan, and Hypothesis locks remain native because the app identity already has column-level UPDATE privileges on actual writer columns in those relations. No `UPDATE(id)` or broad table UPDATE grant is used.

## 5. Verification added

The PostgreSQL test suite now provisions and verifies:

- `watch_test_app` is a login but not superuser, role/database creator, replication role, or RLS-bypass role.
- It has no role memberships.
- It can read the application tables.
- It has column-level UPDATE only on the writer columns needed for Task, Plan, and Hypothesis; no table-level UPDATE.
- Lock-only relations have no app INSERT/UPDATE privileges; direct `SELECT ... FOR UPDATE` on Team is rejected.
- The fixed lock functions are executable by the app identity, but the app cannot create objects in either schema.
- The helper-returned rows are mapped back to ORM models and the Team row lock remains held until transaction end.
- The helper functions cover U/S modes, pinned/latest TeamPolicy selection, ordered TeamPolicy locking, and Thread/Objective/Event locks.

The PowerShell disposable runner and hosted CI provision this role after migrations and emit an independent `APP_TEST_DATABASE_ROLE_OBSERVATION` showing `session_user` and `current_user`.

## 6. What this does not prove

This infrastructure change does **not** itself constitute a CG-01 or C-01 scenario run. The default frozen scenario-test path continues to use the bootstrap `session_factory`; CG-01 has a separately selected opt-in application-session path described below. C-01 remains on the bootstrap path.

Therefore:

- No historical Run ID or result is changed.
- Historical CG-01/C-01 records remain overall INCONCLUSIVE.
- The combined technical scope remains not fully passed.
- R8-ready entry and state transition remain separate gates.
- No production role, grant, migration, host, or persistent database is changed.

The CG-01 frozen test now has an explicit, opt-in application-session path: setting `WATCH_CG01_USE_APPLICATION_TEST_IDENTITY=1` resolves `application_session_factory` for the `OperatorApplicationAdapter`, while fixture seeding, durable-state assertions, and cleanup remain on the bootstrap `session_factory`. The default test/CI path remains unchanged and continues to use the bootstrap identity. The opt-in path emits `APPLICATION_SESSION_ROLE_OBSERVATION` from the actual application Session; a runner-level probe is not a substitute. This wiring is preparation only and does not execute or authorize a scenario. The next verification step that proves the end-to-end paths under `watch_test_app` requires a separately reviewed run packet and explicit authorization for each scenario.


## 7. CG-01 opt-in loopback-only Python socket guard

The on-demand CG-01 wrapper sets `WATCH_CG01_USE_APPLICATION_TEST_IDENTITY=1` only for its selected pytest invocation. Under that opt-in, the autouse fixture in `tests/conftest.py` installs `tests/network_isolation.py` for the duration of each test.

The guard permits loopback name resolution and socket destinations so the test can connect to its host-published disposable PostgreSQL port. It rejects non-loopback hosts for Python `getaddrinfo` / host-resolution calls, TCP `connect` / `connect_ex`, and UDP `sendto`. Regression tests verify that external DNS, TCP and UDP destinations are rejected while a loopback TCP connection succeeds.

This is a Python socket-API guard, **not an operating-system firewall or a complete sandbox for native extensions**. It does not claim to intercept arbitrary native code that opens sockets outside Python's socket APIs. The frozen CG-01 test path uses synthetic fixture data, a local SnapshotStore, and the loopback PostgreSQL database; it does not configure a live source, invoke a FakeFetcher, or require an external service. Any future change that introduces a native network client or an external dependency must add an OS/container-level egress restriction and revise the execution packet before authorization.

The guard is inactive for ordinary test runs and for the default CI path. It is activated only by the explicit CG-01 application-identity opt-in, and it is not itself an execution authorization.
