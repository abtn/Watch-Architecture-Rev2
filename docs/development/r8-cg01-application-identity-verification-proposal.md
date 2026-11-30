# CG-01 verification under the disposable non-superuser application identity

**Status:** Revision 3 prepared; awaiting explicit Operator authorization for one bounded on-demand execution.
**Development state:** Pre-R8-ready.
**Execution mode:** On demand. No fixed date, time, waiting period, or execution window.
**Run ID:** Generated uniquely by the wrapper only after all preflight checks pass and immediately before the transcripted attempt begins. The Run ID is recorded in UTC and includes a uniqueness suffix; it is not preassigned or reusable.
**Executable source baseline:** `3d04376edd508b216d7fdd5d63abb6ed71a2bbb9` — squash merge of PR #244.
**Scenario:** CG-01 only. C-01 remains separately gated.

## 1. Purpose and decision boundary

This packet addresses the remaining R8-ready entry gap: the frozen CG-01 application path has not yet been demonstrated under the disposable, non-superuser `watch_test_app` identity. PR #243 provisioned that identity and its bounded grants/lock helpers. PR #244 added an opt-in path in the frozen CG-01 test.

The test now keeps fixture creation, pre/post durable-state inspection, and fixture cleanup on the bootstrap `session_factory`. Only the `OperatorApplicationAdapter` uses `application_session_factory` when `WATCH_CG01_USE_APPLICATION_TEST_IDENTITY=1`. The default test/CI path remains unchanged and continues to use the bootstrap identity.

This packet proposes exactly one new bounded CG-01 attempt. It does not reconstruct, replace, or upgrade any historical CG-01 record. Historical Run IDs and dispositions remain immutable and INCONCLUSIVE. It does not authorize C-01, a campaign, R8-ready entry, or any production identity/grant change.

## 2. Pinned contract and executable baseline

| Element | Pin |
|---|---|
| Executable source baseline | `3d04376edd508b216d7fdd5d63abb6ed71a2bbb9` |
| CG-01 scope/proof freeze | PR #223 merge `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2` |
| Result-recording protocol | PR #224 merge `6c9732b41f3a701ecb11ce2b4bbab7a6e40badc4` |
| Disposable PostgreSQL runner | PR #225 merge `b5d6a79c85e30f0dd41ed40b5c86e3fb7a60e001`, extended by PRs #229, #231, and #236 |
| Disposable app identity and scoped lock helpers | PR #243 merge `3ce75202622d0552c0fa34a6c5c01fa058e8b7a7` |
| CG-01 opt-in application session path | PR #244 merge `3d04376edd508b216d7fdd5d63abb6ed71a2bbb9` |
| Migration revision | Sole head/current expected: `0020_rw4_task_identity` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |

The scenario contract and assertions are unchanged. The only behavior selection added is the explicit environment-variable opt-in for the Operator adapter's session factory. The PR #244 CI run validates the default path and repository suite; it is not evidence that the opt-in app-identity branch has executed.

## 3. Exact scenario invocation

Repository-controlled execution wrapper: [`scripts/verification/CG-01-application-identity-on-demand.ps1`](../../scripts/verification/CG-01-application-identity-on-demand.ps1). The wrapper is a companion implementation of this packet's local preflight, invocation, evidence, and cleanup procedure. Its presence in the repository does not authorize execution; the exact wrapper and packet still require separate explicit Operator authorization.

- Test node: `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence`.
- Run type: one authorized local technical run, not a campaign.
- Checkout: detached at the exact executable source SHA above; do not run from a moving branch.
- Working directory: repository root.
- PowerShell process variable for this invocation only: `WATCH_CG01_USE_APPLICATION_TEST_IDENTITY=1`.
- The execution wrapper must preserve and restore the variable's exact prior set/unset/value state.
- Start a PowerShell transcript before invoking the runner and stop it in a `finally` block.

Exact runner command:

```powershell
.\scripts\test-disposable-postgres.ps1 -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" -PytestArgs @("tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence", "-s")
```

Set the opt-in variable only in the enclosing execution wrapper. Do not add `-SkipStaticChecks`; Ruff and Mypy remain enabled. The runner must create a fresh disposable PostgreSQL instance, apply migrations, provision roles, and clean up its exact container and captured anonymous volumes. Do not reuse a database from another test phase.

## 4. Fixture and synthetic input contract

- One isolated Team and its TeamPolicy version 1.
- One fixture-seeded, pre-existing active Thread.
- One same-Team Signal and immutable Snapshot, linked to one completed source-attribution Task.
- No configured source, FakeFetcher, or live network access.
- Synthetic bytes: `b"Market report: supply increased by 5 percent."`.
- Snapshot hash: SHA-256 `3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`.
- Evidence quote: `supply increased by 5 percent`; quote offsets are derived from the exact Snapshot bytes.
- One authenticated Operator principal with the exact same-Team `operator_update` grant.

Fixture seeding and all durable-state inspection/cleanup remain on the bootstrap administrative session. The Operator adapter, its WorldMemory commit, and TaskRuntime finalization/replay must use the `watch_test_app` application session.

## 5. Required identity observations

Preserve the complete JSON values exactly as emitted. Require exactly one of each:

1. `MIGRATION_DATABASE_ROLE_OBSERVATION=` — expected `session_user/current_user` to identify `watch_migrator`.
2. `TEST_DATABASE_ROLE_OBSERVATION=` — expected `session_user/current_user` to identify the isolated bootstrap account `watch_test`.
3. `APP_TEST_DATABASE_ROLE_OBSERVATION=` — expected `session_user/current_user` to identify `watch_test_app`; this runner probe alone is not sufficient.
4. `APPLICATION_SESSION_ROLE_OBSERVATION=` — emitted from the actual application Session used by the Operator adapter; expected `session_user/current_user` to identify `watch_test_app`.

Each observation must include the PostgreSQL server version. Also preserve `ALEMBIC_HEAD` and `ALEMBIC_CURRENT`; both must be exactly `0020_rw4_task_identity`. Do not infer identity from configured DSNs or substitute the runner probe for the actual-session marker.

## 6. Expected-versus-observed evidence

Record each item separately, with exact identifiers/counts and evidence locators:

1. Fixture preconditions: one Team, one TeamPolicy version, one pre-existing active Thread, same-Team Signal/Snapshot, source-attribution Task, and authenticated principal/grant.
2. TeamExperienceChunk count is exactly zero before the operation.
3. Operator request Task is created through Control Room with exactly one `operator_update_requested` Event.
4. Operator operation succeeds: Task status `done`, `committed_count=2`, `rejected_count=0`, `attempt_count=1`.
5. Exactly one low-confidence active Hypothesis and one EvidenceLink are created. The EvidenceLink must match the expected Signal/Snapshot, quote, hash, and exact offsets.
6. Exactly one `operator_update_committed` Event, one task-completion Event, and one TaskExecution Outcome exist for the Operator Task.
7. TeamExperienceChunk remains exactly zero after the first commit.
8. Exact replay returns the same Task and Outcome identities; it creates no duplicate business writes, request/commit/completion Events, EvidenceLink, or ConfidenceChange.
9. TeamExperienceChunk remains exactly zero after replay.
10. Preserve the generated `R8_IDENTITY_MANIFEST=` line verbatim. Parse a copy of the JSON suffix only; do not reconstruct or edit the raw line.

The existing test's assertions and manifest define the frozen expected cardinalities. A zero exit code alone is not PASS.

## 7. Transcript, artifact, and cleanup requirements

Evidence root and per-run directory:

- Default evidence root: the current user's Local Application Data directory, followed by `Watch-Project\Evidence\CG-01` (on Windows, typically `%LOCALAPPDATA%\Watch-Project\Evidence\CG-01`).
- Optional override: the Operator may supply `-EvidenceRoot <path>` to the wrapper. The supplied path is treated as the evidence root, not as the per-run directory.
- Per-invocation evidence directory: `<EvidenceRoot>\<generated-RunId>\`. The wrapper creates this unique child directory only after all technical preflight checks pass and the Run ID is allocated.

The wrapper must refuse to overwrite any existing per-run evidence directory or artifact. It verifies that the evidence root is available and writable before Run ID allocation. The Run ID is generated from the actual UTC start timestamp plus a uniqueness suffix. Preflight refusals before Run ID allocation are not scenario attempts and produce no formal Run ID.

Use an immutable raw transcript filename containing the Run ID. Retain the exact command, repository SHA, Run ID, UTC start/end times, Windows/PowerShell/Python/uv/Docker/PostgreSQL versions, image digest, migration revision, all role observations, manifest, native exit markers, and cleanup evidence.

After the runner exits, require exactly one each of:
- `R8_IDENTITY_MANIFEST=`
- `MIGRATION_DATABASE_ROLE_OBSERVATION=`
- `TEST_DATABASE_ROLE_OBSERVATION=`
- `APP_TEST_DATABASE_ROLE_OBSERVATION=`
- `APPLICATION_SESSION_ROLE_OBSERVATION=`

Also verify JSON validity, expected native exit-code markers, the final runner success/cleanup messages, exact environment restoration, container absence, and absence of every captured anonymous volume. Stop and checksum the untouched raw transcript before creating a separate sanitized excerpt; record redactions and checksum the excerpt separately. Never reconstruct missing markers from terminal output or conversation text.

No persistent `watch` database, production credential, live source/provider, or external network request is permitted. If the target, role, source SHA, fixture, identity marker, transcript capture, or cleanup cannot be verified, stop and classify the attempt INCONCLUSIVE/BLOCKED/ABORTED as appropriate.

## 8. Authorization status and stop conditions

This is Revision 3. It replaces the prior scheduled packet, including the fixed Run ID `R8IT-CG01-20261130T080000Z-01` and planned UTC start `2026-11-30T08:00:00Z`. The fixed Run ID is retired and must not be used. No CG-01 scenario execution occurred under that packet; the earlier attempt was rejected by the time gate before the runner started.

**On-demand execution rule:**

- There is no planned execution date, clock time, or narrow execution window.
- Once this exact packet is explicitly authorized, the Operator may invoke the wrapper whenever ready.
- The wrapper performs all preflight checks first: expected repository root/origin, clean `main` worktree, local `main` exactly equal to the already-fetched `origin/main`, presence of this on-demand packet revision on `main`, packet-base ancestry, availability of the pinned executable commit, Docker daemon, locally cached immutable image, and required tools. The wrapper does not fetch, pull, switch branches, or repair repository state; synchronize and inspect the repository before invocation.
- If preflight fails, the wrapper stops before allocating a Run ID or invoking the scenario. Correct the prerequisite and invoke again only while the same authorization remains applicable; a preflight refusal is not a scenario attempt.
- After preflight succeeds, the wrapper generates a fresh unique Run ID using the actual UTC start time and a uniqueness suffix, creates a new evidence directory, starts the raw transcript, and invokes the exact runner command once.
- Once the scenario runner has been invoked, that Run ID is consumed regardless of PASS, FAIL, INCONCLUSIVE, BLOCKED, or ABORTED outcome. Preserve its evidence and do not retry under that Run ID.
- A second scenario invocation, changed execution scope, or retry after runner invocation requires a new Run ID and separate explicit authorization.

**Execution is not authorized by this proposal or by PR #244.** The Operator must explicitly approve this exact on-demand packet, including the source SHA, test node, command, image, fixture, application identity, evidence-generation rules, transcript requirements, and cleanup requirements, before the opt-in variable is set or the scenario is invoked.

Any change to the source SHA, test node, command, image, fixture contract, application identity, or evidence/cleanup contract requires this packet to be revised and approved again. The wrapper's generated Run ID and actual UTC timestamps are execution records, not preconditions or scheduling constraints. C-01 remains separately gated.

**Current disposition:** adaptation merged; end-to-end execution under `watch_test_app` not yet performed; historical CG-01/C-01 records remain INCONCLUSIVE; combined technical scope not fully passed; project remains Pre-R8-ready.
