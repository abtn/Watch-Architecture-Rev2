# CG-01 verification under the disposable non-superuser application identity

**Status:** Revision 9 — disposable-runner cleanup and executable-source pin reconciliation; no execution is authorized.
**Revision:** 8.
**Supersedes:** Revision 8 (retained in Git history; its historical execution pins are not current authorization).
**Development state:** Pre-R8-ready.
**Execution mode:** On demand. No fixed date, time, waiting period, or execution window.
**Run ID:** Generated uniquely by the wrapper only after all preflight checks pass and immediately before the transcripted attempt begins. The Run ID is recorded in UTC and includes a uniqueness suffix; it is not preassigned or reusable.
**Executable source baseline:** `56f2c7972631fb8d996322691ac329874932c4c9` — squash-merge commit for PR #263; includes the persisted EvidenceLink read-back assertions, strict origin/source/port preflight, loopback-only Python socket guard, and the corrected disposable-runner cleanup implementation.
**Scenario:** CG-01 only. C-01 remains separately gated.

## 1. Purpose and decision boundary

This packet records the bounded CG-01 application-identity verification history and defines the exact technical contract for any separately authorized future attempt. Revision 6 closed a source-review gap by requiring persisted EvidenceLink provenance and quote-offset read-back assertions, manifest emission, and wrapper validation; it does not authorize execution. PR #243 provisioned the disposable `watch_test_app` identity and bounded grants/lock helpers; PR #244 added the opt-in application-session path; PR #250 corrected the missing `signal_id` and `identity_version` task INSERT grants and added regression assertions. Two subsequent authorized scenario attempts have now exercised the path: the first is FAIL (grant denial), and the second is INCONCLUSIVE (the targeted test passed, but the wrapper rejected the manifest's canonical snapshot hash). Neither historical disposition is upgraded by later code corrections.

The test now keeps fixture creation, pre/post durable-state inspection, and fixture cleanup on the bootstrap `session_factory`. Only the `OperatorApplicationAdapter` uses `application_session_factory` when `WATCH_CG01_USE_APPLICATION_TEST_IDENTITY=1`. The default test/CI path remains unchanged and continues to use the bootstrap identity.

Historical attempt records are immutable and remain in `docs/testing.md` and `PLAN.md`. Attempt 1 (`R8IT-CG01-20261130T083842Z-53d81d5b`) remains FAIL. Attempt 2 (`R8IT-CG01-20261130T093607Z-71cebe92`) remains INCONCLUSIVE: the targeted test passed, but evidence validation failed on the canonical `snapshot_hash` representation. PR #252 corrected that comparison and added regression coverage; it does not retroactively change the historical attempt. This Revision 9 packet preserves the Revision 6 evidence contract and Revision 7/8 reconciliations, then advances the executable source pin to the PR #263 squash-merge commit so the detached execution worktree contains the corrected disposable-runner cleanup implementation. It authorizes no scenario invocation, Run ID allocation, C-01, campaign, production operation, or R8-ready transition.

## 2. Pinned contract and executable baseline

| Element | Pin |
|---|---|
| Executable source baseline | `56f2c7972631fb8d996322691ac329874932c4c9` (PR #263 squash merge) |
| CG-01 scope/proof freeze | PR #223 merge `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2` |
| Result-recording protocol | PR #224 merge `6c9732b41f3a701ecb11ce2b4bbab7a6e40badc4` |
| Disposable PostgreSQL runner | PR #225 merge `b5d6a79c85e30f0dd41ed40b5c86e3fb7a60e001`, extended by PRs #229, #231, and #236 |
| Disposable app identity and scoped lock helpers | PR #243 merge `3ce75202622d0552c0fa34a6c5c01fa058e8b7a7` |
| CG-01 opt-in application session path | PR #244 merge `3d04376edd508b216d7fdd5d63abb6ed71a2bbb9` |
| Disposable app task INSERT grant correction and regression assertions | PR #250 merge `9f64d6c0d87dc5f3ffae6360e190bdeaeeb749a5` |
| Packet/source baseline reconciliation | PR #251 merge `ecb63dbbbc99f30e57e02a86c0e5233664b6b3b2` |
| Canonical snapshot hash validation correction and regression test | PR #252 merge `212174a2b3eb3ae4fc36d9d631080fda19402729` |
| Historical attempt evidence and plan reconciliation | PR #253 merge `a0cf66525e4369e3a4ac0e123dadf3ddfb09dc1e` |
| Execution preflight and loopback network hardening | PR #258 squash merge `696905b9898783938dd726947e689295e31d8506` |
| Migration revision | Sole head/current expected: `0020_rw4_task_identity` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |

The application-identity scenario boundary remains unchanged. PR #258 (squash merge `696905b9898783938dd726947e689295e31d8506`) hardens the wrapper's GitHub origin normalization, verifies the packet-pinned source is an ancestor of current `main`, and requires Docker's single PostgreSQL mapping to be IPv4 loopback with a valid dynamic port. It also adds the opt-in Python socket guard for DNS, TCP, and UDP loopback-only behavior. This guard is not an OS firewall or a complete native-code sandbox; the frozen path remains synthetic-fixture plus local SnapshotStore and loopback PostgreSQL only. The explicit environment-variable opt-in still selects the Operator adapter's application session factory. Revision 6 strengthened the evidence contract: the test must compare persisted EvidenceLink fields to the submitted proposal and exact Snapshot bytes, and the wrapper must independently validate those emitted values. PR #250 corrects the disposable app role's explicit `tasks` INSERT column list to include `signal_id` and `identity_version`; PR #252 corrects canonical snapshot hash validation to compare the `sha256:`-prefixed manifest value as well as the `snap://sha256/` reference, and adds a regression assertion. PR #252's exact-head CI validates the correction and repository suite. It does not constitute a new end-to-end CG-01 attempt and does not upgrade either historical attempt.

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
5. Exactly one low-confidence active Hypothesis and one EvidenceLink are created. Read the persisted EvidenceLink back through the bootstrap session and require `source_kind = signal`, the exact same-Team `signal_id`, exact `snapshot_ref` and canonical `snapshot_hash`, exact quote text, and exact `quote_start`/`quote_end` copied from the submitted proposal. Verify that slicing the immutable Snapshot bytes at those offsets decodes to the exact quote. The manifest must emit these persisted fields under `identities.evidence_link`; the wrapper must validate each field against the packet-pinned fixture and require its Signal identity to equal `identities.signal_id`.
6. Exactly one `operator_update_committed` Event, one task-completion Event, and one TaskExecution Outcome exist for the Operator Task.
7. TeamExperienceChunk remains exactly zero after the first commit.
8. Exact replay returns the same Task and Outcome identities; it creates no duplicate business writes, request/commit/completion Events, EvidenceLink, or ConfidenceChange.
9. TeamExperienceChunk remains exactly zero after replay.
10. Preserve the generated `R8_IDENTITY_MANIFEST=` line verbatim. Parse a copy of the JSON suffix only; do not reconstruct or edit the raw line. Include `rejected_count` and `attempt_count` in observations, and require exactly `0` and `1`, respectively. The persisted `identities.evidence_link` object must include `source_kind`, `signal_id`, `snapshot_ref`, `snapshot_hash`, `quote_text`, `quote_start`, and `quote_end`.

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

This is Revision 9 and supersedes Revision 8 as the current packet text. Revisions 4–8 remain available in Git history. Revision 9 pins the executable source to PR #263's actual squash-merge commit `56f2c7972631fb8d996322691ac329874932c4c9`, not its PR branch head. This is necessary because the wrapper executes `scripts/test-disposable-postgres.ps1` from its detached executable-source worktree; pinning the earlier PR #258 commit would have selected the pre-PR-263 runner (`71dd0125830d1a6c73182238ee9ea733c6b7c344`) and bypassed the cleanup hardening merged by PR #263. The PR #263 source contains the corrected runner (`041494253fca55a6d11207d04d55d9959a5fc0b3`), including cleanup after any container-create attempt, container lookup/removal and absence verification, anonymous-volume verification, independent environment restoration, and preservation of execution plus cleanup failures. It also contains the final pre-Run-ID freshness-failure worktree cleanup. Revision 8's exact packet content, Revision 6 persisted EvidenceLink contract, and Revision 7 squash-pin correction are preserved as history. PR #258's origin normalization, source ancestry, strict Docker loopback/dynamic-port validation, and opt-in loopback-only Python socket guard remain in the pinned ancestry. The guard blocks non-loopback DNS/TCP/UDP through Python socket APIs but is not an OS firewall or a complete native-extension sandbox. The frozen CG-01 path uses synthetic fixture data, a local SnapshotStore, and loopback PostgreSQL; any future native network client or external dependency requires OS/container-level egress restriction and another packet revision. Both Run IDs remain consumed and immutable; neither may be reused. The historical dispositions are: `R8IT-CG01-20261130T083842Z-53d81d5b` = FAIL; `R8IT-CG01-20261130T093607Z-71cebe92` = INCONCLUSIVE.

**On-demand execution rule:**

- There is no planned execution date, clock time, or narrow execution window.
- Once this exact packet is explicitly authorized, the Operator may invoke the wrapper whenever ready.
- The wrapper performs all preflight checks first: expected repository root/origin, clean `main` worktree, local `main` exactly equal to the already-fetched `origin/main`, presence of this on-demand packet revision on `main`, packet-base ancestry, availability of the pinned executable commit, Docker daemon, locally cached immutable image, and required tools. The wrapper does not fetch, pull, switch branches, or repair repository state; synchronize and inspect the repository before invocation.
- If preflight fails, the wrapper stops before allocating a Run ID or invoking the scenario. Correct the prerequisite and invoke again only while the same authorization remains applicable; a preflight refusal is not a scenario attempt.
- After preflight succeeds, the wrapper generates a fresh unique Run ID using the actual UTC start time and a uniqueness suffix, creates a new evidence directory, starts the raw transcript, and invokes the exact runner command once.
- Once the scenario runner has been invoked, that Run ID is consumed regardless of PASS, FAIL, INCONCLUSIVE, BLOCKED, or ABORTED outcome. Preserve its evidence and do not retry under that Run ID.
- A second scenario invocation, changed execution scope, or retry after runner invocation requires a new Run ID and separate explicit authorization.

**Execution is not authorized by this Revision 9 packet, its wrapper, prior PRs or their CI runs, or this documentation reconciliation.** The authorizations for both historical attempts were consumed. A future CG-01 scenario invocation requires a new, separate, explicit Operator authorization that names the exact merged Revision 9 packet blob, exact wrapper blob, executable source SHA, test node, command, image, fixture, identity contract, persisted EvidenceLink fields and offsets, manifest rules, transcript requirements, and cleanup requirements. That authorization must be given after this exact Revision 9 packet and wrapper are merged and synchronized. No current authorization exists; do not set the opt-in variable, allocate a Run ID, or invoke the runner.

Any change to the source SHA, test node, command, image, fixture contract, application identity, or evidence/cleanup contract requires this packet to be revised and approved again. The wrapper's generated Run ID and actual UTC timestamps are execution records, not preconditions or scheduling constraints. C-01 remains separately gated.

**Current disposition:** attempt 1 is FAIL because the actual `watch_test_app` application session's task INSERT was denied by the incomplete disposable grant. Attempt 2 is INCONCLUSIVE: the actual application-session role and targeted test were successful, but wrapper validation rejected the manifest's canonical `snapshot_hash` representation. PR #250 corrected the grant; PR #252 corrected the snapshot-hash comparison and added regression coverage. Neither correction retroactively upgrades historical evidence, and no new end-to-end CG-01 attempt has been run against the corrected combined baseline. Both Run IDs are consumed and immutable. CG-01 protocol-level acceptance remains open; C-01 remains separately gated; combined technical scope has not passed; project remains Pre-R8-ready.


### Revision 8 — PR #258 execution-hardening source-pin reconciliation (2026-11-30)

PR #258 was squash-merged at `696905b9898783938dd726947e689295e31d8506`. Revision 8 pins this exact mainline commit, advances the wrapper's packet blob and revision guards, and records the hardening scope and network-boundary limitation. The PR #258 branch head is not used as the executable source pin. The exact-head CI run [#2571](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46415834401) passed all jobs, including PowerShell parsing, isolated database provisioning/identity observation, lint, type-check, full tests, and cleanup. This revision is documentation and pin reconciliation only; it does not allocate a Run ID, invoke CG-01, authorize C-01, change historical dispositions, or change Pre-R8-ready status.


### Revision 9 — PR #263 disposable-runner cleanup/source-pin reconciliation (2026-12-01)

PR #263 was squash-merged at `56f2c7972631fb8d996322691ac329874932c4c9`. Review after that merge found that the Revision 8 wrapper creates a detached worktree at the pinned executable source and invokes the disposable PostgreSQL runner from that worktree. The Revision 8 pin (`696905b9898783938dd726947e689295e31d8506`) therefore selected the pre-hardening runner blob `71dd0125830d1a6c73182238ee9ea733c6b7c344`, not the cleanup-hardened runner merged by PR #263. Revision 9 advances the source pin to the PR #263 squash merge, whose runner blob is `041494253fca55a6d11207d04d55d9959a5fc0b3`. The wrapper's packet blob guard and Revision guard are advanced together. This is a provenance correction: the intended scenario test, fixture, identity contract, image, and evidence assertions do not change. PR #263's exact-head CI run [#46615890780](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46615890780) passed; this CI result is not a CG-01 scenario execution. No Run ID is allocated, no scenario is invoked, no historical disposition is upgraded, and no C-01 or R8-ready transition is authorized.
