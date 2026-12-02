# C-01 application-session identity execution packet — proposed, not authorized

**Status:** Preparation only. This packet is not an execution authorization. No C-01 scenario was invoked, no Run ID was allocated, and no evidence directory was created while preparing it.

**Purpose:** If separately authorized, execute exactly one frozen C-01 scenario through the opt-in disposable non-superuser application identity `watch_test_app`, while retaining bootstrap authority only for fixture setup, read-back assertions, manifest inspection, and cleanup.

## 1. Exact source and artifact pins

| Item | Exact pin |
|---|---|
| Repository | `abtn/Watch-Architecture-Rev2` |
| Frozen scenario source commit | `f5fdc90369c97d586a8ff453c77c28636b1f87a3` (PR #268 squash merge) |
| Scenario contract | `docs/development/r8-ready-c01-one-source-scenario-freeze.md`, blob `f1e7c13e653ac3f02eab67411bee899fd0ec2859` |
| C1–C4 identity preparation | `docs/development/c01-application-identity-preparation.md`, blob `4694f792c3dfe5ea56e699362123864395faf5be` |
| Executable scenario test | `tests/test_c01_intake_to_operator_update.py`, blob `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612` |
| Disposable runner | `scripts/test-disposable-postgres.ps1`, blob `041494253fca55a6d11207d04d55d9959a5fc0b3` (from frozen scenario source) |
| Disposable application provisioner | `scripts/provision_disposable_test_app.py`, blob `1fc0ff027b80034086743a49dbafb3ed30273cdf` (from verified `main`, copied into the detached scenario worktree after hash verification) |
| On-demand wrapper | `scripts/verification/C-01-one-source-evidence-on-demand.ps1`, blob `5fbc162cad334e1b3f133a9acc8e7c7e2046de61` |
| Test node | `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |

The wrapper separately verifies the frozen scenario source ancestry, scenario-freeze blob, identity-preparation blob, test blob, runner blob, wrapper blob, and this execution packet's blob. It verifies the disposable application provisioner against its own mainline blob pin (`1fc0ff027b80034086743a49dbafb3ed30273cdf`), then stages that exact file into both the detached preflight and execution worktrees. The frozen scenario source remains unchanged; only the provisioning helper is overlaid. Both source and staged file hashes must match before the wrapper continues. Because this document cannot contain its own final Git blob SHA without creating a self-reference, the exact execution-packet blob SHA must be supplied as `-AuthorizedExecutionPacketBlobSha` by the separate authorizing operator. The wrapper compares that supplied SHA with `HEAD:docs/development/c01-application-identity-execution-packet.md` before Run ID allocation and records the verified value in the transcript, sanitized excerpt, and metadata.

## 2. Scope — one invocation only

- Run only the one frozen C-01 test node above.
- Use the existing synthetic `FakeFetcher` path and generated `news.example.test` HTTPS fixture URL; no live network or publisher content.
- Enable the opt-in C-01 `application_session_factory` for the six audited application services: TaskRuntime, StateAssessmentBuilder, StrategyService, PlanService, TaskDispatcher, and OperatorApplicationAdapter.
- Keep fixture setup, durable-state assertions, manifest reads, and cleanup on bootstrap `session_factory`.
- Require the actual application-session observation to report `session_user=watch_test_app` and `current_user=watch_test_app`; the runner-level `APP_TEST_DATABASE_ROLE_OBSERVATION` is not a substitute.
- Preserve the existing one-source scenario cardinality, lifecycle, replay, EvidenceLink, and no-TeamExperienceChunk assertions. Do not expand the frozen scenario.

No code, schema, migration, persistent role/grant, production runtime, or production database changes are in scope.

## 3. Proposed command — do not run without separate authorization

Run from the clean repository root on `main`, after this wrapper-pin correction has merged and its exact-head CI has passed:

```powershell
$ErrorActionPreference = 'Stop'
& .\scripts\verification\C-01-one-source-evidence-on-demand.ps1 `
    -EvidenceRoot "$env:LOCALAPPDATA\Watch-Project\Evidence\C-01" `
    -AuthorizedWrapperBlobSha '5fbc162cad334e1b3f133a9acc8e7c7e2046de61' `
    -AuthorizedExecutionPacketBlobSha '<exact execution-packet blob SHA supplied by the authorizing operator>' `
    -UseApplicationTestIdentity
```

This command is a proposal only. It must not be copied/executed until a separate authorization explicitly names this exact packet, the merged source and wrapper pins, this one test node, image, identity, evidence root, command, and cleanup contract.

## 4. Mandatory preflight and Run ID rules

The wrapper must pass all of the following before allocating a Run ID:

1. Current checkout is repository `abtn/Watch-Architecture-Rev2`, branch `main`, clean worktree, expected HTTPS GitHub origin.
2. Local `main` exactly equals live `origin/main`; source commit `f5fdc90369c97d586a8ff453c77c28636b1f87a3` is an ancestor of current `main`.
3. Scenario-freeze, identity-preparation, test, runner, and wrapper blob SHAs exactly match the pins above; the supplied execution-packet SHA exactly matches the current execution-packet blob. The provisioner is independently read from the verified clean `main` checkout, must match blob `1fc0ff027b80034086743a49dbafb3ed30273cdf`, and must be copied into the detached worktree with the same Git blob SHA.
4. App-identity compatibility guard confirms the pinned source test and `tests/conftest.py` contain the selected C-01 application-session wiring.
5. Git, Docker, uv, and Python are available; Docker daemon is available; the exact PostgreSQL image is already present locally. The wrapper must not pull a different image.
6. Evidence root is writable; detached-source preflight worktree is created at the exact source SHA and removed/verified absent.
7. Live `origin/main` is rechecked immediately before Run ID allocation.

A preflight refusal before Run ID allocation consumes no Run ID and creates no scenario evidence. Once a Run ID is allocated, it is reserved permanently. Once runner invocation begins, that Run ID is consumed regardless of outcome. Do not retry or reuse it. Any subsequent attempt requires a new Run ID and a new explicit authorization.

## 5. Evidence and acceptance requirements

Evidence root: `%LOCALAPPDATA%\Watch-Project\Evidence\C-01`. The wrapper creates one unique Run-ID child containing:
- raw transcript captured directly from runner output;
- sanitized excerpt derived from that raw transcript;
- metadata with the execution-packet path and verified blob SHA, distinct scenario-freeze blob SHA, frozen scenario source SHA, independently pinned provisioner blob SHA and source commit, staged-provisioner verification marker, other source/artifact pins, runner result, validation result, and SHA-256 hashes.

Require the wrapper to validate:
- exactly one well-formed `R8_IDENTITY_MANIFEST=` record;
- exactly one valid `APPLICATION_SESSION_ROLE_OBSERVATION` with both session and current user `watch_test_app`;
- migration, bootstrap test, and app-test connection observations in their expected roles;
- `PLANS_INSERT_PRIVILEGE_PREFLIGHT=PASS`, emitted only after the provisioner queries PostgreSQL's effective `watch_test_app` INSERT column privileges, confirms the exact 13-column allowlist, and rejects table-level INSERT privilege;
- Alembic head/current both `0020_rw4_task_identity`;
- targeted pytest success and successful Ruff/Mypy checks;
- the frozen scenario's request/commit/completion Event counts, Signal/Snapshot provenance, EvidenceLink quote/offset/hash, replay identity, zero ConfidenceChanges, and zero TeamExperienceChunk at all required checkpoints;
- exact environment restoration, disposable container/anonymous-volume removal, and worktree cleanup.

Independently recompute raw-transcript and sanitized-excerpt SHA-256 values and compare them with metadata. Preserve the evidence directory unchanged after validation. A passing run establishes only the bounded C-01 path under this disposable app identity; it does not establish formal R8 acceptance or R8-ready entry.

## 6. Stop conditions and exclusions

Stop without broadening the test if any source pin, role observation, privilege, lifecycle assertion, replay invariant, manifest field, hash, environment restoration, or cleanup check fails. Preserve all artifacts from a consumed attempt; do not retry its Run ID.

Excluded: production credentials/hosts/databases, live network/provider calls, persistent DB migrations/grants/roles, retrieval/Context, Team Experience, SignalDisposition/triage, cross-origin canonicalization, treatment/scoring, RWN-01, broader campaign execution, and R8-ready transition.

**Authorization state: NOT AUTHORIZED.** A separate explicit authorization is required after review of the merged wrapper-pin correction and this packet's exact Git blob.
