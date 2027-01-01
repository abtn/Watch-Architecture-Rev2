# Testing and Verification

Tests are evidence for the behavior they exercise. A green focused test is not proof that the full suite, database migration path, or milestone gate passed.

## Standard checks

Run the focused tests first, then applicable broader checks:

```bash
uv run pytest tests/test_<area>.py
uv run ruff check <changed-paths>
uv run mypy core
git diff --check
```

When required by the task or milestone, also run:

```bash
uv run pytest
uv run ruff check .
uv run alembic upgrade head
```

Use commands supported by `pyproject.toml` and the current repository environment. Report exact commands and outcomes; do not infer success from inspection.

## Current verification baseline after RW-5 contract merge — 2026-11-24

- PR #182 exact tested head: `1f41c4d0a8a9408612dea802b87d5952a76981e4`; hosted CI [run #45398352689](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45398352689) passed the fresh PostgreSQL migration/head checks, Ruff, Mypy, patch-whitespace check, and full suite: **1,311 passed, 130 warnings**.
- PR #182 merge: `183c0307c04dad0aa31dfbfb1e268d5595521e81`. Its merge commit has the same Git tree as the tested PR head. Post-merge `main` CI [run #45400238332](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45400238332) completed successfully on that exact merge commit.
- The earlier PostgreSQL spike revision `5e9a64054e151736a813bb3cb0749126ffa59613` had four clock-health test cases (one singleton-lock test and three parameterized incident-latch cases). The final spike removes those four and adds one `FOR NO KEY UPDATE` FK-lock-inversion completion test. The net suite change is therefore **−3**, matching the earlier 1,314 and current 1,311 totals. This is test removal/addition accounting, not an unexplained coverage loss.
- The 130 warnings are the existing Alembic `path_separator` deprecations. The 77-warning B2 result is a valid historical result for its then-smaller 806-test suite; it is not the current warning baseline.
- PostgreSQL execution evidence is specifically PostgreSQL 16 using `pgvector/pgvector:pg16`. No different production PostgreSQL major version is established by repository configuration.

### Programmer-local disposable PostgreSQL loop

From the repository root in PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
uv sync --locked
.\scripts\test-disposable-postgres.ps1
```

The script starts a uniquely named disposable `pgvector/pgvector:pg16` container on a dynamically assigned loopback port, migrates that database to the sole Alembic head, runs Ruff, Mypy, and the full pytest suite, then removes the container. It captures both the presence and exact value of `DATABASE_URL`, `TEST_DATABASE_URL`, and `PGPASSWORD`, restores them in a `finally` block, and verifies the restoration. It does not target the persistent `watch` database.

**Programmer-local verification — PR #183 exact head:** branch `housekeeping-local-ci-and-rw4-sequence-20261124`, HEAD `89d217be8395a06a45151907dc00963be6f212b5`. The Programmer ran this wrapper on the exact head. A fresh disposable `pgvector/pgvector:pg16` container was created on a dynamically assigned loopback port; `uv run alembic upgrade head` and Alembic current/sole-head checks passed; Ruff passed; Mypy passed with no issues in 42 source files; the full suite passed (**1,311 passed, 130 warnings in 380.11s**). The wrapper removed the disposable container and verified exact restoration of `DATABASE_URL`, `TEST_DATABASE_URL`, and `PGPASSWORD`. The final PowerShell exit-code check also passed. The 130 warnings are existing Alembic `path_separator` deprecations in migration tests.

**Hosted exact-head verification:** GitHub Actions [run #45420308303](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45420308303) completed successfully on the same exact head. Fresh PostgreSQL migration/head checks, Ruff, Mypy, patch whitespace, and the full suite (**1,311 passed, 130 warnings in 246.93s**) passed. This evidence supersedes the earlier failed restoration assertion on PR #169 and the absence of local verification on PR #178; those historical records remain unchanged.

## Current RW-3 status

RW3.1–RW3.3 are formally accepted and merged. RW3.4 implementation and corrective recovery behavior are merged through PRs #152, #163, #165, #167, #169, and #178; documentation reconciliation PRs #168 and #170 are merged. The 35-row ledger remains **28 PASS / 7 PARTIAL / 0 OPEN**. PR #169's exact-head hosted CI passed with 1,296 tests and Programmer-local verification passed 163 focused and 1,296 full tests, Ruff, Mypy, and disposable PostgreSQL phases; its final environment-restoration assertion failed, so exact restoration is not claimed. PR #178's exact-head hosted CI passed with 1,303 tests; no Programmer-local verification was performed on #178. Formal RW3.4 Operator acceptance is **deferred**, not pending. Live provider authorization remains closed; deterministic fake providers only. Current milestone status and authorization are owned by [PLAN.md](../PLAN.md).

## RW3.4 bounded recovery-marker proof follow-up — PR #178 merged 2026-11-23

**Merge:** `1e7c7f1a1b2e30d3b25039e677f8d3757c0cc4d4`. **Exact tested head:** `f9e75301aa9e4368d65068c0cb215851f71bfd3b`. **Base:** `main` at `df572e6b90c5bb416546c7f86733c16eefd6f606`, after PR #177.

- Three parametrized full-recovery cases corrupt each Context identity field (`context_event_id`, `context_snapshot_ref`, `context_content_hash`) in an existing `update_thread_rejected` marker. Recovery detects the mismatch, records an inconsistency marker, and follows the existing fail-closed path.
- Four parametrized cases cover duplicate and future-attempt terminal markers for both `update_thread_committed` and `update_thread_rejected`. The validator refuses terminalization when marker cardinality or attempt identity cannot prove the authoritative business-commit boundary: `TaskNotFinalizable` propagates, the Task remains `running`, and no `task_failed` Event or terminal `task_execution` Outcome is written. Existing committed business writes remain exactly once; rejected cases create none. Repeated recovery adds no duplicate marker, Outcome, business write, or provider call.
- The in-session attempt caller-contract audit found only `UpdateThreadWorker` and `TaskRuntime` recovery as production callers. Both lock and revalidate the Task/current attempt before invoking the commit path. Direct mismatched-attempt calls are outside the supported caller contract; no synthetic unsupported-call test was added.
- Hosted CI [run #1775](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45256892566) passed on exact head `f9e75301aa9e4368d65068c0cb215851f71bfd3b`: **1,303 passed** (130 warnings; 252.52s), fresh PostgreSQL migration/head checks, Ruff, Mypy, and patch-whitespace validation.
- This was a tests-and-documentation-only follow-up: no production code, schema, migration, provider, or runtime behavior changed. No Programmer-local verification was performed on #178.
- The broader Context tuple/state cross-product, duplicate write outcomes across every replay state, and full locked Session/Task/attempt matrix remain PARTIAL. The ledger remains **28 PASS / 7 PARTIAL / 0 OPEN**; formal RW3.4 acceptance remains deferred.

## RW3.4 empty-result Context integrity and lifecycle-authority follow-up — PR #169 merged 2026-11-23

**Merge:** `2190c6362b4884286d55d1d24d94c3e176969d72`. **Exact tested head:** `02154e8a7070981ebd39efc7eb1fb3e40e18cbf6`. **Base:** `main` at `b00c6df93f224bca03168b7894ec3e154b2293ec`, after merged PR #168.

**Test addition:** `test_empty_proposal_recovery_context_substitution_fails_closed` is parameterized over `context_event_id`, `context_snapshot_ref`, and `context_content_hash` in both the durable generation receipt and empty proposal Event (six cases). Each case creates a real empty proposal receipt/proposal pair with deterministic fake provider, suppresses only the first terminal finalize to simulate interruption, corrupts one durable tuple field, and invokes full `TaskRuntime.recover_interrupted()`. It asserts terminal failure, exactly one recovery-inconsistency Event, one `task_failed` Event and execution Outcome, no proposal/commit/disposition/business writes, no provider reinvocation, and repeated-recovery no-op. This strengthens `RW-CTX-06` but does not claim full tuple/state cross-product closure. The additional parameterized test `test_empty_result_recovery_rejects_duplicate_or_future_attempt_evidence` covers duplicate current-attempt and future-attempt generation receipt Events and proposal Events (four cases). Each case verifies terminal failure, exactly one inconsistency marker/Task failure/Outcome, no business writes, no provider reinvocation, and repeated-recovery no-op. These targeted guards strengthen `RW-REPLAY-01`, `RW-RT-02`, `RW-REC-01`, and `RW-RP-01`; duplicate/future commit/rejection markers and mismatched in-session attempt calls remain residual qualifications.

**Lifecycle-authority source audit:** inspected `core/task_runtime.py`, `core/dispatcher.py`, `core/update_thread_worker.py`, `core/evaluation_tasks.py`, `core/knowledge_quality_tasks.py`, `core/knowledge_lifecycle_tasks.py`, `core/knowledge_revalidation_tasks.py`, and `core/operator_application.py`. One `TaskRuntime` implementation owns lifecycle status/attempt transitions, admission, finalization, failure reporting, and interrupted recovery. The named workers/adapters delegate lifecycle operations to it. `TaskDispatcher` dispatches only `ingest_source`. No alternate scheduler or lifecycle implementation was found in the inspected source tree. This closes `RW-WK-01` for the current tree by source inspection; it is not a guarantee against future additions.

**Recovery timing contract:** `update_thread` has a 45-second absolute deadline; normal `TaskRuntime.recover_interrupted()` uses a strict greater-than-60-second stale threshold. Receipt-only-before-deadline is therefore unreachable through normal recovery. The reachable receipt-only case is after expiry and must terminalize without materializing proposals or reinvoking the provider. Earlier recovery would require a new safe lease/ownership synchronization mechanism, not a test-only in-session call.

**Ledger disposition:** `RW-WK-01` moves from PARTIAL to PASS. The six Context regressions strengthen but do not close `RW-CTX-06`; `RW-REPLAY-01`, `RW-RP-01`, `RW-RT-02`, and `RW-REC-01` retain their duplicate/cross-attempt or locked-session qualifications. `RW-REQ-01` and `RW-POL-01` remain explicit external integration boundaries (production host authentication and production TeamPolicy publishing/lock serialization). Current ledger: **28 PASS / 7 PARTIAL / 0 OPEN**. Formal RW3.4 Operator acceptance remains pending. Hosted exact-head CI [#45171335421](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45171335421) passed on the exact tested head with fresh PostgreSQL migration/head checks, Ruff, Mypy, patch-whitespace validation, and **1,296 passed**.

**Programmer-local Windows verification on the exact PR head:** branch `rw3-4-pr169-local-verify-20261123`; HEAD `02154e8a7070981ebd39efc7eb1fb3e40e18cbf6`. `uv sync --locked`, Ruff, Mypy (42 source files), and focused `tests/test_update_thread.py` (**163 passed**) succeeded. Two independent disposable PostgreSQL phases migrated to `0019_rw1_world_memory`; the full suite passed (**1,296 passed, 130 existing Alembic `path_separator` deprecation warnings**). Both containers were removed. Final checks confirmed the expected branch/HEAD and clean worktree. The script then failed its `DATABASE_URL` restoration assertion; a follow-up showed all three process variables (`DATABASE_URL`, `TEST_DATABASE_URL`, `PGPASSWORD`) present as empty strings, but their pre-run states were not captured independently. Exact environment restoration is therefore **not claimed**. No persistent database was used.
## RW3.4 committed-recovery finalization correction — PR #167 — 2026-11-23

**Status:** [PR #167](https://github.com/abtn/Watch-Architecture-Rev2/pull/167) was squash-merged to `main` at `36da6a6f838d48b8709b5dcab252e35028c61899`. Its exact PR head `d2139c41ec3450f7198e61bdd1169edbeff13e01` passed hosted CI [run #45147241723](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45147241723): **1,286 passed**, fresh PostgreSQL migration and Alembic head/current checks, Ruff, Mypy, and `git diff --check` all passed. No schema or migration changed; the migration head remains `0019_rw1_world_memory`. This is a narrowly scoped production recovery-finalization correction plus a strengthened regression test.

**Correction:** When a durable inconsistency marker follows a commit/rejection marker whose Context identity tuple is corrupted, recovery must preserve already-committed business writes and still terminalize the Task. The validator distinguishes pre-commit from post-commit integrity failure: before the commit boundary it retains the empty-business-write assertion; after a valid prior commit/rejection marker it validates stable Task/Team/attempt/model-worker identity and does not incorrectly require committed writes to be absent. It never replays or reapplies the business transaction.

**Regression proof:** `test_committed_marker_context_substitution_fails_closed_without_reapplying` now corrupts each of the three committed-marker Context fields and drives the case through `TaskRuntime.recover_interrupted()`. It asserts Task status `failed`, exactly one Task execution Outcome and `task_failed` Event, no additional Hypothesis/business Events, no provider reinvocation, and a second recovery no-op. This is full lifecycle/recovery evidence, not merely an in-session recovery seam. It does not enumerate every Context-tuple/state combination or add a rejected-marker-specific regression.

**Programmer-local Windows verification:** passed on exact PR #167 head `d2139c41ec3450f7198e61bdd1169edbeff13e01`: `uv sync --locked`, Ruff, Mypy (42 source files), focused `tests/test_update_thread.py` (**153 passed**), full suite (**1,286 passed, 130 existing Alembic `path_separator` deprecation warnings**), disposable PostgreSQL migration/current/single-head checks, and `git diff --check`. The disposable database/container was removed and the original branch/worktree was preserved. Local Python was 3.14.7; hosted CI used Python 3.12, so hosted CI is the runtime-parity evidence.

**Disposition boundary:** PR #167 changes neither the 27 PASS / 8 PARTIAL / 0 OPEN ledger totals nor formal acceptance state. It strengthens evidence mapped to `RW-CTX-06`, `RW-REPLAY-01`, `RW-RT-02`, `RW-REC-01`, and `RW-RP-01`; their remaining qualifications stay open. It does not authorize live-provider calls or implement production host authentication/TeamPolicy publishing.


## RW3.4 test-only proof follow-up — PR #165 — 2026-11-23

**Status:** [PR #165](https://github.com/abtn/Watch-Architecture-Rev2/pull/165) merged to `main` at `864ff905f4fd70f36eea9d0505dfa1d9b61e35fc`, following documentation reconciliation PR #164 at `1165897898cad9ab4f208c5e430ccbb88f1c558a`. The rebased PR head `0837989d97fb66c7118d2269dfcb0f0428aacce8` passed hosted CI run [#45137574333](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45137574333). This was test-only: no production code, schema, migration, provider authorization, host composition, or TeamPolicy publisher was changed.

- Exact test commit: `a3e1d15b4ea4a7954e3b3b01d2852af80351eb45`.
- Hosted exact-head CI: [run #45070550411](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45070550411) completed successfully.
- Full suite: **1,286 passed, 130 existing Alembic `path_separator` deprecation warnings**.
- Fresh PostgreSQL migration and current/single-head checks passed; Ruff, Mypy, and `git diff --check` passed.

**Proof additions:**

- `test_empty_proposal_recovery_finalizes_success_no_change` leaves a durable empty receipt/proposal set with finalization suppressed, then recovers it through TaskRuntime. It asserts `success_no_change`, reconciled charge, exactly one receipt and proposal Event, no business writes, one provider call, and a second recovery no-op.
- The existing `test_interrupted_provider_call_marks_reserved_charge_unknown_before_retry` was strengthened to assert that no receipt, proposal Event, proposal disposition, commit marker, or business row is created when recovery sees a reserved charge without a receipt.
- `test_committed_marker_context_substitution_fails_closed_without_reapplying` varies the committed marker's Context Event ID, Snapshot reference, and content hash. The in-session recovery seam writes an inconsistency marker and preserves the already-committed business state; the test checks no additional business Event or Hypothesis is applied.
- `test_update_thread_worker_persists_valid_usage_before_parser_failure` now exercises malformed/duplicate/non-standard JSON, unknown and forged fields, invalid UUID/source reference, unsupported proposal kind, and excessive proposal count through the worker/TaskRuntime integration. It asserts terminal parser failure, reconciled usage, and no proposal disposition or business writes.
- `test_context_uses_task_pinned_policy_after_policy_advancement` creates a Task pinned to policy v1, appends policy v2, and proves Context assembly still embeds v1 with the expected active Hypothesis/EvidenceLink membership.

**Ledger effect:** `RW-CTX-04`, `RW-PR-01`, and `RW-PF-01` move from PARTIAL to PASS. The candidate 35-row ledger is **27 PASS / 8 PARTIAL / 0 OPEN**. P1 was existing coverage and was strengthened, not duplicated. Recovery/replay cross-product rows remain PARTIAL; host composition/authentication and production TeamPolicy publisher/lock serialization remain unimplemented boundaries. Programmer-local Windows verification passed on the exact PR #165 candidate commit `9f41d9eb87c175b5070f4154f600d1c6bb85a47e`: 1,286 tests, disposable PostgreSQL migration/current/single-head checks to `0019_rw1_world_memory`, Ruff, Mypy (42 source files), and `git diff --check`; cleanup, environment restoration, exact HEAD, and clean worktree checks passed. The exact local run is detailed below. Formal RW3.4 Operator acceptance remains pending; live provider authorization remains closed and tests use deterministic fakes only.

## RW3.4 Programmer-local Windows verification — PR #165 candidate — 2026-11-23

**Exact tested branch:** `rw3-4-pr165-local-verify-20261123`

**Exact tested commit:** `9f41d9eb87c175b5070f4154f600d1c6bb85a47e`

**PR candidate:** [#165](https://github.com/abtn/Watch-Architecture-Rev2/pull/165).

The programmer ran the guarded sync-and-test script after fetching and verifying the exact PR head. The script confirmed the expected branch and SHA, a clean worktree, and an already-up-to-date fast-forward state.

**Results:**
- `uv sync --locked`: passed.
- Fresh disposable PostgreSQL container on dynamically assigned loopback port: created successfully.
- `uv run alembic upgrade head`, `alembic heads`, and `alembic current`: passed; one head, `0019_rw1_world_memory`.
- `uv run ruff check core tests migrations`: passed.
- `uv run mypy core`: passed, 42 source files.
- `git diff c56b553a1761a4730a0921185d84dec304a2225f...HEAD --check`: passed.
- `uv run pytest -q`: **1,286 passed, 130 warnings** in 371.36s (6:11).
- Warnings were existing Alembic `path_separator` deprecation warnings in migration tests; no test failed.
- Disposable PostgreSQL container cleanup succeeded. The script's final checks retained the exact branch and HEAD and a clean worktree; database URL environment variables were restored.

**Hosted exact-head CI:** PR #165 run [#45071241347](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45071241347) completed successfully on the same exact commit.

This is programmer-reported local verification of the PR #165 candidate source tree. It does not constitute formal RW3.4 Operator acceptance or authorize live-provider calls.

## RW3.4 recovery and evidence integration — PR #163 — 2026-11-23

**Consolidated PR:** [#163](https://github.com/abtn/Watch-Architecture-Rev2/pull/163), merged to `main` at `6cbef27cd4fb39b1d1c860de8bf419046f35d5ae`.

- Integration branch: `rw3-4-integrated-evidence-20261122`.
- Exact PR head: `a256a7da8682747581e44cc9381bba4646c822da`.
- Base before integration: `dd73740e4393fc69838bb1a6345e8f9c6e3c4707`.
- Source PRs #157–#162 were consolidated into #163 and then closed as superseded, unmerged PRs. Their source branches were preserved.
- Changed files: `core/world_memory.py`, `tests/test_update_thread.py`, `tests/test_world_memory.py`, and `tests/test_generation_cost.py`. No schema or migration files changed.

**Hosted exact-head CI:**

- [GitHub Actions run #45064469109](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45064469109) completed successfully on exact PR head `a256a7da8682747581e44cc9381bba4646c822da`.
- Full suite: **1,274 passed**.
- Fresh PostgreSQL migration and single Alembic head/current checks passed; the migration head remains `0019_rw1_world_memory`.
- Ruff, Mypy, and `git diff --check` passed.

**Integrated recovery correction:**

- `validate_model_update_thread_terminal` now validates a valid `update_thread_recovery_inconsistent` marker before validating receipt history. The marker is sufficient terminal evidence for the inconsistent-recovery failure path; corrupt receipt history must not prevent that already-recorded failure from terminalizing.
- The ordinary terminal path still validates receipt history. The new negative regression proves that a malformed receipt without an inconsistency marker blocks finalization and leaves the Task running.
- Proposal-only recovery is directly exercised by removing the receipt after proposal persistence: recovery fails the Task, records the inconsistency marker, does not reinvoke the provider, and produces no business writes.
- The transient-commit recovery test now invokes recovery twice and proves that the second pass returns no additional completion/failure, the provider is called once, the proposal fingerprint is preserved, and the expected business state remains.

**Additional direct proofs introduced by #163:**

- Context assembly rejects an EvidenceLink whose Signal domain differs from the target Team domain before persisting a Context Event.
- The `update_thread` worker does not invoke `HybridKnowledgeRetriever.retrieve`; its Context Snapshot contains no Team Experience passage fields.
- Model terminal validation rejects an Operator marker, and Operator terminal validation rejects a model marker.
- An accepted model-worker EvidenceLink advances a pre-existing Hypothesis `last_touched_at` to the model commit marker timestamp.
- Generation-cost reservation rejects mismatched operation/Task-type and write-scope combinations for the strategy, distillation, and update-thread operations.
- Strict model parsing rejects representative unsupported proposal shapes and invalid UUID/source references; these are not an exhaustive combinatorial malformed-input matrix.
- The Context identity tampering parameterization now covers receipt and Context Event Task, Team, Thread, attempt, policy, Snapshot reference, and content-hash substitutions in addition to the proposal/receipt Context identity fields.

**Local verification qualification:** The earlier local result of 1,213 tests remains evidence for its earlier exact implementation SHA only. The subsequent PR #165 candidate-tree local verification is recorded below and is not retroactively attributed to #163.

**Boundary retained:** PR #163 introduces no schema/migration or provider change. The hosted run used deterministic fake providers; no live Cloudflare call occurred. Formal RW3.4 Operator acceptance remains pending. The host composition root and production TeamPolicy publisher remain absent and are not made PASS by fixture-based tests.

## RW3.4 consolidated integration branch — exact-head verification — 2026-11-22

**Consolidated PR:** [#152](https://github.com/abtn/Watch-Architecture-Rev2/pull/152), merged to `main` at `77388707c82aa8dbcf4a37d3f44cb14a0b914f60`.

- Integration branch: `rw3-4-integrated-deadline-and-cost`.
- Base: `main` at `c4b55bdf754ac93ce62caad523971fe2809d0ad6`.
- Verified exact head: `20cfc252d21bdecc6153c1d8daa8369e1f331ff2`.
- Scope: combined implementation/proof contributions from component PRs #140, #142, #144, #145, and #146. Those component PRs were subsequently closed without individual merges; their changes are represented by #152.

**Hosted exact-head CI:**

- GitHub Actions CI [run #45014525692](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45014525692) completed successfully on implementation head `20cfc252d21bdecc6153c1d8daa8369e1f331ff2`.
- Final PR-head CI [run #45018330304](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45018330304) completed successfully on `7c7aa3a3c5fc98c4ccfab21900f327b9323ee61d`, the final PR head before merge.
- Fresh PostgreSQL migration and migration-at-head verification, Ruff, Mypy, patch-whitespace validation, and the full test workflow passed.

**Programmer-local Windows verification on the same exact head:**

- Clean clone: `Watch_RW34_Integration_Check`; branch and final HEAD matched the expected integration branch and `20cfc252d21bdecc6153c1d8daa8369e1f331ff2`.
- Runtime: **CPython 3.12.12**. The clean clone's `.venv` was recreated with the locked dependencies; the shell's unrelated active `VIRTUAL_ENV` was ignored by uv.
- Fresh disposable PostgreSQL container `watch_rw34_py312`, bound to localhost port 55468; migration completed and exactly one Alembic head/current revision matched: `0019_rw1_world_memory`.
- Focused tests (`tests/test_generation.py`, `tests/test_task_runtime.py`, `tests/test_update_thread.py`): **155 passed**.
- Ruff: passed.
- Mypy: passed, no issues in 42 source files.
- Full suite: **1,213 passed, 130 warnings in 558.63s**. All 130 warnings are Alembic deprecations for missing `path_separator`; they did not fail the suite.
- Final exact-HEAD and clean-worktree checks passed.
- The disposable PostgreSQL container was stopped and removed; the original process `DATABASE_URL` and `TEST_DATABASE_URL` values were restored.

The earlier PR #146 exact-head verification recorded below remains historical evidence for that earlier commit and is not substituted for these consolidated-branch results. The consolidated branch introduces no schema/migration change; the disposable database reached the existing `0019_rw1_world_memory` head. Verification used deterministic fakes only; no live Cloudflare/provider call was made.

**Boundary retained:** These results establish hosted and Programmer-local verification of the consolidated implementation. PR #152 is merged, but the merge and verification do **not** constitute formal RW3.4 acceptance. Explicit Operator disposition remains pending. Live-provider authorization, RW-4–RW-5, R7-C implementation, persistent-database access, and scored newsroom execution remain separately gated.


## RW3.4 integrated implementation-stack verification — 2026-11-22

**Historical disposition (PR #146 exact head only):** At the time of this earlier verification, the component stack (#140, #142, #144, #145, and #146) was open and in draft status. Those PRs were later closed without individual merges after their contributions were consolidated into #152. The #146 result remains historical evidence for its exact head only. PR #152 remains the integrated deadline/cost implementation baseline; the later corrective recovery and supplemental proof integration is PR #163, documented above. Neither merge nor its CI result constitutes formal RW3.4 acceptance or live-provider authorization.

**Stack and scope at the verified head:**

- PR #140: absolute generation/Task deadline enforcement, including the paired durable UTC and monotonic admission anchors before the daily-quota query.
- PR #142: test-only proof of cumulative generation-cost accounting against the configured three-start/$0.02 Task contract.
- PR #144: receipt-only recovery deadline enforcement and maximum-cost proof.
- PR #145: process-wide DNS resolver concurrency bounded to two active resolver workers, with fail-fast saturation and capacity retained until the resolver actually exits.
- PR #146: classify a provider timeout at or beyond the absolute Task deadline as terminal `update_thread_deadline_exceeded`, while preserving pre-deadline retry behavior.

PR #146's recorded base is `3603c4cdb693f97fc979a892281004b2beb17ea6`; its head `8bf4140bb05624ca86ff699c1e3156315edf682d` is a merge commit containing the timeout-classification change. The current PR #145 head `8bf0f75869d388496ff81715fd80a65262bfff90` is two commits beyond that recorded base. The consolidated branch retains those newer #145 changes (including the deterministic admission-clock correction) and adds #146's two-file timeout-classification diff. The historical #146 PR diff itself is limited to `core/update_thread_worker.py` and `tests/test_update_thread.py`.

**Hosted exact-head CI:**

- GitHub Actions CI [run #1626](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44945154358) completed successfully on exact head `8bf4140bb05624ca86ff699c1e3156315edf682d`.
- The run completed fresh PostgreSQL migration and head verification, Ruff, Mypy, patch-whitespace validation, and the full test step successfully.

**Programmer-local Windows verification on the same exact head:**

- Repository branch: `rw3-4-deadline-timeout-classification-20261121-local-verify`.
- Exact HEAD and remote PR #146 head: `8bf4140bb05624ca86ff699c1e3156315edf682d`; final verification confirmed the expected branch, HEAD, remote head, and clean worktree.
- Fresh disposable PostgreSQL migrated successfully to `0019_rw1_world_memory`.
- Ruff passed; Mypy passed with no issues in 42 source files.
- Focused test selection: **124 passed**.
- Full suite: **1,213 passed, 130 warnings in 450.55s**. The warnings are Alembic `path_separator` deprecations; they did not fail the run.
- The disposable PostgreSQL container was removed and the original process `DATABASE_URL` and `TEST_DATABASE_URL` values were restored. The persistent application database was not used.

**Boundary retained:** No schema/migration change was introduced by this stack; the verified database reached the existing `0019_rw1_world_memory` head. Verification used deterministic fakes; no live Cloudflare/provider invocation was made. Formal RW3.4 Operator acceptance, live-provider authorization, RW-4–RW-5, R7-C implementation, persistent-database access, and scored newsroom execution remain separately gated.

## RW3.3 implementation verification and Operator acceptance — 2026-11-20

**Disposition:** The Operator accepted RW3.3 after the corrective pass, independent review, exact-head local verification, and passing hosted CI. PR [#138](https://github.com/abtn/Watch-Architecture-Rev2/pull/138) was squash-merged to `main` at `8fff9fa9d515b46d446fdf46d076d2504e7f462f` (final PR head `1893dcda27c962d1091cfd29b124f0b8e6e37ed8`). The documentation-inclusive hosted CI run [#1531](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44789724923) passed on that final PR head. RW3.4 integrated closeout remains gated.

### Initial implementation verification

- Initial tested source SHA: `b98ec65cc295cf92451d40b86fcc6265811c52ba`.
- Focused RW3.3/world-memory tests: **79 passed** (`tests/test_update_thread.py`, `tests/test_world_memory.py`).
- Ruff passed on changed Python files; Mypy passed on `core` (**42 source files**); `git diff --check` passed.
- Full suite: **1,162 passed, 130 existing Alembic `path_separator` deprecation warnings**.
- Disposable PostgreSQL reached `0019_rw1_world_memory` for both `alembic current` and `alembic heads`. No migration/schema changes or live provider calls were made; deterministic fakes only.
- A fixture-isolation leak found by the full suite was corrected before the final implementation head was verified.

### Corrective pass and final tested head

- Corrective commit / final tested implementation head: `86f603b019868a3bf49f43ca15a5285292aff7df`.
- Corrected generation-cost overrun terminalization; added a savepoint boundary so permanent model-commit integrity failures cannot commit staged world-memory writes; and required exact built-in integer types for proposal Event `schema_version` and `attempt`.
- Regression tests cover overrun terminalization without business writes, rollback of staged writes before the inconsistency marker, and Boolean substitutions for both integer fields.
- Programmer-local Windows verification passed on this exact head and clean worktree:
  - Disposable PostgreSQL migration/current/head: `0019_rw1_world_memory`.
  - Focused `tests/test_update_thread.py`: **60 passed**.
  - Ruff passed; Mypy passed (**42 source files**).
  - Full suite: **1,166 passed, 130 existing Alembic deprecation warnings**.
  - Disposable container removed; environment variables restored; exact branch/head retained; worktree clean.
- Hosted GitHub Actions run [#1525](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44784779816) passed on the same exact head: fresh PostgreSQL migration/head checks, Ruff, Mypy, patch-whitespace check, and full suite (**1,166 passed, 130 existing Alembic deprecation warnings**).
- Independent review of the corrective head found no remaining blocking correctness issue. The reviewed scope included actor separation, atomic commit/rejection, recovery, TaskRuntime finalization, generation accounting, and the three corrected failure cases.

### Accepted boundary

RW3.3 extracts the shared RW-2 world-memory validation/transaction core behind the Operator/model-worker boundary, adds atomic model proposal commit/rejection markers bound to exact Task/Team/Thread/policy/attempt/charge/proposal/Context provenance, and provides in-session TaskRuntime recovery for receipt-only, proposal-only, marker-present, empty, interrupted, transient, and inconsistent states. Recovery does not reinvoke the provider or duplicate business writes.

No migration or schema change was introduced; the migration head remains `0019_rw1_world_memory`. No live Cloudflare/provider invocation, production host composition, RW3.4 integrated closeout, RW-4/RW-5 implementation, persistent-database access, or scored newsroom execution is authorized by this acceptance.

## RW3.1 final verification and Operator acceptance — 2026-11-20

- PR [#136](https://github.com/abtn/Watch-Architecture-Rev2/pull/136) was accepted by the Operator and squash-merged to `main` at merge commit `6260921b451f99ab07756890045175ba9983c3ad`.
- Exact tested PR head: `b59ecca786bf418456e0e687c3e77d632d1e4118`.
- Hosted GitHub Actions CI run [#1492](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44705109042) completed successfully on that exact tested head.
- Programmer-local Windows verification passed on that exact head: disposable PostgreSQL migration and Alembic current/single-head checks to `0019_rw1_world_memory`; Ruff; Mypy (41 source files); focused R6-B dispatcher tests (**60 passed**); full suite (**1,129 passed, 130 warnings in 439.20s**); final exact branch/HEAD and clean-worktree checks.
- The 130 warnings are existing Alembic deprecations for the missing `path_separator` configuration; they did not fail tests.
- The disposable PostgreSQL container was removed, and the original `DATABASE_URL` and `TEST_DATABASE_URL` values were restored. The persistent `watch` database was not used.
- The R6-B test correction changes assertions to compare exact event-type multisets rather than infer ordering from non-unique wall-clock timestamps; no production behavior or schema changed.
- RW3.1 is formally accepted within its implemented boundary. This does not prove end-to-end host authentication because the production host composition root is absent. It does not authorize live provider calls.
- RW3.2 implementation was authorized on 2026-11-20. Its Context-integrity/provider-boundary tests must use deterministic fakes. The exact Context identity tuple (`context_event_id`, `context_snapshot_ref`, `context_content_hash`) must be validated and preserved. The separate live Cloudflare provider-authorization gate remains closed.

## RW3.1 pre-correction verification baseline — 2026-11-19

- PR: [#136](https://github.com/abtn/Watch-Architecture-Rev2/pull/136), open, Ready for Review, and unmerged.
- Exact pre-correction PR head: `445c059a72a7a39f5139a6e0704d4d4d9c8ced3d`.
- Hosted CI: [run #1472](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44614780775) passed on that exact head.
- Fresh PostgreSQL database migrated successfully; Alembic reported exactly one head and the database revision matched that head.
- Ruff and Mypy (41 source files) passed; `git diff --check` passed.
- Programmer-local Windows verification on the same exact head passed: 14 focused RW3.1 tests; Ruff; Mypy (41 source files); full suite (**1,119 passed**); disposable PostgreSQL migration/single-head checks; container cleanup; and exact restoration of `DATABASE_URL` and `TEST_DATABASE_URL`.
- This is pre-correction baseline evidence only. It does not verify the replay-manifest correction below.

## RW3.1 replay-manifest correction — exact-head verification — 2026-11-20

- PR: [#136](https://github.com/abtn/Watch-Architecture-Rev2/pull/136), branch `rw3-1-task-creation-bounded-context-20261119`.
- Exact verified code/test head: `71948488f9c13e448a4ae046820840b0bec3f448`. The six boolean-substitution cases are persisted with an explicit SQL `UPDATE`; the Event-manifest cases reload the Event in a fresh session and assert the JSON boolean was actually stored before replay validation.
- Hosted exact-commit CI: [run #1482](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44695531258) passed. Its single job completed fresh PostgreSQL migration, Alembic head verification, Ruff, Mypy, patch-whitespace validation, and the test step successfully.
- Programmer-local Windows verification on the same exact head used a fresh disposable `pgvector/pgvector:pg16` database (`watch_rw3_1_check`) on dynamically assigned host port `38466`. `uv run alembic upgrade head`, `uv run alembic heads`, and `uv run alembic current` succeeded; both Alembic outputs identified `0019_rw1_world_memory (head)`.
- Focused regression node: `uv run pytest tests/test_update_thread.py::test_context_replay_rejects_boolean_substitution_for_integer_fields -q` — **6 passed**.
- RW3.1 module: `uv run pytest tests/test_update_thread.py -q` — **20 passed**.
- `uv run ruff check tests/test_update_thread.py` — passed.
- `uv run mypy core` — passed, 41 source files.
- `uv run pytest -q` — **1,125 passed, 130 warnings in 358.27s**. The warnings are existing Alembic deprecations for missing `path_separator` configuration; they did not fail the suite.
- The script removed its disposable PostgreSQL container and confirmed the original `DATABASE_URL` and `TEST_DATABASE_URL` values were restored. It also confirmed the exact branch/head and clean worktree before reporting success.
- These results supersede the pre-correction 1,119-pass baseline for the corrected code. They do not establish end-to-end host authentication: the production host composition root is not present. RW3.1 remains subject to independent review and explicit Operator acceptance; RW3.2–RW3.4 and live provider invocation remain separately gated.

- **Independent review correction implemented; verification pending:** code commit `c428cd85d46706d10fce597c4893648ab3675503` now requires exact built-in `int` types for JSONB `max_tool_calls` and `deadline_seconds` before comparing the complete budget with `TASK_BUDGET`. Test commit `ab0d94ddbe467315255b3341f6d645eaf783c3b6` adds four persisted-JSONB regression cases; follow-up style commit `2c17cf4ba665177b05ac3aeacf2c41f2acb3c619` keeps imports Ruff/isort-compatible: boolean and float substitutions for both integer fields. Each case updates the Task row explicitly, reloads it in a fresh session, confirms the stored Python type, and expects `update_thread_task_shape_invalid`. Focused tests, full suite, static checks, and disposable-PostgreSQL verification for this correction are not yet claimed; run them against the final documentation-inclusive PR head before acceptance.


- **R6-B dispatcher test-ordering correction — verification pending:** the local full-suite run on exact PR head `3d3fab4cc09a33894df7d632a82a811fada6088f` completed with **1,128 passed and one failed**: `tests/test_r6b_dispatcher.py::test_retryable_fetch_failure_returns_task_to_pending`. The failing assertion inferred event order from `Event.created_at` plus event type, although `created_at` is a wall-clock value and not a unique/monotonic sequence key. Test-only commit `39866071a34f49a139c6dcbb7d14e570aa1c3be5` replaces all five sequence-shaped event assertions in that module with exact event-type multiset assertions. No production code or schema changed. Focused R6-B tests, the full suite, static checks, disposable-PostgreSQL verification, and hosted CI on the corrected final head remain pending; the earlier full-suite failure is not recorded as a pass.


## Database safety

- Every database-backed test run requires an explicit `TEST_DATABASE_URL` pointing to a disposable PostgreSQL database.
- The test fixture does not fall back to `DATABASE_URL` and has no hard-coded connection to the developer's `watch` database.
- The test fixture rejects SQLite and rejects a database named exactly `watch`, even when supplied through `TEST_DATABASE_URL`.
- It is acceptable for `DATABASE_URL` to keep pointing at the persistent application database while `TEST_DATABASE_URL` points at the disposable test database; tests use only `TEST_DATABASE_URL`.
- Use a disposable database/volume for migration and concurrency verification.
- Never target a persistent `watch` database to make a test pass.
- Do not run destructive cleanup such as `docker compose down -v` as generic test cleanup.
- If the database cannot be started or a dependency is missing, report the environmental blocker separately from a code defect.

Before running database-backed tests, configure the test URL explicitly. For example, after starting a disposable PostgreSQL instance:

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://watch:watch@127.0.0.1:55463/watch_test"
uv run pytest -q
```

The example URL is illustrative; it does not create the database. Use the actual port and database name of the disposable instance. The fixture fails with a clear configuration error when `TEST_DATABASE_URL` is missing or unsafe.

## What to test by boundary

| Area | Minimum proof appropriate to the change |
|---|---|
| Kernel/commit path | Valid write commits atomically with its Task-attributed Event; invalid proposal leaves no forbidden partial state; hashes/ownership/scope are checked. |
| Idempotency/retry | Replay does not duplicate durable effects or success Events beyond the contract. |
| Concurrency | Competing transitions/claims cannot both win a single-state transition or exceed a shared serialized bound. Run against PostgreSQL where DB locking semantics are part of the behavior. |
| Objective lifecycle | Legal transitions succeed, illegal transitions fail, Event/provenance is preserved, and concurrent/conflicting transitions are rejected. |
| StateAssessment | Identical authoritative inputs yield identical normalized data/basis hash; assessment does not write authoritative state. |
| Strategy | Schema, identity, ownership, supported capability, policy/budget, prerequisite targets, cycles, replay, and historical reconstruction are tested. Tests must not claim to judge strategic wisdom. |
| Plan / R5-A | Accepted Strategy structure and provenance are preserved; Plan, Action mappings, initial Tasks, and required Events commit atomically; mapping cardinality, idempotency, immutability, and prerequisite admission hold. Reconstruct from durable records after restart; missing/corrupt/inconsistent records fail clearly without fabrication or silent repair. Test failure rollback as well as success. |
| TeamPolicy daily Task-start quota (R5-A) | Use durable `task_started` Events as the accounting source. Test below-limit success; final available unit under concurrent admission; exhausted rejection without a start Event, Task transition, or attempt increment; successful retries count again; UTC day-boundary behavior; absent/unlimited and zero quota; invalid type/range values (including booleans, floats, and strings); PlanService/TaskRuntime validation consistency; rollback on failed operations. This is Task-count enforcement, not monetary/token-cost accounting. Keep ADR-0027's status unchanged unless separately accepted. |
| Plan lifecycle / R5-B | Test `active → completed` and `active → stopped`; stale/illegal transitions; terminal-state protection; completion preconditions from durable Task status and successful outcome Events; valid/invalid stop reasons; required same-Objective successor on supersession; same-Task replay and conflicting reuse; concurrent transitions; atomic Event/state rollback; restart reconstruction. Verify PostgreSQL locking and migration behavior on a disposable database. |

## R5-B verification

The R5-B lifecycle operation is `PlanService.transition` (`core/plans.py`), with durable state in the `plans` table as changed by migration `0007_plan_lifecycle` and coverage in `tests/test_plan_lifecycle.py`.

Tested against disposable PostgreSQL:

- **Legal transitions and durability.** `active → completed` and `active → stopped` persist the lifecycle state and one attributable success Event (`plan_completed` / `plan_stopped`) in one transaction; the Plan and its Action/Task mapping remain reconstructable afterwards.
- **Completion preconditions.** Completion is rejected when a linked Task is not `done` (`plan_tasks_not_done`), when an Action lacks exactly one linked Task (`plan_actions_incomplete`), and when a linked Task has no durable successful ingestion outcome Event (`completion_evidence_missing`). A `done` status alone is rejected.
- **Stop reasons and supersession.** Missing and invalid stop reasons are rejected; a successor reference is rejected for non-superseded stops, for an unknown Plan, for a Plan of another Objective, for the Plan itself, and for a successor that is not active; an accepted supersession records the successor reference.
- **Terminal-state protection.** A terminal Plan rejects reopening from another Task, both with a stale expected status and with its own terminal status as the expectation.
- **Idempotency and conflicting reuse.** A matching same-Task retry replays the recorded Event and adds no second Event; a conflicting request on the same Task is rejected with `task_outcome_conflict`.
- **Stale and concurrent transitions.** A wrong expected status is rejected; two concurrent transitions on one Plan produce exactly one winner and one rejection.
- **Rollback.** An injected failure while writing the success Event leaves the Plan status, stop reason, and successor reference unchanged, with no success Event committed and no partial state.
- **Lifecycle reconstruction.** Reconstruction after restart reports the persisted lifecycle state; a missing lifecycle Event, a tampered lifecycle Event, and a contradictory supersession reference fail clearly rather than being repaired or accepted.
- **Database-level protection.** Invalid status, stop reason, and lifecycle combinations, and a supersession without a successor, are rejected by database constraints; updates to immutable Plan intent (budget, completion condition, proposal hash) are rejected by the scoped intent trigger.
- **Migration paths.** Verified on disposable databases: fresh installation to `0007_plan_lifecycle`, upgrade from the previous head, a `0007 → 0006 → 0007` round trip with an identical schema, and a refused downgrade while a non-active Plan exists.

### Post-fix verification — 2026-10-24

After strengthening lifecycle Event-payload validation and validating history before same-Task replay (commit `1012aaa`):

- `uv run pytest tests/test_plan_lifecycle.py -q` — **36 passed**.
- `uv run pytest tests/test_plans.py tests/test_task_runtime.py tests/test_strategy.py -q` — **147 passed**.
- `uv run pytest -q` — **258 passed**, with `TEST_DATABASE_URL` set to the disposable `watch_r5b_fresh` database.
- `uv run ruff check core/plans.py tests/test_plan_lifecycle.py` — passed.
- `uv run mypy core` — passed, 11 source files.
- `git diff --check` — passed.

The four additional parameterized tampering cases cover `stopped_reason`, `operation`, `expected_status`, and `target_status`; another test verifies that a same-Task retry rejects a tampered lifecycle Event instead of replaying it. The follow-up changed no schema or migration, so the migration-path results above are the earlier R5-B verification and were not rerun in this post-fix pass. The persistent `watch` database was not used.

### Database constraint follow-up — verified on disposable PostgreSQL (2026-10-24)

Review of migration `0007_plan_lifecycle` found that `ck_plans_lifecycle_state` did not require `successor_plan_id IS NULL` for stopped Plans with reason `abandoned` or `invalidated`. Correction commit `95a1e8e` adds migration `0008_plan_lifecycle_state` and two parameterized regression cases for the invalid combinations.

Programmer-reported verification on the corrective branch at `c99858f`:

- Database initially at `0007_plan_lifecycle`; `uv run alembic upgrade head` succeeded and `uv run alembic current` reported `0008_plan_lifecycle_state (head)`.
- `uv run pytest tests/test_plan_lifecycle.py -q` — **38 passed**.
- `uv run pytest tests/test_plans.py tests/test_task_runtime.py tests/test_strategy.py -q` — **147 passed**.
- `uv run pytest -q` — **260 passed**.
- `uv run ruff check .` — passed.
- `uv run mypy core` — passed, 11 source files.
- `git diff --check` — clean.

Both `DATABASE_URL` and `TEST_DATABASE_URL` targeted the disposable `watch_r5b_fresh` database, not the persistent `watch` database. This follow-up verified upgrade from `0007` to `0008`. After synchronizing the documentation commits, the programmer also successfully downgraded to `0007_plan_lifecycle` and upgraded back to `0008_plan_lifecycle_state` on the same disposable database. A fresh full-chain installation through `0008` was not rerun, and schema equivalence after the round trip was not separately compared. The results are programmer-reported local verification, not an independent rerun from this documentation update.

**Unresolved dependency, distinct from the tested behavior above.** No component in the current codebase moves a Task to `done`; `docs/architecture.md` §4 assigns the `running → done` transition to the worker/execution path, which this repository does not implement. The completion-precondition tests therefore exercise durable Task/Event state prepared for the test. Preparing that state is not a delivered capability, and these tests do not demonstrate an end-to-end executable Plan completion. `PLAN.md` records this dependency and its effect on the R5 gate.

## R5-A failure-oriented verification

In addition to success-path tests, assert that reconstruction and failed operations do not create or preserve a falsely valid state. Cover missing required Plan Actions, Tasks, mappings, provenance, or Events; inconsistent Action/Task references; and altered identity/hash data where those records are part of the contract. Invalid durable state must fail explicitly rather than be fabricated, silently repaired, or accepted.

For atomic operations, inject or simulate failures at meaningful persistence boundaries and verify that no partial Plan, Action mapping, Task transition, quota consumption, or required Event remains committed. Run concurrency and locking behavior against disposable PostgreSQL, not a substitute database whose locking semantics differ from production.


## R6-E Step 3 — Task-attributed generation cost

Run the following focused tests on the disposable PostgreSQL test database.
Concurrency and injected Event-write rollback are PostgreSQL behavior tests and
must not be substituted with SQLite.

```bash
uv run pytest tests/test_generation.py tests/test_generation_cost.py tests/test_strategy_proposer.py tests/test_state_assessment.py -q
uv run ruff check core tests migrations
uv run mypy core
uv run alembic upgrade head
uv run alembic current
uv run pytest -q
git diff --check
```

The new migration is `0011_task_generation_cost`; verify that
`0011_task_generation_cost (head)` is the single migration head before the
full suite. Set both `DATABASE_URL` and `TEST_DATABASE_URL` explicitly to the
same disposable database before executing database-backed checks. Never allow
the test fixture's local fallback to target the persistent `watch` database.

The focused tests must demonstrate reservation commit before the provider call,
Task-wide cost ceiling enforcement, exactly one reservation under concurrent
same-attempt calls, reconciliation from the pinned price card, unknown usage
retaining the full maximum, usage overrun preventing Strategy acceptance,
retries charging against previous attempts, Strategy disposition provenance,
and rollback/recovery when the reconciliation Event write fails. The real
Cloudflare API smoke is separate from this deterministic test suite and is not
required for CI.

## R6-F planned verification

R6-F is divided into four checkpoints. Each requires focused tests, applicable full-suite/static checks, and disposable-PostgreSQL verification for migrations, transaction atomicity, constraints, locking, and replay. The detailed acceptance matrix is in [the R6-F implementation plan](development/historical-r6-f-implementation-plan.md).

| Checkpoint | Required proof |
|---|---|
| 1 — Evaluation and canonical learning foundation | Fresh migration from the preceding head with one Alembic head; Evaluation lifecycle; Team/Outcome/Signal/Snapshot/hash/quote validation; multi-record evidence representation; Task scope and TaskRuntime result fencing; rollback and database constraints. |
| 2 — ExperienceDistiller and LearningChange proposal | Deterministic evidence pack/hash; fake-provider valid/invalid/malformed/error cases; one-case Practice and distinct-Task cross-case threshold; contrary evidence and uncertainty preservation; stale/cross-Team reference rejection; reservation-before-call and unknown/overrun cost behavior; proposal replay. |
| 3 — Operator approval and canonical commit | Trusted Operator identity; create-only approve/reject; stale-evidence and concurrent-decision rejection; atomic rollback; exact replay and crash recovery; no revise/retire production path; proof TeamPolicy cannot be changed. |
| 4 — Team Experience projection and retrieval | Migration to one head at `0013_team_experience_projection`; TeamPolicy schema v1/v2 and pinned review-date assignment; positive non-boolean interval validation with no default; UTC arithmetic/exact due boundary; NULL/due exclusion; deterministic `review_knowledge` Task completion/replay with atomic status/Event/Outcome; separate Team Experience projection and publication-state constraints; `stale` on provider/index failure, atomic chunks+`published`, `ineligible` for NULL/due; failure leaves canonical rows unchanged; rebuild/retry/idempotency; canonical rechecks at indexing/retrieval/Context; dual-core FTS/vector RRF and combined eight-passage/8,000-character limit; Context v2 provenance and v1 replay; later-Task reuse.

Use deterministic fake providers in CI. ADR-0031 selects a provider for R6-E only; separate R6-F provider/model approval is required before any production distillation request. Never use the persistent `watch` database for these checks.

## Automated CI

`.github/workflows/ci.yml` runs the verification chain on every push to `main` and `r6a-step1-schema-outcome` and on every pull request. It provisions a disposable `pgvector/pgvector:pg16` service container, installs the locked dependency set with `uv sync --locked`, applies `alembic upgrade head` to a fresh database, asserts exactly one migration head and that the database is at that head, then runs `ruff check core tests migrations`, `mypy core`, and `pytest -q`.

CI is a repeatable check, not milestone evidence by itself. A green CI run proves only the named commands in that environment; it does not close a milestone or replace the disposable-database verification required by a phase gate. The workflow targets its own service container and never the persistent `watch` database.

## Invariant and architecture tests

Maintain tests for the invariants relevant to the slice, including the proposal/commit authority boundary, immutable Snapshots/evidence, commit-time revalidation, Task write scope, and idempotency. Use `docs/invariants.md` for the normative invariant list and `docs/tasks.md` for the exact scope of each Task type.

## Reporting evidence

For each check state:

- command/environment used;
- pass/fail and salient failure;
- whether it was focused or full-suite;
- any checks skipped and why;
- whether verification is freshly run or only recorded in an existing document.

Do not describe disposable database setup as an independent milestone exit criterion unless the milestone explicitly says it is one.



## R6-F Checkpoint 2 — ExperienceDistiller and proposed LearningChange

Checkpoint 2 reuses migration head `0012_learning_foundation`; it adds no migration. The new focused tests exercise the evidence-pack and proposal path through a deterministic injected provider. Do not configure Cloudflare or another live provider for these tests: ADR-0031 authorizes Cloudflare for R6-E only, and a separate R6-F provider decision remains required.

Run:

```bash
uv run alembic upgrade head
uv run alembic heads
uv run pytest tests/test_experience_distiller.py tests/test_generation_cost.py tests/test_evaluations.py
uv run ruff check core tests migrations
uv run mypy core
uv run pytest -q
git diff --check c8e7317^1...c8e7317
```

Use a fresh disposable PostgreSQL database even though this checkpoint has no new migration. Confirm the single head remains `0012_learning_foundation`. The Checkpoint 2 tests cover deterministic and bounded canonical evidence packs; terminal source Task/Outcome and Evaluation provenance; one-case Practice versus distinct-Task multi-case abstraction; supporting/challenging/mention stance retention; stale/mutated evidence both before and during a provider call; supporting/challenging/mention stance classification; cross-Team/missing references; reservation-before-provider, provider failure/model mismatch, invalid output, unknown/overrun costs, replay after finalization, concurrent duplicate calls, and typed TaskRuntime completion. Verify that a proposed LearningChange is the only Team Experience-domain write: no KnowledgeItem, TeamPolicy, or retrieval projection is created.

The disposable PostgreSQL test procedure must bind both `DATABASE_URL` and `TEST_DATABASE_URL` to the disposable instance, restore both variables afterward, and stop only the container it created. Never run these checks against the persistent `watch` database. Report actual command output; hosted CI does not replace the operator-local check.

## R6-F Checkpoint 3 — Host-invoked Operator adapter and canonical learning commit

Checkpoint 3 implements a thin in-repository adapter invoked in-process by a host application. The host authenticates and authorizes the Operator; Watch adds no deployed API/CLI or authentication subsystem. Fake principals/authorizers test the in-process contract, not production authentication.

**Scope:** accept/reject only genuine create-operation LearningChanges emitted by the authorized Checkpoint 2 ExperienceDistiller. The adapter accepts a typed issuer/subject principal plus exact Team/action grants, creates/replays one pending approval Task and request Event from a host idempotency UUID, and composes ordinary TaskRuntime admission, LearningCommitService decision, and TaskRuntime finalization. The decision service revalidates the canonical proposal, source Outcomes/Evaluations/EvidenceLinks/Snapshots, same-Team ownership, pinned TeamPolicy version, actor and current attempt. Acceptance atomically creates one active KnowledgeItem v1 and records the complete committed state and Task/operator attribution. Rejection records a non-empty reason and attribution without creating a KnowledgeItem. TaskRuntime writes the terminal Outcome/Snapshot/Event and owns all lifecycle transitions. No schema migration was introduced.

**D12 competing-request behavior:** different idempotency keys may create separate approval Tasks while a LearningChange is proposed, but the LearningChange row lock allows only one canonical decision to win. An admitted losing Task must not remain running: the adapter records one TaskRuntime terminal failure with reason learning_change_already_decided and returns a typed conflict. If the process stops before that failure is finalized, the existing 60-second recovery reconstructs the same attempt-fenced failure before retry/exhaustion. A same-request replay returns the same conflict and does not add another Outcome or KnowledgeItem. This remains inside the one existing TaskRuntime; no dispatcher, scheduler, or schema change is added.

**Hosted verification on the review follow-up head b9f1baf5362cd899ccc96ceecef99484bd52b2d2:** CI run 41593590306 passed fresh PostgreSQL migrations and exactly one Alembic head at 0012_learning_foundation, Ruff, mypy (27 source files), and 579 full-suite tests. Focused additions in tests/test_experience_distiller.py exercise both direct losing-request finalization and interrupted-recovery finalization/replay.

**Final operator-local verification:** the merged C3 head `891bea490099a7478ef3538645f8924615187500` passed fresh disposable PostgreSQL migration/head checks, 85 focused tests across `test_operator_application.py`, `test_experience_distiller.py`, and `test_task_runtime.py`, Ruff, mypy (27 source files), 579 full-suite tests, and `git diff --check`. The worktree was clean, the disposable container was removed, and database environment variables were restored. The earlier C4 run on `8333d69` predates C3 integration and does not verify the combined C3+C4 branch.

The tests are located in the files that actually exist:
- tests/test_operator_application.py: typed principal validation, Team/action authorization, request Task/Event creation, same-key replay/conflict, corrupt request Event rejection, duplicate same-key concurrency, approval-only no-deadline admission, malformed Task shape, and request fingerprint/identity tampering.
- tests/test_experience_distiller.py: real create-proposal acceptance/rejection, exact decision replay, evidence/actor/policy tampering, atomic rollback, synchronous adapter completion, crash before/after decision commit, stale attempt fencing, and distinct-key competing approval Tasks (direct conflict and interrupted recovery).
- tests/test_task_runtime.py: ordinary Task admission and lifecycle regressions, including generic deadline/quota behavior.

Focused test command:
    uv run pytest tests/test_operator_application.py tests/test_experience_distiller.py tests/test_task_runtime.py -q

For full verification use a fresh disposable PostgreSQL instance, bind both DATABASE_URL and TEST_DATABASE_URL to it, then run uv sync --locked, uv run alembic upgrade head, confirm one head/current at 0012_learning_foundation, the focused tests above, uv run ruff check core tests migrations, uv run mypy core, uv run pytest -q, and git diff --check origin/main...HEAD. Restore both database environment variables and remove only the container created by the check. Never use the persistent watch database; no live generation provider is called.

**C3 closure:** PR #31 is merged to `main` at `99f8b6bbd76521eaac47761dcf432ebb3c0d28e3`. Final operator-local disposable-PostgreSQL verification passed 85 focused tests, 579 full-suite tests, Ruff, mypy (27 source files), fresh migration to the single head `0012_learning_foundation`, and `git diff --check`. D10 remains resolved: C3 is create-only; revise/retire proposal production and commitment are deferred to separately authorized lifecycle work. D7's review-date semantics are implemented in C4, not written through the C3 approval scope.

## R6-F Checkpoint 4 — Team Experience projection and later-Task retrieval

Checkpoint 4 was separately authorized on 2026-11-02. It implements the resolved D7 contract and publishes only eligible accepted canonical Team Experience through a separate regenerable projection.

**Implementation boundaries**
- Migration `0013_team_experience_projection` adds TeamPolicy rules-schema version support plus separate `team_experience_chunks` and `team_experience_index_state` tables. The Signal-only `knowledge_chunks.signal_id` projection remains unchanged.
- Canonical acceptance reads optional `review.knowledge_item_interval_days` from the approval Task's pinned TeamPolicy version. The interval must be a positive non-boolean integer; there is no default. `review_after` is calculated from canonical `committed_at` in UTC. Missing configuration yields NULL, which is ineligible for Team Experience retrieval.
- `TeamExperienceIndexer` verifies the accepted create LearningChange, approval Task, canonical decision Event and terminal Outcome, committed KnowledgeItem state, current version, active status, and future review date. It rechecks canonical state after embedding before atomically publishing chunks and `published` state. Failures preserve canonical acceptance, mark publication `stale`, and keep chunks undiscoverable. NULL/due items become `ineligible`; `rebuild_all()` retries stale rows idempotently.
- `HybridKnowledgeRetriever` reuses the existing BGE-M3 embedding interface, PostgreSQL full-text search, pgvector, and reciprocal-rank fusion across Domain Knowledge and Team Experience. It applies one combined limit of eight passages and 8,000 Unicode characters.
- Context v2 records per-core provenance, KnowledgeItem version/hash, LearningChange identity, chunk details, and embedding identity. Existing same-Task Context v1 snapshots replay immutably; a later Task performs fresh retrieval.
- `TaskRuntime.complete_knowledge_review(task_id)` runs an already-enqueued ordinary `review_knowledge` Task through existing admission/finalization. Due item transitions, Task-attributed Event, terminal Outcome/Snapshot, and Task completion are atomic and replayable. No new scheduler, dispatcher, or Task runtime was introduced.

**Prior hosted verification (before C3 reconciliation):** [run 41589798190](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41589798190) passed on code head `3682f7e270ca65820e064d68c6e0bef5c390c5da` with 588 tests. **Fresh hosted verification after reconciliation:** [run 41598895890](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41598895890) passed on exact combined head `923268b0efda16d2c87e1b53aba2acb1990680ad`: fresh PostgreSQL migration to one `0013_team_experience_projection` head, Ruff, mypy (27 source files), and **590 tests**.

**Local verification gate:** rerun on the reconciled PR #32 head, using a fresh disposable pgvector PostgreSQL database with both `DATABASE_URL` and `TEST_DATABASE_URL` bound to it. Run `uv sync --locked`, `uv run alembic upgrade head`, confirm exactly one head/current at `0013_team_experience_projection`, then:

```bash
uv run pytest tests/test_team_experience.py tests/test_context_assembly.py tests/test_knowledge_index.py tests/test_experience_distiller.py tests/test_operator_application.py tests/test_task_runtime.py -q
uv run ruff check core tests migrations
uv run mypy core
uv run pytest -q
git diff --check origin/main...HEAD
```

Restore both database environment variables and remove only the disposable container. Never use persistent `watch`; no live generation provider is called.

**Merge and operator-local verification record (2026-11-03):** PR #32 merged C4 to `main` at `c8e7317da6144a15725231e499b07f1c110c4c22`. The combined C3+C4 local run was executed on PR #33 head `7bd7c5df95e56ee6658f6817d71eededf6f784c5`, before PR #33 merged. It used the isolated pgvector PostgreSQL container `watch-r6f-local-20261103`, database `watch_r6f_check`, host port `55464`; the script removed that temporary container and ran its `finally`-block environment restoration commands. The tested PR head and PR #33 merge commit `de1af38d67a7e79d71110bdda7155244717fbf73` have the identical Git tree SHA `5bca55cddea91d6d76b5c3581bfaa3645e03bb82`. After the merge, local `main` was fast-forwarded to `de1af38`, verified equal to `origin/main`, and confirmed clean. Therefore the local results apply to the exact source tree now on `main`; no separate test execution after switching to `main` is claimed.

- `uv sync --locked`: passed.
- `uv run alembic upgrade head`: passed; `alembic heads` and `alembic current` both identified the single expected revision `0013_team_experience_projection`.
- Focused C3/C4 command (the six files listed in the local verification procedure above): **118 passed** in 17.95 seconds.
- `uv run ruff check core tests migrations`: passed.
- `uv run mypy core`: passed, no issues in 27 source files.
- `uv run pytest -q`: **594 passed** in 67.11 seconds.
- `git diff --check origin/main...HEAD`: passed on the tested feature branch.
- Final local synchronization: `main` and `origin/main` both at `de1af38d67a7e79d71110bdda7155244717fbf73`; working tree clean.

**C4 local verification disposition:** PASS for the exact merged source tree. The operator-local run happened immediately before merge rather than after the merge commit; tree identity was explicitly verified, and the subsequent fast-forward synchronization confirmed the local `main` snapshot. Do not describe this as a post-merge test rerun. R6-G was separately authorized, verified and formally closed after explicit Operator approval and merge of PR #35 on 2026-11-04.

## R6-F Checkpoint 1 — Evaluation and canonical learning schema

Checkpoint 1 adds `0012_learning_foundation`, Evaluation/EvidenceLink persistence and services, and canonical KnowledgeItem/LearningChange schema foundations. It also adds typed Evaluation terminal result categories to the existing TaskRuntime.

Run the focused checks first:

```bash
uv run alembic upgrade head
uv run alembic heads
uv run pytest tests/test_evaluations.py
uv run ruff check core/evaluations.py core/models.py core/task_runtime.py tests/test_evaluations.py migrations/versions/0012_learning_foundation.py
uv run mypy core
uv run pytest -q
git diff --check
```

Use a fresh disposable PostgreSQL database. Confirm one Alembic head and a successful upgrade from `0011_task_generation_cost`; never use the persistent `watch` database. The Evaluation tests cover same-Team Outcome references, domain-scoped Signal references, exact Snapshot/hash/quote validation, evaluator identity/revision, proposal idempotency, recorded/rejected dispositions, Task write scope, and TaskRuntime terminal finalization. This checkpoint deliberately does not implement ExperienceDistiller, LearningChange proposal/approval writes, KnowledgeItem commits, or Team Experience indexing.
## R6-G implementation, verification and formal closeout (2026-11-04; COMPLETE)

**Implementation status: COMPLETE and formally closed 2026-11-04.** The bounded implementation on `r6g-implementation-20261103` was verified, the ten-proof review passed, and the Operator explicitly approved the exit gate. PR #35 merged to `main` at `56745b613b5b77a21a514b4e261d3450f90c0df1`. The implementation code head was `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`; subsequent PR commits were documentation-only.

### Three-step resolution

1. **Evaluator source — implemented.** Use deterministic code-defined rules for `ingest_source` terminal Outcomes only. Validate terminal result category, current attempt, Task status, terminal Event payload, ingestion business Event, and canonical same-Team/domain Signal/Snapshot identity/hash. Map valid `success_signal_created` and `success_no_change` to `worked`; map a consistent `terminal_failure` to `failed`. Reject inconsistent, stale, cross-Team, corrupt or unsupported evidence without creating an Evaluation. The conclusion is execution-contract conformance only, not source truth or Objective success. Persist the fixed rule identity/revision. No human/model Evaluation producer is included.
2. **Integrated fixture/service sequence — implemented.** `tests/test_r6g_vertical_slice.py` builds one Team/Objective and three Plan-materialized ingestion cases (new Signal, legitimate no-change, terminal failure), baseline Domain Knowledge indexed by deterministic fake embeddings, real hybrid Context retrieval, fake StrategyProposer, StrategyService, PlanService and TaskDispatcher. TaskRuntime creates each evaluator Task and immutable request Event atomically with source terminalization; the pure D9 evaluator proposes, EvaluationService records, and TaskRuntime finalizes or recovers the Evaluation Task. ExperienceDistiller includes the failed Task in a versioned v2 evidence pack as contrary evidence while preserving canonical EvidenceLink stance and historical v1 reconstruction. The fixture continues through separate one-case rejection and three-case Operator acceptance, canonical Team Experience indexing, and later-Task retrieval. The implementation retains one TaskRuntime, a narrow ingestion-only TaskDispatcher, and no production R6-G provider.
3. **Acceptance mapping — implemented tests; technical review and Operator exit approval complete.** The focused R6-G test modules now exist: `tests/test_rule_evaluator.py`, `tests/test_evaluation_tasks.py`, `tests/test_r6g_distillation.py`, and `tests/test_r6g_vertical_slice.py`; Strategy, Plan and ExperienceDistiller suites also contain R6-G coverage. See the table below for the ten proofs and the component/integrated test boundaries.

### Ten acceptance criteria mapped to tests

| # | Acceptance proof | Existing component coverage | R6-G proof location / acceptance check |
|---:|---|---|---|
| 1 | Configured HTTPS fixture ingestion; no arbitrary URL; source allowlist. | `tests/test_r6b_dispatcher.py` | `test_r6g_vertical_slice.py` dispatches only PlanAction-configured sources; R6-B dispatcher tests retain unsafe/unconfigured source and restricted-fetch rejection coverage. |
| 2 | Authorized Domain Knowledge retrieval, Team/domain/status/hash filtering, hybrid retrieval and global context bound. | `tests/test_knowledge_index.py`, `tests/test_context_assembly.py`, `tests/test_team_experience.py` | The integrated fixture uses the real dual-core retriever; component suites prove Team/domain/status/hash filtering and the eight-passage/8,000-character Context bound. |
| 3 | Immutable content-addressed Context Snapshot and Task-attributed manifest. | `tests/test_context_assembly.py` | Integrated Strategy consumes the actual assembled Context; component tests prove exact Snapshot/Event replay and reject changed/tampered Context provenance. |
| 4 | Fake StrategyProposer → StrategyService validation → immutable Plan and ordinary Tasks; rejected proposal creates no Plan. | `tests/test_strategy_proposer.py`, `tests/test_plans.py`, `tests/test_strategy.py` | The integrated fixture materializes from accepted Strategy provenance; the StrategyProposer suite separately proves rejected Strategy Task finalization and absence of a Plan. |
| 5 | One TaskRuntime, bounded fetch, retries/exhaustion, crash recovery, read-only Plan execution assessment and no duplicate ingestion/Outcome/Event. | `tests/test_r6b_dispatcher.py`, `tests/test_execution_assessment.py`, `tests/test_task_lifecycle_retry.py`, `tests/test_task_lifecycle_recovery.py`, `tests/test_task_runtime.py` | Integrated three-case fixture proves mixed Plan assessment; R6-B/lifecycle suites cover restricted fetch, retry/exhaustion, crash replay and one terminal record. |
| 6 | Deterministic Evaluations from immutable Outcomes, with recorded evaluator identity/revision and exact evidence provenance. | `tests/test_evaluations.py` | `test_rule_evaluator.py` covers all three D9 results, deterministic drafts, terminal-Event mismatch, cross-domain Signal and contradictory business-event rejection; `test_evaluation_tasks.py` covers immutable request binding, rollback, concurrency and recovery. |
| 7 | At least two independently evaluated Task Outcomes plus a contrasting case; deterministic evidence basis/hash; preserve contrary evidence. | `tests/test_experience_distiller.py` | `test_r6g_distillation.py` proves two successful cases plus one terminal failure remain three distinct v2 cases, with failure reason/case-relative contrary stance and unchanged canonical EvidenceLink stance; replay is order-independent. |
| 8 | Rejection creates no usable KnowledgeItem; acceptance commits one canonical create-only version. | `tests/test_experience_distiller.py`, `tests/test_operator_application.py` | Integrated fixture rejects a distinct one-case proposal and accepts the independent three-case create proposal through the Operator adapter; component tests prove atomic attribution and commit/replay behavior. |
| 9 | Current eligible Team Experience is published and retrieved by a later Task without transcript carry-over; stale rows excluded/rebuilt. | `tests/test_team_experience.py`, `tests/test_context_assembly.py` | Integrated fixture indexes the accepted canonical item and retrieves its current version/provenance in a different later Task; Team Experience component tests cover stale, due, NULL-dated, cross-Team and unpublished exclusion/rebuild. |
| 10 | Provider, transaction, projection, recovery and replay failures preserve canonical atomicity. | `tests/test_generation_cost.py`, `tests/test_experience_distiller.py`, `tests/test_operator_application.py`, `tests/test_team_experience.py`, `tests/test_task_runtime.py` | R6-G enqueue tests prove rollback on request creation failure, concurrent duplicate finalization and one request; component suites cover provider/commit failure, projection staleness/rebuild, committed-record recovery and terminal replay. |


### Technical acceptance review — 2026-11-04

**Review disposition: 10/10 PASS — supported by implementation and test evidence.**

This is a code/test review of implementation commit `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`, followed by explicit Operator approval of the R6 exit gate on 2026-11-04. Review checked the integrated fixture, mapped component tests and relevant failure/recovery/replay paths.

| # | Review disposition | Evidence reviewed |
|---:|---|---|
| 1 | **PASS** | The integrated fixture dispatches only PlanAction-configured sources. Dispatcher tests reject missing/unconfigured sources before admission and verify the configured URL is passed to the fetcher. RestrictedFetcher tests cover HTTPS/canonical URL validation, DNS/private/loopback/metadata screening, redirects, HTTP status, media type, content encoding and size limits. |
| 2 | **PASS** | Domain Knowledge tests cover current source allowlist, Team/domain scope, Snapshot/hash and tampered chunk rejection, semantic/vector retrieval and eight-passage/8,000-character limits. Context assembly rechecks retrieved material against current policy. Team Experience filters are covered separately in item 9. |
| 3 | **PASS** | Context tests verify content-addressed immutable Snapshot plus Task-attributed manifest Event, exact replay, changed-context conflict, current-policy revocation and bounds. The integrated Strategy consumes the assembled Context. |
| 4 | **PASS** | StrategyProposer routes proposals through StrategyService. Rejected proposals produce a durable rejection and no Plan; accepted proposals materialize immutable Plan Actions and ordinary Tasks. TaskRuntime typed completion, replay and interrupted recovery are tested. |
| 5 | **PASS** | The integrated fixture uses one TaskRuntime and the narrow configured-source TaskDispatcher, then rebuilds a deterministic read-only Plan assessment across two successful cases and one terminal failure. R6-B/lifecycle component tests cover retry/exhaustion, crash recovery, attempt fencing and no duplicate Signal, ingestion Event or Outcome. |
| 6 | **PASS** | The D9 evaluator is deterministic and bound to exact configured-source request, current attempt, terminal Outcome, Events, business Event and canonical Signal/Snapshot hashes. Tests cover all three mappings, tampering, cross-domain evidence, contradictory business Events, atomic enqueue rollback, concurrent duplicate finalization, committed-Evaluation recovery, Evaluation evidence revalidation and terminal replay. |
| 7 | **PASS** | The R6-G distillation test builds two distinct successful source cases plus one terminal-failure case; the evidence-basis hash is order-independent; each v2 basis case is marked; failed evidence becomes case-relative contrary evidence without changing canonical EvidenceLink stance. Omitting contrary evidence is rejected. |
| 8 | **PASS** | The integrated fixture rejects a one-case proposal and proves it creates no KnowledgeItem, then accepts a separate three-case create proposal. Component tests verify trusted Operator identity/grant, create-only preconditions, atomic LearningChange/KnowledgeItem/Event commit, replay and rollback when the decision Event fails. |
| 9 | **PASS** | Team Experience tests verify eligible canonical publication, idempotent indexing, stale publication exclusion and rebuild after provider failure, due/NULL/review-status exclusion, tamper/canonical-change invalidation, and retrieval by a separate later Task through immutable Context. The integrated fixture verifies the same path with the accepted KnowledgeItem and provenance. |
| 10 | **PASS** | Failure evidence spans evaluator-request transaction rollback and concurrent replay, provider/cost failure, LearningChange decision-Event rollback, publication staleness/rebuild, typed TaskRuntime recovery for Evaluation/Strategy/Plan/Operator results, and terminal/request/projection replay. |

**Qualifications and non-blocking observations**

- The integrated fixture deliberately uses deterministic fake fetch, Strategy, distillation and embedding providers; it does not make live outbound network or real model-provider calls. The actual RestrictedFetcher URL/DNS/HTTP safety components and hybrid retrieval behavior are tested in component suites. This is an offline deterministic qualification, not live-provider qualification.
- “Worked” means configured-source execution-contract consistency only. It does not establish source truth, causal impact or Objective achievement. The failed case is preserved as contrary operational evidence, not treated as scientific proof of a causal counterexample.
- One test docstring in `tests/test_r6b_dispatcher.py::test_dispatcher_uses_the_configured_source_not_a_caller_supplied_url` says a `RestrictedFetcher` is bound, while the test currently injects `FakeFetcher`. The assertion still checks that the configured PlanAction URL is the one passed to the fetcher; URL/DNS/HTTP safety is covered by separate tests. This is a test-description inconsistency, not an implementation or acceptance blocker.
- No uncovered blocking gap was found against the ten documented criteria.

**Review disposition: ACCEPTED.** All ten criteria are supported by the code and tests; no blocking gap was found. The Operator explicitly approved the R6 exit gate on 2026-11-04, and PR #35 is merged. R6-G is formally closed.

### New test boundaries and execution rules

- `tests/test_rule_evaluator.py` tests all three D9 mappings, deterministic drafts and fail-closed terminal-event mismatch, cross-domain Signal and contradictory-business-event checks; it makes no model or network call.
- `tests/test_evaluation_tasks.py` tests atomic source-terminal enqueue, rollback on evaluator-request creation failure, concurrent duplicate terminal finalization producing one Outcome/request, exact request Task/Event shape, tamper rejection and committed-Evaluation recovery.
- `tests/test_experience_distiller.py` covers failed-source provenance, claim-relative contrary evidence, per-case v2 version markers, legacy unmarked-v1 reconstruction, and rejection when contrary evidence is omitted.
- `tests/test_r6g_vertical_slice.py` covers the integrated Objective Context → Strategy → Plan → three source Outcomes/Evaluations → distillation → Operator rejection/acceptance → Team Experience projection → later-Task retrieval path.
- Use fake Strategy and distillation generation providers, synthetic R6-E/R6-F test cost cards, deterministic test embeddings, and a deterministic restricted fetcher. No production R6-G evaluator provider or production R6-F distillation provider is approved or needed.
- Hosted CI on exact implementation head `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3` passed run [41782439302](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41782439302): fresh PostgreSQL migration and single-head validation, Ruff, Mypy, and **614 tests in 44.93s**. The earlier 610-test CI run is superseded by this final-head result.

**Programmer-local verification — 2026-11-04 (operator-reported on the exact implementation head).** On branch `r6g-implementation-20261103`, commit `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`, the working tree was clean before and after verification.

- Environment: Python 3.12.12; `uv sync --locked` passed.
- Disposable PostgreSQL: container `watch-r6g-local-20261104-b`, image `pgvector/pgvector:pg16`, database `watch_r6g_check`, host binding `127.0.0.1:55466`. The database was confirmed fresh before migration (`0` user tables; no `alembic_version`). Both `DATABASE_URL` and `TEST_DATABASE_URL` targeted this database during the run and were restored afterwards. The container and its anonymous volume were removed after success; the persistent `watch` database was not targeted.
- `uv run alembic upgrade head` passed. `uv run alembic heads` and `uv run alembic current` both reported the single revision `0013_team_experience_projection (head)`.
- Focused R6-G suite (rule evaluator, evaluator Tasks, R6-G distillation/vertical slice, ExperienceDistiller, StrategyProposer and Plans): **134 passed in 32.23s**.
- `uv run ruff check core tests migrations` passed.
- `uv run mypy core` passed (29 source files).
- `uv run pytest -q` (full suite): **614 passed in 74.48s**.
- `git diff --check` passed; disposable container cleanup succeeded; final `git status --short --branch` was clean and `HEAD` remained `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`.

This is operator-reported local evidence, recorded distinctly from hosted CI. It verifies implementation commit `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`; the technical review and Operator approval are recorded above. The final PR-head CI run after documentation-only updates is [41788001379](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41788001379). PR #35 merged at `56745b613b5b77a21a514b4e261d3450f90c0df1`.
- Existing component tests do not satisfy integrated R6-G acceptance by themselves. The integrated and mapped component proofs were reviewed together before the Operator approved closure.

**Exit boundary: CLOSED — 2026-11-04.** Exact-head hosted and operator-local verification passed, the ten-proof technical review found no blocker, the Operator approved the exit gate, and PR #35 merged to `main`. The fake-provider/offline qualification and all scope non-goals remain part of the accepted record.

## R7-A — Evidence lineage and knowledge-quality assessment (COMPLETE — PR #39 merged 2026-11-04)

R7-A adds migration 0014_knowledge_quality, deterministic case-lineage classification, immutable KnowledgeQualityAssessment, narrow TaskRuntime-managed assess_knowledge_quality, and the assessment-bound guard on accepted KnowledgeItem creates.

Focused coverage: `tests/test_knowledge_quality.py` validates lineage/rubric; `tests/test_experience_distiller.py` validates enqueue, binding and recovery; `tests/test_operator_application.py` validates trusted adapter binding; `tests/test_r6g_vertical_slice.py` verifies integrated assessment-before-acceptance.

### Hosted exact-head verification

PR #39 tested head `47ffa532dacbc10b146ac7b0768302761a2a0b1b`. Hosted CI [41844600681](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41844600681) passed fresh disposable PostgreSQL migration to the single `0014_knowledge_quality` head, Ruff, Mypy, full suite and container cleanup.

### Operator-local exact-tree verification

The committed `scripts/test-disposable-postgres.ps1` ran on the same PR-head tree, identical to merge commit `75122a7b34c15e2445b81a2a719020667b55bf06`:

- Fresh disposable pgvector/pg16 container; both DATABASE_URL and TEST_DATABASE_URL targeted the same temporary database.
- Fresh migration passed; `alembic heads` reported the single `0014_knowledge_quality` head.
- Ruff passed; Mypy had no issues in 31 source files.
- Full suite: **631 passed in 79.22s**.
- Script restored both database environment variables and removed its disposable container.

No production evaluator provider was wired or selected; tests used deterministic fakes and no live model calls occurred. R7-A is complete and merged. R7-B is in documentation preparation only and is not authorized; R7-C citations/retrieval/downstream use remain unauthorized.


## R7-B B0 — design-freeze and documentation validation record (2026-11-05)

The Operator accepted all five B0 decisions, the R7-B D1 typed-assessment extension, and the D5 reciprocal-successor/publication-gate amendment on 2026-11-05. The accepted contracts are recorded in ADR-0032 and `docs/development/r7-b-implementation-plan.md`; the decision index, PLAN status, R7 entry gate, Task matrix, invariant, CHANGE_MAP, CONTEXT, and README are aligned by the B0 documentation integration.

**Accepted design checks:** confidence is part of semantic content identity; confidence-only revise is content-changing and clears validation; existing canonical evidence may support revalidation only while temporally relevant and source-valid; the trusted host identity remains bound in the approval-request fingerprint and decision record; the exact snapshot/content domain separators are frozen; and the complete D5 candidate, abandonment, edge-case, visibility, and graph-lock contracts are accepted. Snapshot-first history reconstruction remains conditional on B1 proof; any failure requires a separate Operator decision on the smallest append-only history record.

**Scope and verification boundary:** this record concerns documentation and architecture acceptance only. No source files, migrations, tests, Task registrations, provider configuration, active write scopes, or runtime behavior are changed by B0. No code test suite, database migration, or local disposable-PostgreSQL run is claimed by this documentation-only checkpoint. B0 closeout requires the documentation-only PR to pass its checks and merge. B1 remains unauthorized pending separate written Operator implementation authorization.


## R7-B B1 — final integrity corrections and exact-head verification (2026-11-06)

The Operator separately authorized B1 on 2026-11-05 and accepted the B1 phase on 2026-11-06. During final review, two integrity findings were corrected without expanding B1 scope.

**Final review corrections**

- The `0015_r7b_history` migration now requires every legacy create root to have exactly `version = 1`, `status = active`, and JSON `last_validated_at = null`. Regression tests use well-typed but semantically invalid values and prove rejection occurs before backfill. A valid companion KnowledgeItem is present in each malformed fixture; failed migration leaves the Alembic revision, pointer column state, all KnowledgeItem rows, and all stored LearningChange snapshots unchanged.
- Live supersession validation now requires a predecessor with a reciprocal `superseded_by_id` link to be `retired`. Tests reject reciprocal links from `active` and `needs_review` predecessors, accept a `retired` predecessor, and preserve pending-candidate behavior when the predecessor has no reciprocal link.

**Operator-local exact-head verification (reported 2026-11-06).** The committed code tree was tested on branch `r7b-b1-snapshot-history-proof` at `ca498ecd43207e72082332c803a74eb30173d41c`:

- A disposable `pgvector/pgvector:pg16` container was started as `watch-r7b-b1-local-0efc20cd9f`, with database `watch_r7b_b1_disposable` on temporary host port `26114`. Both `DATABASE_URL` and `TEST_DATABASE_URL` targeted this disposable database.
- `uv run alembic upgrade head` passed. `alembic heads` and `alembic current` both reported the single `0015_r7b_history (head)` revision.
- `uv run pytest tests/test_r7b_history_migration.py -q`: **33 passed in 17.36s**.
- `uv run ruff check core tests migrations` passed.
- `uv run mypy core` passed with no issues in 32 source files.
- `uv run pytest -q` (full suite): **690 passed in 105.00s**.
- `git diff --check 64d5fb19be541d80b3cb8941ce3359d4b69565c1...HEAD` passed. The final branch/worktree check was clean; the runner noted only the intentionally excluded local `sync-and-test-r7b-b1.ps1` script. It removed its disposable container. The persistent `watch` database was not targeted.

**Hosted-CI verification of the reviewed implementation tree:** PR head `08abdf17c65864fba832678230d1eddfa884ea04` passed hosted CI [run 42244835481](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42244835481) on 2026-11-06 (run 449). The workflow checked out that exact commit, applied migrations to a fresh PostgreSQL database and verified the single Alembic head; Ruff passed; Mypy found no issues in 32 source files; the full suite passed with **690 tests, 65 warnings in 46.89s**; and disposable PostgreSQL container cleanup passed. The warnings are Alembic's existing `path_separator` configuration deprecations. Git compare confirms that the nine commits between locally verified code head `ca498ecd43207e72082332c803a74eb30173d41c` and tested head `08abdf17c65864fba832678230d1eddfa884ea04` changed documentation only; no application code, migration, or test code changed after local verification. The later B1 status-closeout commits change documentation only; the latest PR-head workflow result is available from [PR #43](https://github.com/abtn/Watch-Architecture-Rev2/pull/43).

**Disposition:** both final-review findings are corrected. The corrected code tree passed operator-local exact-code-head verification, and the final B1 PR head passed hosted CI run [42246346103](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42246346103): 690 tests, fresh PostgreSQL migration/single-head checks, Ruff, Mypy, and cleanup all passed. Final technical review found no blocking B1 issue and zero unresolved inline review threads; the recorded technical review was COMMENTED, not an approval. PR #43 was subsequently merged and closed on 2026-11-06 at merge commit `d1a8b88fd930207142304fc9b0b7274de5de4992`. B1 is complete. B2 implementation was separately authorized by the Operator on 2026-11-06; Step 1 hosted verification is recorded below. B3–B6 and R7-C remain unauthorized.

## R7-B B2 Step 1 — v2 semantic content hash (2026-11-06; merged 2026-11-07)

The Operator separately authorized B2 implementation on 2026-11-06. Step 0 preflight/inventory and the accepted `legacy-opaque` compatibility amendment are recorded in ADR-0032 and the R7-B implementation plan. Step 1 implementation is submitted in draft PR [#45](https://github.com/abtn/Watch-Architecture-Rev2/pull/45), based on B1 merge commit `d1a8b88fd930207142304fc9b0b7274de5de4992`.

**Implemented scope (exact PR head `cd2426e64d86f32916be28f639ada19574f8607e`):**
- Adds the explicit `watch.r7b.knowledge-content.v2` content-hash scheme in `core/learning_history.py`.
- Hashes exactly the 14 accepted semantic fields using canonical JSON, fixed-point confidence normalization, UTF-8 domain-separator framing, one NUL byte, and SHA-256.
- Leaves identity, Team, lifecycle state, versions, review dates, pointers, and supersession links outside the semantic content hash.
- Routes the existing Team Experience hash helper through the v2 implementation.
- Adds focused regression tests for the fixed digest vector, all semantic fields, excluded identity/lifecycle fields, array ordering, confidence-only changes and normalization, canonical object-key ordering, invalid confidence, and the Team Experience entry point.
- The PR changes only `core/learning_history.py`, `core/knowledge_index.py`, and `tests/test_knowledge_content_hash.py`. It does not include the legacy projection migration, model changes, projection pins, retrieval changes, Context v3, or approval-path changes.

**Hosted exact-head verification:** CI [run 42286427354](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42286427354) checked out the exact PR head above and passed:
- Fresh PostgreSQL migration and verification of the single Alembic head.
- Ruff.
- Mypy: no issues in 32 source files.
- Full suite: **732 passed, 65 warnings in 48.36s**.
- Disposable PostgreSQL container cleanup.

The warnings are the existing Alembic `path_separator` configuration deprecations. CI did not target the persistent `watch` database. Operator-local exact-head verification was subsequently reported on 2026-11-07 for commit `cd2426e64d86f32916be28f639ada19574f8607e`: 42 focused tests passed; Ruff passed; Mypy passed across 32 source files. PR #45 was merged to `main` at `18595356a3da93b47a8701c7e94fe7dbde098d55`. Step 1 is complete; Step 2 may proceed.



## R7-B B2 Step 2 — projection provenance pins (ACCEPTED AND MERGED — PR #46)

The Operator authorized B2 implementation on 2026-11-06. Step 1 was merged through PR #45 at `18595356a3da93b47a8701c7e94fe7dbde098d55` after hosted and Operator-local exact-head verification. Step 2 implementation was in PR [#46](https://github.com/abtn/Watch-Architecture-Rev2/pull/46), branch `r7b-b2-step2-projection-provenance`, verified implementation head `906ec3cf31510375343c2cc8e3cd03ef9fa74af5`; the PR's documentation closeout head was `fbe52fd971641121a20b64995f5b4f19cc6e3f54`.

The Step 2 change adds current-pointer and content-hash-scheme pins to Team Experience chunks and index-state rows; classifies historical projections as `legacy-opaque` with NULL current pointers; marks existing index-state rows stale; preserves existing projection hashes and embedding data; and adds same-Team foreign keys and scheme/pointer constraints. New indexer publications write the v2 scheme and current pointer.

The first hosted run failed before application tests because revision ID `0016_team_experience_history_pins` exceeded Alembic's 32-character `alembic_version.version_num` column. The identifier was shortened to `0016_team_exp_history_pins`. A subsequent run passed migration but found Ruff import/line-length issues; those were corrected before the verified implementation head.

**Hosted verification:** `906ec3cf31510375343c2cc8e3cd03ef9fa74af5` passed [CI run 42347539252](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42347539252): fresh PostgreSQL migration and single-head checks, Ruff, Mypy across 32 source files, 735 tests (74 warnings), and disposable-container cleanup.

**Operator-local verification:** Operator-local exact-head verification passed on `906ec3cf31510375343c2cc8e3cd03ef9fa74af5`: focused tests 18 passed, Ruff passed, and Mypy passed across 32 source files. A separate fresh disposable PostgreSQL run applied migrations to exactly one head (`0016_team_exp_history_pins`) and ran the full suite alone: **735 passed, 0 failed** in 89.17s (74 existing Alembic `path_separator` deprecation warnings). The container used a dynamically assigned localhost port and was removed by the script. A prior local full-suite attempt had 10 failures; none reproduced in the clean full-suite-only run. The cause of that earlier discrepancy was not established, and no source changes were made in response.

**Earlier local discrepancy:** A previous local full-suite attempt reported 725 passed and 10 failed. The ten failures did not reproduce in the separate fresh-database full-suite-only run above. Their cause was not established; no source changes were made in response. The successful clean run is the evidence used for this verification record.

**Acceptance and merge:** The Operator explicitly accepted Step 2 on 2026-11-07. PR #46 merged to `main` at `669d2e8140036ea4db07cbc44b33f6baa2e2608d`. Hosted CI on the final documentation closeout head passed [run 42350516648](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42350516648). Step 2 is accepted and closed. B2 Step 3 may proceed; B3–B6 and R7-C remain unauthorized.

## R7-B B2 Step 3 — current-pointer canonicality (ACCEPTED AND MERGED — PR #48; 738 TESTS PASSED LOCALLY AND HOSTED)

Step 2 was accepted and merged through PR #46 at `669d2e8140036ea4db07cbc44b33f6baa2e2608d`. Step 3 was explicitly accepted and merged through PR [#48](https://github.com/abtn/Watch-Architecture-Rev2/pull/48) at merge commit `1ba9f38ec2fa0b7c4a748181bce4096d8f65b356` (PR head `fcb9f4bd9b56b2353299828a7db39619a4650604`).

The canonicality reader now resolves `KnowledgeItem.current_learning_change_id`, validates create-root versus later-transition target semantics, and delegates full accepted-chain, snapshot, approval-task, pinned-policy, decision-event, committed-timestamp, and D7 overlay verification to B1's `reconstruct_knowledge_item_history`. Indexer, retriever, Context validation, and due-review readers load the current LearningChange pointer. Actual lifecycle commits remain create-only; no migration or schema change is introduced.

Synthetic accepted-revision tests cover:
- The current pointer resolving to a non-origin `revise` transition while the origin create is rejected as the current change.
- Indexing and retrieval of a valid reconstructed non-origin current change.
- Context assembly using a revised item while preserving the origin pointer in the existing manifest format.
- Due-review processing and D7 reconstruction when the current pointer is a non-origin transition.

**Hosted exact-head verification:** PR head `67cac9d7a4ec6b395fcc3a1d8465d8c400abde8a` passed [CI run 42351625886](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42351625886): fresh PostgreSQL migration and single-head checks, Ruff, Mypy (32 source files), **737 tests passed** (74 warnings), and disposable-container cleanup. An earlier CI attempt exposed a synthetic-fixture flush-order error; the fixture now persists the LearningChange before moving the KnowledgeItem pointer, and the final expanded run passed.

**Prior Operator-local exact-head verification (2026-11-07; before the final-review correction):** the Operator verified the then-current PR implementation head `326be859d36d82c042fe5b183e16a9168f7b3e4b`. Branch/HEAD/clean-worktree preflight passed; `uv sync --locked`, Ruff (`uv run ruff check core tests migrations`), and Mypy (`uv run mypy core`, 32 source files) passed. On a fresh disposable PostgreSQL container, Alembic upgraded to `0016_team_exp_history_pins`, exactly one migration head was present and the database revision matched it. Focused `tests/test_team_experience.py`: **17 passed** in 3.56s. The separate fresh-database full suite: **737 passed, 0 failed** in 114.89s. Both disposable containers were removed and the original process `DATABASE_URL` / `TEST_DATABASE_URL` values were restored. The 74 warnings are the existing Alembic `path_separator` deprecation warnings; they did not fail the run. No persistent `watch` database was targeted. This local verification predates the final-review correction below; it does not establish local verification of the corrected PR head.

**Final-review correction and corrected-head hosted verification (2026-11-07):** final review found that retrieval and Context validation did not enforce Step 2's current-pointer and content-hash-scheme pins consistently. The correction now:
- Requires the current LearningChange pointer on the KnowledgeItem, TeamExperienceChunk, and TeamExperienceIndexState to agree in the retrieval candidate SQL and verifier.
- Requires the chunk and index-state content-hash schemes to agree and equal `KNOWLEDGE_CONTENT_HASH_SCHEME`.
- Independently checks both pins in Context passage validation.
- Adds a synthetic accepted-revalidation regression: a due-review event is followed by accepted `revalidate`, with unchanged semantic content and item version but a new current pointer. Retrieval and Context reject the old publication; a rebuilt publication becomes retrievable.

The corrected code/test head `673de5f74e734e3a9fa6059b3f4333e93a055a99` passed hosted CI [run 42382712672](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42382712672): fresh PostgreSQL migration and single-head checks, Ruff, Mypy (32 source files), **738 tests passed** (74 warnings), and disposable-container cleanup. This is hosted evidence for the corrected head; Operator-local exact-head re-verification remains pending.

**Acceptance and verification disposition (2026-11-07):** the Operator accepted Step 3 and authorized merge. PR #48 merged to `main` at `1ba9f38ec2fa0b7c4a748181bce4096d8f65b356`. Corrected-head hosted CI run [42383223932](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42383223932) passed. Operator-local exact-head verification on `fcb9f4bd9b56b2353299828a7db39619a4650604` passed Ruff, Mypy (32 source files), migration/single-head checks at `0016_team_exp_history_pins`, and the full suite (**738 passed, 74 Alembic deprecation warnings**). The environment was restored and the disposable PostgreSQL container was removed. No persistent `watch` database was targeted. Step 3 is accepted and closed; actual lifecycle commits remain create-only.

**Boundaries:** no live revise/revalidate/supersede/retire commit path; Step 4 publication changes, Step 5 retrieval rollout, Step 6 Context manifest v3, and Step 7 approval refactor remain unimplemented. B3–B6 and R7-C remain unauthorized.


## R7-B B2 Step 4 — requirement gap analysis on merged main (Sequences 2–3; 2026-11-07)

**Exact baseline:** merged `main` at `1ba9f38ec2fa0b7c4a748181bce4096d8f65b356` (PR #48 merge). The inspection was read-only and covered `core/knowledge_index.py`, `tests/test_team_experience.py`, `migrations/versions/0016_team_experience_history_pins.py`, and `tests/test_team_experience_projection_migration.py`. No local test execution, source/test edit, migration, provider call, database operation, or persistent-state access occurred in this investigation.

### Requirement-by-requirement disposition

| Step 4 requirement | Code evidence on baseline | Existing test evidence | Gap / disposition |
|---|---|---|---|
| 1. Bind exact current LearningChange ID and v2 content-hash scheme to every chunk and index-state row; check them in `_projection_matches` and final publication. | `index_knowledge_item` constructs chunks with both pins. `_upsert_index_state` writes both pins. `_projection_matches` requires the current pointer and v2 scheme on state and every chunk. Final publication re-locks the KnowledgeItem, validates its current LearningChange chain, and checks version/hash/origin/current pointer before inserting rows constructed from the same source state. | `test_separate_team_experience_projection_is_idempotent_and_retrievable` checks chunk and index-state pins. `test_revalidation_pointer_only_transition_invalidates_old_projection` proves a pointer-only change invalidates old projection rows until republished. | **Satisfied.** No Step 4 implementation change identified. |
| 2. Recheck item ID/Team, current pointer, version/hash, scheme, status, D7 eligibility, canonical history, and embedding-space identity immediately before publication. | The final transaction selects the item by ID with `FOR UPDATE`; `_accepted_learning_change_is_canonical` validates the accepted current pointer and reconstructed history; `_review_date_is_eligible` enforces active status and a future timezone-aware UTC `review_after`; `_upsert_index_state` rechecks Team, version, origin/current pointers and semantic hash and writes the v2 scheme. But provider-space identity is checked only after embedding and before row construction/final transaction. There is no provider-space revalidation at the final publication boundary. | Canonicality/current-pointer and D7 tests cover canonical state and eligibility. No deterministic test changes the provider's current space after the post-embedding check but before publication. | **One confirmed narrow implementation gap:** final provider-space revalidation. The observed window can publish a projection marked `published` for a provider space that changed after the earlier check. Retrieval still requires query/chunk/state space identity to match; no cross-space retrieval was demonstrated. |
| 3. Mark a required refresh stale before the provider call; atomically publish replacement chunks and matching index state after checks. | `_record_index_state(status="stale")` commits before `embed()`. The final transaction deletes old chunks, inserts replacement chunks, and upserts the matching `published` index-state record in one transaction. Retrieval requires `st.status = 'published'`. | `test_failed_publication_records_staleness_and_rebuilds` proves provider failure leaves the old chunks undiscoverable and a later rebuild succeeds. | **Satisfied.** No Step 4 implementation change identified. |
| 4. Make `rebuild_all` discover `legacy-opaque`/stale rows for ordinary republish. | `rebuild_all()` unions item IDs from active eligible KnowledgeItems, existing `TeamExperienceChunk` rows, and `TeamExperienceIndexState` rows. Migrated legacy rows remain discoverable through the projection tables and are routed through `index_knowledge_item`. | `test_0016_preserves_legacy_projection_bytes_and_marks_them_opaque_and_stale` proves legacy rows are preserved, marked opaque, and index state marked stale. `test_failed_publication_records_staleness_and_rebuilds` proves ordinary stale-row rebuild. Neither directly rebuilds a migrated `legacy-opaque` row. | **Implementation present; direct regression coverage missing.** Add a migration-to-`rebuild_all` integration regression; no new discovery algorithm is indicated. |

### Existing test inventory relevant to Step 4

- `test_separate_team_experience_projection_is_idempotent_and_retrievable`: successful publication, idempotency, and current-pointer/hash-scheme pins on chunks and index state.
- `test_failed_publication_records_staleness_and_rebuilds`: stale-before-embedding failure behavior, retrieval exclusion, and successful retry/rebuild.
- `test_revalidation_pointer_only_transition_invalidates_old_projection`: old projection rejection when only the current LearningChange pointer changes, followed by successful republish.
- `test_unconfigured_review_date_is_not_indexed` and `test_review_expired_knowledge_is_not_indexed`: D7 eligibility exclusions.
- `test_0016_preserves_legacy_projection_bytes_and_marks_them_opaque_and_stale`: migration preserves old projection values, marks index state stale, and sets `legacy-opaque`/NULL-pointer pins.
- `test_0016_accepts_v2_pins_and_rejects_invalid_scheme_and_cross_team_pointer`: supported scheme and same-Team pointer constraints.
- `test_0016_failed_migration_rolls_back_schema_and_existing_rows`: failed migration rollback.

### Bounded Step 4 implementation/test delta

1. Add a deterministic provider-space interleaving regression: provider reports space A after embedding validation, changes to B before the final publication boundary, and the indexer must not publish the A batch as current. Preserve stale/fail-closed state and prove a subsequent B retry can publish normally.
2. Add a direct migration-to-rebuild regression: start with a migrated `legacy-opaque`/stale projection, invoke `rebuild_all()`, and prove normal indexing republishes v2 pins and makes the item retrievable.
3. Preserve all already-satisfied Step 4 behavior. Do not add a provider lock, new migration, provider abstraction, state machine, or broad retrieval changes without separate evidence.
4. Keep lifecycle commits create-only. Steps 5–7, B3–B6, and R7-C are outside this work.

**Sequence 3 disposition:** requirement-by-requirement gap analysis is complete. **Sequence 4 has not started**; this record authorizes no source edit by itself. Sequence 1 documentation closeout is being synchronized with this finding. No Step 4 tests were run during this read-only analysis.


## R7-B B2 Step 4 — publication-boundary hardening (ACCEPTED AND MERGED — PR #50)

PR [#50](https://github.com/abtn/Watch-Architecture-Rev2/pull/50) merged to `main` at `96447318484d539ffa240745b9adc95b8b510871`; final PR head was `6b15a55478c2ec6b0e933201aa5f250adb38b449`. The implementation rechecks provider embedding-space identity at the final publication boundary, fails closed on provider-space change/error without publishing replacement chunks or incrementing the attempt count a second time, and adds a direct rebuild regression for the post-0016 legacy-opaque/stale projection state.

- Hosted CI passed on the exact PR head: [run 42389377578](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42389377578).
- Hosted CI passed on the merge commit: [run 42389752995](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42389752995).
- Operator-local exact merged-head verification on `96447318484d539ffa240745b9adc95b8b510871` passed: fresh disposable PostgreSQL migration to the single head `0016_team_exp_history_pins`, Ruff, Mypy (32 source files), **740 tests passed, 74 warnings**, `git diff --check`, environment restoration, and disposable-container cleanup. The persistent `watch` database was not targeted.
- Coverage qualification: the rebuild regression simulates the post-migration legacy-opaque/stale state and then calls `rebuild_all()`; it does not run Alembic migration and rebuild in one integrated fixture. Migration marking/preservation is tested separately.

## R7-B B2 Step 5 — reciprocal supersession retrieval gates (ACCEPTED AND MERGED — PR #52)

PR [#52](https://github.com/abtn/Watch-Architecture-Rev2/pull/52) merged to `main` at `bc0d71e20fbe3ed01ef13493099a80367d8a5a42`; exact PR head `a9f72979c4da8b5c02705ca812760ed4386a40ba`. The retriever excludes predecessors with a committed successor and validates a candidate's reciprocal predecessor relationship against canonical supersession history within the retriever's consistent snapshot. Existing D7 eligibility remains enforced. Regression cases cover pending candidate visibility, predecessor review/due/retired states, and canonical reciprocal supersession. No schema or migration change was introduced.

- Hosted CI passed on the exact PR head: [run 42462369436](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42462369436), including migration/single-head checks, Ruff, Mypy, full pytest suite, and cleanup.
- Operator-local exact-head verification was skipped at the Operator's direction. No local test count is claimed.

## R7-B B2 Step 6 — Context manifest v3 (ACCEPTED AND MERGED — PR #53)

PR [#53](https://github.com/abtn/Watch-Architecture-Rev2/pull/53) merged to `main` at `70ee2217aa7dc20e32b263a597af9b1b37261e29`; exact PR head `f0efbbb79f827fd48b9862262adccba15eabd2e9`. New Context manifests record the current LearningChange ID and content-hash scheme. Final Context validation independently checks canonical history and reciprocal supersession visibility. Historical manifest v1/v2 replay remains immutable and byte-exact; the outer Task Context schema remains v2.

- Hosted CI passed on the exact PR head: [run 42464991372](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42464991372), including migration/single-head checks, Ruff, Mypy, full pytest suite, and cleanup.
- Operator-local exact-head verification was skipped at the Operator's direction. No local test count is claimed.

## R7-B B2 Step 7 — approval-validation refactoring (ACCEPTED AND MERGED — PR #55)

**Implementation and verification passed; PR [#55](https://github.com/abtn/Watch-Architecture-Rev2/pull/55) merged to `main` at `47aad564ac0496f4ff984bc4d937355922d36c77` (2026-11-08).** A dependency-light `core.operator_approval` module owns pure request-envelope, identity, decision/rejection shape, assessment-pin, idempotency-hash shape, and fingerprint validation. `OperatorApplicationAdapter`, TaskRuntime, and `LearningCommitService` reuse these contracts while retaining independent database-owned eligibility, assessment, commit, finalization, and recovery checks. The only eligible LearningChange remains `knowledge_item/create/NULL target`; `revise`, `revalidate`, `supersede`, and `retire` remain rejected.

- **Hosted CI:** passed on exact implementation PR head `534a7fad6b6cb3cfa3fd7381bcdb0d8ecdb1b8e2`: [run 42468214569](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42468214569). Fresh PostgreSQL migration reached the single `0016_team_exp_history_pins` head; Ruff passed; Mypy passed across 33 source files; full suite: **793 passed, 74 warnings**; CI container cleanup passed.
- **Operator-local exact-head verification:** passed on the same implementation head `534a7fad6b6cb3cfa3fd7381bcdb0d8ecdb1b8e2`. The existing `scripts/test-disposable-postgres.ps1` runner created a disposable PostgreSQL container, applied migrations, confirmed the single Alembic head `0016_team_exp_history_pins`, passed Ruff and Mypy (33 source files), and ran the full suite: **793 passed, 74 warnings in 132.82s**. The runner removed its disposable container. Final Git status was clean on `r7b-b2-step7-approval-validation`, tracking `origin/r7b-b2-step7-approval-validation`. The warnings were Alembic `path_separator` deprecation warnings (65 from `test_r7b_history_migration.py`, 9 from `test_team_experience_projection_migration.py`). The persistent `watch` database was not targeted.
- No Task registration, write-scope, schema, migration, runtime, provider, or authentication changes were introduced. Step 8 integrated fixtures are now accepted and merged; Step 9 formal B2 verification remains open. B3–B6 and R7-C remain unauthorized.

## R7-B B2 Step 8 — integrated regression fixtures (ACCEPTED AND MERGED — PRs #56 and #57)

**Closeout (2026-11-08):** PR #56 (inspection/documentation checkpoint) merged at `58d88bafdf33e8ce1af2f5a7ba9af11bfd84cb32`; PR #57 (integrated fixtures) merged at `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31`. PR #57 exact head `114a6311534cd116190e3c2f4143fdfb1a2c979b` passed hosted CI run [42478536427](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42478536427): fresh PostgreSQL migration/single-head, Ruff, Mypy, and **806 passed, 77 warnings**. Operator-local verification on the same code head has not yet been recorded; it is required by Step 9.

- Accepted create → canonical LearningChange/current pointer → v2 hash → Team Experience projection → retrieval → Context manifest v3.
- Real Alembic `0016` migration → legacy-opaque/stale projection blocked from retrieval → application `rebuild_all()` → republished v2/current-pointer pins → retrieval restored.
- Failed publication → stale/undiscoverable projection → successful rebuild → repeated rebuild is unchanged without another embedding publication.
- Canonicality/tampering matrix: current pointer, Team, target, status, committed snapshot, hash scheme, stale state, and chunk hash; rejected data remains absent from retrieval and Context. Cross-Team projection mutation is separately rejected by the database composite constraint.
- Offset-aware D7 boundary: eligible immediately before the boundary and ineligible at the exact boundary.
- Context v1/v2 replay remains byte-exact without reassembly or KnowledgeItem hash recalculation.
- Existing D5 visibility cases and Step 7's create-only approval matrix remain intact; no production code or authority expansion was introduced.

**Boundary:** Step 8 is complete and merged. The active approval allowlist remains exactly `create`; B3–B6 and R7-C remain unauthorized.

## R7-B B2 Step 9 — exact-head verification and formal B2 exit (EVIDENCE RECORDED — 2026-11-08)

Step 9 verification was executed against the merged implementation code head. This record distinguishes checks actually performed from prescribed checks not separately evidenced. It does **not** record formal B2 acceptance.

**Exact implementation code head:** `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31` (PR #57 merge commit). PR #57's exact head was `114a6311534cd116190e3c2f4143fdfb1a2c979b`; its hosted CI passed in [run 42478536427](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42478536427). The exact merged code head was then independently verified in hosted CI [run 42479112563](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42479112563) and locally. The hosted run's `postgres, static checks, tests` job completed successfully with fresh migration/single-head, Ruff, Mypy, and 806 tests (77 warnings).

**Operator-local exact-code-head verification (2026-11-08):** passed on `main` at the exact merged implementation commit `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31`, matching `origin/main`. Preflight confirmed the repository root, clean worktree, and unchanged HEAD. `uv sync --locked` passed. A fresh disposable PostgreSQL container `watch-b2-step9-clean-d8f56de433` used database `watch_b2_step9_clean` and dynamically assigned loopback port `10891`. The complete Alembic chain passed from an empty database; current revision was `0016_team_exp_history_pins` with exactly one head. Ruff passed; Mypy passed across 33 source files; the full suite ran once, without a preceding focused-test run: **806 passed, 77 warnings in 136.25s**. The warnings were recorded in `tests/test_r7b_history_migration.py` (65) and `tests/test_team_experience_projection_migration.py` (12), including the Alembic `path_separator` deprecation warning. Final HEAD was unchanged and the worktree remained clean. The exact disposable container was subsequently confirmed absent. Environment restoration assignments executed; original values were not printed as part of cleanup evidence. The persistent `watch` database and host port `5432` were not targeted.

**Hosted exact-code-head verification:** workflow run [42479112563](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42479112563) passed on the same merged implementation commit `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31`. Its `postgres, static checks, tests` job completed successfully: fresh PostgreSQL migration/single-head proof, Ruff, Mypy, and **806 tests passed, 77 warnings**. This is the hosted result that matches the Operator-local code SHA. The earlier PR-head run [42478536427](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42478536427) on `114a6311534cd116190e3c2f4143fdfb1a2c979b` also passed, but it is not substituted for the merge-commit exact-SHA comparison.

**Checks not separately evidenced:**

- The prescribed focused regression groups (history/hash, migration, Team Experience indexing/publication, retrieval gates, Context assembly/replay, Operator application/approval, LearningCommitService, and TaskRuntime admission/finalization/recovery) were not run as a separate focused command on the local exact-head run. The full suite did pass once and includes the repository's tests; this does not turn a separate focused-run requirement into a recorded pass.
- `git diff --check` was not run or recorded in the clean local verification script.
- The scope review compared the B2 changed-file inventory and inspected key approval guards; a complete line-by-line final diff review remains to be recorded. No scope expansion was identified in the reviewed surfaces, and the active approval allowlist remains exactly `create`.

**Sequence deviation and remaining evidence:** this Operator-local run occurred while this Step 9 planning PR (#58) was still open and unmerged, although the plan originally placed execution after the planning checkpoint was merged. Record this as a procedural sequence deviation, not as a code-head mismatch: both local and hosted verification tested the same unchanged implementation commit `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31`, and PR #58 contains documentation only. The full suite exercises the focused regression tests, but the prescribed focused groups were **not run as a separate command**. `git diff --check` was **not recorded** in the clean verification run. The review performed so far compared the B2 changed-file inventory and inspected key approval guards; a complete line-by-line final diff review and the missing explicit checks remain open.

**B2 exit disposition at the time this Step 9 evidence section was written:** technical full-suite, migration, static-check, and exact-code-SHA hosted/local evidence were positive. B2 was then **OPEN** because the separate focused-run and diff-check evidence, complete final diff review, documentation synchronization, and explicit Operator acceptance had not yet been recorded. This is a historical snapshot of the pre-closure state; the subsequent explicit Operator closure decision and accepted residuals are recorded in the next section.

**Boundary:** no source, tests, migration, schema, runtime, provider, authentication, active Task grant, or database configuration was changed by this documentation reconciliation. The disposable verification database/container was not retained.


## R7-B B2 — Operator closure decision (2026-11-08)

**Disposition: B2 formally CLOSED by explicit Operator instruction on 2026-11-08.**

The Operator instructed: “Close B2.” This is the formal phase-exit decision. It accepts the remaining verification gaps as residuals; it does not convert them into passed checks or alter the historical execution record.

### Evidence accepted at closure

- B2 Steps 1–8 are merged; integrated regression PR #57 is merged at `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31`.
- Hosted exact-code-head CI run [42479112563](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42479112563) passed on that merged implementation commit.
- Operator-local verification passed on the same code SHA: fresh disposable PostgreSQL migration to the single head `0016_team_exp_history_pins`, Ruff, Mypy, and full suite **806 passed, 77 warnings in 136.25s**.
- The disposable local container was confirmed absent. The persistent `watch` database and host port 5432 were not targeted.
- Hosted and local verification therefore tested the same implementation code SHA.

### Accepted residuals — not passed checks

1. The prescribed focused regression groups were not separately invoked as a distinct local command. The full suite passed, but this is not recorded as a separate focused-run pass.
2. `git diff --check` was not recorded in the local verification.
3. A complete line-by-line final diff review was not completed. The review performed compared the B2 changed-file inventory and inspected key create-only approval guards; no scope expansion was identified in those reviewed surfaces. This is not represented as a complete diff review.

### Procedural sequence deviation

The Operator-local exact-code-head verification occurred while the Step 9 documentation PR #58 was still open and unmerged, contrary to the original planned sequence. This remains recorded as a procedural deviation. It did not create a code-SHA mismatch because hosted and local verification both tested `027b9f1cb0bbd5faaaf8d6d7cc44c8359af49b31`.

### Authority and follow-on boundary

- The active approval allowlist remains exactly `create`.
- B2 closure does not authorize revise, revalidate, supersede, or retire commits.
- B3.0 read-only preflight and B3.1 contract planning/review may proceed.
- At the B2 closeout record's point in time, B3 implementation still required separate written Operator authorization; the subsequent B3.3 authorization is recorded in the Checkpoint 4 disposition below. B4–B6 and R7-C remain unauthorized.
- No production source, test, migration, schema, runtime, Task registration, provider, authentication, or database configuration change is part of this closure record.


## R7-B B3.2 — Immutable assessment schema and Checkpoint 4

**Implementation:** PR [#60](https://github.com/abtn/Watch-Architecture-Rev2/pull/60) merged to `main` at `31be3a25cf7f52ca81eab65cc10280a855738c3d`. The final PR head was `0eecefedbc4ef6e4b60cbd8c3eacf31e1256f362`.

**Hosted exact-PR-head CI:** [run 42496681657](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42496681657) passed:
- Fresh PostgreSQL migration and single Alembic head.
- Ruff.
- Mypy.
- Full test suite: **823 passed, 95 warnings in 58.97s**.

**Schema scope delivered**
- Migration `0017_r7b_assessments` creates `learning_change_operator_provenance`, `knowledge_revalidation_assessments`, and `knowledge_lifecycle_assessments`.
- ORM metadata adds the two separate assessment models and immutable Operator provenance mapping.
- Composite ownership/attribution constraints bind Team, Task, proposal operation, proposal target, KnowledgeItem, request/recorded Events, and successor references.
- Database uniqueness protects assessment identity, Task/idempotency, and request/recorded Event identity. Checks enforce hash formats, operation vocabularies, positive versions/attempts, JSON payload shape, and strict retire/supersede variants.
- PostgreSQL triggers reject row UPDATE/DELETE and statement TRUNCATE for both assessment tables and Operator provenance. No application database role existed to receive a narrower privilege boundary, so no role was invented or altered; privileged superuser/replication bypass remains an operational boundary.
- Downgrade refuses to remove persisted assessment/provenance history; empty-schema downgrade is separately tested.
- Final PR fixes reject whitespace-only provenance, evaluator identity/revision, and idempotency values in both ORM and migration constraints.

**Important historical-pointer distinction:** assessment proposal references remain target-bound to the exact KnowledgeItem. The historical `current_learning_change_id` pointer is intentionally Team-bound only because B1 backfills it to the original create LearningChange, whose `target_id` is NULL. This is not a relaxation of the proposal-to-target FK. The successor's historical current pointer follows the same rule.

**Earlier Operator-local verification — pre-final-fix head only:** local verification on `02913493f1c82bda25aaa8e843097b9f4c2a7c52` passed migration to `0017_r7b_assessments`, single-head checks, Ruff, Mypy, 13 focused tests, 819 full-suite tests (87 warnings), and `git diff --check`. It predates the final PR corrections and is not exact-merge verification.

**Operator-local exact-merge verification — PASSED (2026-11-08)**

- Tested SHA: `31be3a25cf7f52ca81eab65cc10280a855738c3d`; local `main` was fast-forwarded to the exact `origin/main` merge commit after a clean-worktree preflight.
- `uv sync --locked` passed.
- Fresh disposable PostgreSQL container `watch-r7b-b3c4-15bc377052`, database `watch_r7b_b3c4_15bc377052`, dynamically assigned loopback port `29544`.
- `uv run alembic upgrade head` passed; database revision and sole Alembic head: `0017_r7b_assessments`.
- Focused tests: `uv run pytest tests/test_r7b_assessment_models.py -q` → **9 passed**; `uv run pytest tests/test_r7b_assessment_migration.py -q` → **8 passed, 18 warnings**.
- `uv run ruff check core tests migrations` passed.
- `uv run mypy core` passed (33 source files).
- `uv run pytest -q` → **823 passed, 95 warnings in 123.45s**.
- Both `git diff --check 31be3a25cf7f52ca81eab65cc10280a855738c3d^ 31be3a25cf7f52ca81eab65cc10280a855738c3d` and worktree `git diff --check` passed.
- Original `DATABASE_URL` and `TEST_DATABASE_URL` values were restored. The runner removed only its disposable container; removal was confirmed. Persistent `watch` and host port 5432 were not targeted.
- All 95 warnings were Alembic `path_separator` deprecation warnings: 18 from assessment migration tests, 65 from `tests/test_r7b_history_migration.py`, and 12 from `tests/test_team_experience_projection_migration.py`. They did not fail tests or checks.

This is exact-merge local evidence, not a result on the PR head or the earlier pre-final-fix commit.

**Checkpoint 4 disposition (2026-11-08): ACCEPTED BY EXPLICIT OPERATOR INSTRUCTION.** Exact-merge local execution and the schema/contract review are accepted as complete. The Operator also explicitly authorized B3.3 — Revalidation assessment service and Task — by the same written instruction to merge the verified documentation update and start the next checkpoint. Authorization is limited to B3.3; it does not authorize B3.4–B3.9 or any later phase.

**Authority boundary:** B3.2 adds persistence contracts only. It does not register `assess_knowledge_revalidation` or `assess_knowledge_lifecycle`, add worker write grants, implement assessment services, or enable lifecycle commits. The approval allowlist remains exactly `create`. B3.3 implementation is now authorized and starts as the next stage. Its Task remains subject to the stated narrow write scope and existing TaskRuntime; no worker may write `KnowledgeItem` or `LearningChange`. B3.4–B3.9 remain separately gated.


**Operator decision record (2026-11-08):** The Operator instructed: “If all is alright merge and start next checkpoint.” After PR #61 head/CI and scope verification, this was applied as formal acceptance of Checkpoint 4 and explicit authorization to begin B3.3 only.

## R7-B B3.3 — Revalidation assessment service and Task

**Implementation:** PR [#62](https://github.com/abtn/Watch-Architecture-Rev2/pull/62), branch `r7b-b3-3-revalidation-assessment`. Exact implementation head verified locally and by hosted CI: `24de1ffa33b30060d8de6816cf7b5351f72c7eaf`. PR remains open and unmerged pending explicit Operator approval.

**Hosted exact-head CI:** [run 42579389483](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42579389483) passed fresh PostgreSQL migration/single-head verification, Ruff, Mypy, and the full suite (**848 passed, 95 warnings in 63.09s**). CI cleanup completed.

**Operator-local exact-head verification — PASSED (2026-11-09)**

- Preflight: local worktree was clean on the B3.3 branch; local `main` was fast-forwarded from `31be3a2` to `3d6ba4c` (PR #61 documentation closeout), then the verification runner fetched both `main` and the B3.3 branch.
- Exact tested PR head: `24de1ffa33b30060d8de6816cf7b5351f72c7eaf`.
- `uv sync --locked`: passed.
- Fresh disposable PostgreSQL container created by the runner; database `watch_r7b_b3_3_6013e50c48`, dynamic loopback port `8405`.
- Migration upgrade, current revision, and sole Alembic head verification passed at `0017_r7b_assessments`.
- Focused tests: `tests/test_knowledge_revalidation.py` and `tests/test_experience_distiller.py` → **61 passed in 23.73s**.
- `uv run ruff check core tests migrations`: passed.
- `uv run mypy core`: passed (35 source files).
- `uv run pytest -q`: **848 passed, 95 warnings in 128.61s**.
- Both diff checks passed: `git diff --check origin/main...HEAD` and `git diff --check`.
- The runner restored `DATABASE_URL` and `TEST_DATABASE_URL`, removed only its own disposable container `watch-r7b-b3-3-6013e50c48`, and confirmed cleanup. Persistent `watch` and host port 5432 were not targeted.
- All 95 warnings were existing Alembic `path_separator` deprecations: 18 from `tests/test_r7b_assessment_migration.py`, 65 from `tests/test_r7b_history_migration.py`, and 12 from `tests/test_team_experience_projection_migration.py`. They did not fail tests or checks.

**Merge disposition (2026-11-09):** PR #62 merged after all required checks passed. The final documentation-updated PR head `8ffd6ac5a2b178d6d7045a8d765f3e7c33b59b4e` passed hosted CI run [42580930086](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42580930086). Squash merge commit: `f7683b3c7812c3250e0fed5e8e689ade6ecaeca5`.

**Authority and gate boundary:** B3.3 implements only the revalidation assessment service/Task. No KnowledgeItem or LearningChange writes, approval path changes, lifecycle commit, production evaluator, public API/auth stack, dispatcher/registry activation, or later B3/B4–B6/R7-C authorization is included. The active approval allowlist remains exactly `create`. Local and hosted verification passing does not itself merge or formally close the checkpoint.

**Operator authorization record (2026-11-09):** After confirming B3.3's final hosted CI success, the Operator explicitly instructed: “if the checks are ok and 3.3 is done please merge and move on to 3.4 and update the documents.” This authorizes B3.4 — Lifecycle assessment service and Task — only. The next stage must implement deterministic `retire`/`supersede` assessment validation; it does not authorize candidate creation, canonical lifecycle commit, approval, Task registry activation, or B3.5–B3.9. The approval allowlist remains exactly `create`.

## R7-B B3.4 — deterministic lifecycle assessment service and Task (ACCEPTED AND MERGED — PR #64)

**Disposition (2026-11-09):** The Operator approved merge after exact-head local verification. PR [#64](https://github.com/abtn/Watch-Architecture-Rev2/pull/64) merged to `main` at `9abd949a8e682b4df75a77f03acca638a62e472e`. The final PR head was `e0944645f8756b702367c69f15e2743880364694`; the implementation code head tested by hosted CI was `e2fa162b6f9d77506d16458c1b24c81a57a21b66`.

**Hosted exact-code-head CI:** [run 42590404433](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42590404433) passed Ruff, Mypy, fresh PostgreSQL migration/single-head verification, and the full suite (**881 passed, 113 warnings in 67.99s**).

**Operator-local exact-PR-head verification — PASSED (2026-11-09)**

- Repository root, branch, exact HEAD, and remote branch matched the expected PR state; only the local verification script was untracked.
- `uv sync --locked` passed; Python `3.12.12` was confirmed.
- Fresh disposable PostgreSQL container: `watch-r7b-b34-local-59bf4c6a5425`; database `watch_r7b_b34_59bf4c6a5425`; dynamically assigned loopback port `52598`.
- Fresh migration upgrade passed; database revision and sole Alembic head: `0018_r7b_lifecycle_review_date`.
- `uv run ruff check core tests migrations`: passed.
- `uv run mypy core`: passed (37 source files).
- Focused tests — `tests/test_knowledge_lifecycle.py`, `tests/test_experience_distiller.py`, `tests/test_r7b_assessment_models.py`, and `tests/test_r7b_assessment_migration.py`: **89 passed, 36 warnings in 34.68s**.
- Full suite: **881 passed, 113 warnings in 135.71s**.
- `git diff --check`: passed.
- Final repository state: exact tested HEAD retained, no tracked changes, and no unexpected untracked files.
- Original `DATABASE_URL` and `TEST_DATABASE_URL` state was restored. The runner removed its own disposable container; removal was confirmed. Persistent `watch` and host port 5432 were not targeted.

**Warnings:** all 113 local warnings were Alembic `path_separator` deprecation warnings: 36 from `tests/test_r7b_assessment_migration.py`, 65 from `tests/test_r7b_history_migration.py`, and 12 from `tests/test_team_experience_projection_migration.py`. They did not fail tests or checks.

**Implementation scope delivered**
- `core/knowledge_lifecycle.py`: deterministic operation-specific `retire`/`supersede` proposal validation; canonical rationale and proposed-state hash binding; original host-authenticated Operator provenance; read-only canonical evidence reconstruction; exact predecessor and successor snapshot binding; deterministic findings; immutable assessment serialization/hash; idempotent request/recorded Event verification.
- `core/knowledge_lifecycle_tasks.py`: narrow Task creation/validation/recording adapter; exact worker write scope is `["KnowledgeLifecycleAssessment"]`.
- Focused and integration tests cover malformed variants/rationale, cross-Team and stale bindings, explicit NULL successor review date, replay/conflict, Event attribution, no canonical writes, database immutability, and fixture cleanup.

**B3.4 acceptance and authority boundary:** B3.4 is accepted and merged. It adds deterministic lifecycle assessment and immutable recording only. It does not add TaskRuntime lifecycle hooks, a TaskRunner, TaskDispatcher activation, candidate creation, approval, or `KnowledgeItem`/`LearningChange` writes. The active approval allowlist remains exactly `create`.

**Next gate at B3.4 closeout (2026-11-09):** B3.5 plan extraction and documentation-only work were authorized at that time. B3.5 implementation was subsequently authorized, verified, and merged as recorded in the following section. B3.6–B3.9 and B4–B6 remain gated.


## R7-B B3.5 — TaskRuntime, recovery, and lifecycle Events (MERGED — PR #66)

**Disposition (2026-11-10):** PR [#66](https://github.com/abtn/Watch-Architecture-Rev2/pull/66) was squash-merged to `main` at `a6cc81c2aef47d659252b89421e27b08735d944b`. The exact implementation/verification PR head was `65edf206eb6cd68859147ee8c2f68a4717c6fa87`. Hosted and Operator-local checks both ran against the same exact PR-head code SHA; this record does not imply that CI separately ran on the merge commit.

**Hosted exact-head CI:** [run 42655193654](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42655193654) passed on `65edf206eb6cd68859147ee8c2f68a4717c6fa87`: fresh PostgreSQL migration/single Alembic head at `0018_r7b_lifecycle_review_date`, Ruff, Mypy, and the full suite (**884 passed, 113 warnings**).

**Operator-local exact-PR-head verification — PASSED (2026-11-10)**

- Repository root and branch were correct; worktree was clean before synchronization.
- The branch was fetched and fast-forwarded only to exact PR head `65edf206eb6cd68859147ee8c2f68a4717c6fa87`.
- `uv sync --locked` passed; Python 3.12 was used.
- Fresh disposable PostgreSQL database `watch_r7b_b35_disposable`, dynamically assigned loopback port `38860`.
- Fresh `alembic upgrade head` passed; exactly one Alembic head and current database revision: `0018_r7b_lifecycle_review_date`.
- Focused lifecycle integration tests: `tests/test_experience_distiller.py` → **43 passed in 37.67s**.
- `uv run ruff check core tests migrations`: passed.
- `uv run mypy core`: passed (37 source files).
- Full suite: **884 passed, 113 warnings in 141.48s**.
- Base-to-HEAD and worktree `git diff --check` passed; final HEAD remained `65edf206eb6cd68859147ee8c2f68a4717c6fa87`; worktree was clean.
- Original `DATABASE_URL` and `TEST_DATABASE_URL` values were restored. The disposable container was removed successfully. Persistent `watch` and host port 5432 were not targeted.

**Warnings:** all 113 warnings were existing Alembic `path_separator` deprecations: 36 from `tests/test_r7b_assessment_migration.py`, 65 from `tests/test_r7b_history_migration.py`, and 12 from `tests/test_team_experience_projection_migration.py`. They did not fail tests or checks.

**Correction and regression history:** review found that failed-task replay initially treated all `task_attempt_failed` Events as terminal duplicates. The correction indexes attempt Events by `attempt_count`, validates each earlier retry failure against its matching `task_retry_scheduled` Event and chronology, and binds the final attempt failure to the single terminal `task_failed` Event and Outcome. A regression test covers interrupted attempt → retry → terminal failure → repeated replay and verifies no duplicate terminal records. The first CI run exposed missing fixture cleanup for the additional retry Task; cleanup was corrected, and both final hosted and local full-suite runs passed.

**Implementation scope delivered**
- Explicit lifecycle Task recognition in the existing TaskRuntime admission/finalization/recovery path; no generic Task registry.
- Exact lifecycle worker write scope `["KnowledgeLifecycleAssessment"]`, three attempts, zero tool calls/cost, and a 30-second deadline.
- Typed lifecycle success observation and optional assessment ID, conditionally serialized to preserve historical observation payloads when absent.
- Narrow `KnowledgeLifecycleAssessmentTaskRunner` composing the B3.4 adapter with TaskRuntime admission, post-admission validation, assessment recording, terminal finalization, replay, and recovery. TaskRuntime remains the sole owner of Task lifecycle transitions, attempt fencing, terminal Outcomes, and lifecycle Events.
- Recovery from a committed immutable assessment and its exact recorded Event; existing retry disposition for interrupted attempts without a committed assessment; deterministic failure for stale proposals; fail-closed behavior for corrupted/mismatched immutable records or Events.
- Failed replay validates the full attempt history and unique Outcome/terminal Events. Existing revalidation behavior remains covered.

**B3.5 checkpoint authority and scope boundary (historical):** no migration, TaskDispatcher activation, generic registry/scheduler, public API/auth, canonical `KnowledgeItem`/`LearningChange` writes, lifecycle commit, approval expansion, or then-gated B3.6–B3.9/B4–B6/R7-C work was included in that B3.5 slice. The approval allowlist remained exactly `create`. At that checkpoint B3.5 was merged and B3.6 approval-time assessment binding was still separately gated; later B3.6–B3.9 records below supersede that historical status.

## R7-B B3.6 — approval-time assessment binding (2026-11-10; merged)

- PR #68 merged to `main` at `4735b93c74025ddee3bd099ef6d5e64cbac34719`; exact PR head `86f3bcf91ca024486f3a3b918a2c7490ec0ea9da`.
- Hosted CI run [42777343863](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42777343863): fresh PostgreSQL migration/single-head, Ruff, Mypy (38 source files), full suite **908 passed, 113 warnings**.
- Operator-local verification on the exact PR head: fresh disposable PostgreSQL; sole Alembic head `0018_r7b_lifecycle_review_date`; Ruff; Mypy (38 source files); full suite **908 passed, 113 warnings**; `git diff --check`; clean worktree; environment restoration; disposable-container cleanup.
- Warnings are the existing Alembic `path_separator` deprecations (36 in `tests/test_r7b_assessment_migration.py`, 65 in `tests/test_r7b_history_migration.py`, 12 in `tests/test_team_experience_projection_migration.py`).
- B3.6 binds operation-specific recorded-assessment state, payload hashes, canonical host Operator identity, policy/evaluator/proposal/target/evidence bindings, and the full supersede successor snapshot across request fingerprint, TaskRuntime, commit, finalization, and replay. Historical request/decision schemas remain compatible.
- The approval allowlist remains exactly `{"create"}`. Non-create lifecycle requests remain rejected; no lifecycle commit path, automatic dispatcher, migration, public API/auth, or B4–B6/R7-C work was introduced.

## R7-B B3.7 — integrated regression matrix (test implementation complete; B3.8 pending)

The acceptance inventory and complete row-to-test mapping are maintained in [the B3.7 integrated regression matrix](development/historical-r7-b-b3-7-integrated-regression-matrix.md). B3.7 test implementation was separately authorized after B3.6 merged. Every frozen matrix ID is now mapped to concrete tests; no omission was accepted or required.

Merged cumulative checkpoints:

- PRs [#69–#79](https://github.com/abtn/Watch-Architecture-Rev2/pulls?q=is%3Apr+is%3Amerged+69..79) established and reconciled the initial integrated revalidation/supersede paths, TaskRuntime/recovery/Event checks, write scopes, EvidenceLink proposal-hash drift rejection, all five freshness dispositions, and malformed evaluator-output rejection. PR #78 merged at `80ee1ac54ed9459d4c1a9ccb01d2dd1e78ad2cfd`; its exact head passed 929 tests.
- PR [#80](https://github.com/abtn/Watch-Architecture-Rev2/pull/80) covers seven target/proposal drift variants at pre-admission and approval-time boundaries.
- PR [#81](https://github.com/abtn/Watch-Architecture-Rev2/pull/81) covers nine supersede successor/proposal drift variants at approval time.
- PR [#82](https://github.com/abtn/Watch-Architecture-Rev2/pull/82) adds malformed retire-proposal rejection before Task creation.
- PR [#84](https://github.com/abtn/Watch-Architecture-Rev2/pull/84) requires a new observation for stale time-sensitive claims rather than allowing old evidence to support revalidation.
- PR [#85](https://github.com/abtn/Watch-Architecture-Rev2/pull/85) adds revalidation assessment-persistence failure atomicity and same-Task recovery.
- PR [#86](https://github.com/abtn/Watch-Architecture-Rev2/pull/86) adds changed source Outcome hash and omitted canonical EvidenceLink cases.
- PR [#87](https://github.com/abtn/Watch-Architecture-Rev2/pull/87) rejects a real EvidenceLink reference belonging to another Team.
- PR [#89](https://github.com/abtn/Watch-Architecture-Rev2/pull/89) adds lifecycle assessment-persistence failure atomicity and same-Task recovery.
- PR [#90](https://github.com/abtn/Watch-Architecture-Rev2/pull/90) injects failures during TaskRuntime finalization and interrupted recovery; later recovery completes from the original assessment/Event.
- PR [#91](https://github.com/abtn/Watch-Architecture-Rev2/pull/91) rejects missing and duplicate recorded assessment Events for both assessment types. Existing payload-hash tampering and wrong-Task database checks remain.
- PR [#92](https://github.com/abtn/Watch-Architecture-Rev2/pull/92) proves in a service-level transaction that a persisted assessment restricts deletion of its referenced LearningChange proposal.

PRs #83 and #88 were superseded and closed after their changes were carried forward on current `main` by rebased PRs #86 and #89; neither is counted as a merged checkpoint.

**Latest hosted verification:** PR #92 merged at `0a76c27b8d455509f90a864bc2695d01db04805d` from exact tested head `6b624310d4d3ae53153dba1b9f47e949564de079`. CI run [42831066494](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42831066494) passed fresh PostgreSQL migration/single-head, Ruff, Mypy, and **946 passed, 113 warnings**. The 113 warnings are existing Alembic `path_separator` deprecations. Hosted CI is green for the cumulative merged B3.7 test checkpoints.

**Verification qualification:** The Operator-local B3.8 exact-head run is recorded below. Its cumulative diff-check qualification is explicit: three Markdown hard-break trailing-space findings were reported in the B3.7 matrix metadata; the cumulative check scoped to the changed Python source/test files passed, and the clean-checkout diff check passed. The whole cumulative diff-check is not represented as clean.

**Status:** B3.7 test implementation and matrix mapping are complete. B3.8 exact-head verification passed with the documented Markdown-only qualification. B3.9 documentation closeout and formal B3 exit are recorded in [the B3 closeout record](development/historical-r7-b-b3-9-closeout.md). B3 is formally closed on 2026-11-10; the approval allowlist remains exactly `{"create"}`, and no lifecycle commit authority is enabled.

## R7-B B3.8 — Operator-local exact-head verification (2026-11-10)

**Hosted implementation evidence:** PR #92 merged at `0a76c27b8d455509f90a864bc2695d01db04805d` from exact tested head `6b624310d4d3ae53153dba1b9f47e949564de079`. CI run [42831066494](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42831066494) passed fresh PostgreSQL migration/single-head, Ruff, Mypy, and **946 passed, 113 warnings**. The warnings are existing Alembic `path_separator` deprecations. PR #93 documentation reconciliation then advanced `main` to `0a588bc43ee6bfab8c6fccd86dbb28c5c2c803dc`. Because PR #92 was squash-merged, its original head is not a literal ancestor of `main`; B3.8 verified the known merge base `7dadc2e715acbfb21881d61432b63ced377f7e8e` and confirmed the only difference to the synchronized `main` snapshot was the reviewed 11-file PR #93 documentation delta.

**Operator-local exact-head result:** the Operator ran the generated PowerShell verification script and supplied the full terminal transcript. It checked out exact hosted-tested SHA `6b624310d4d3ae53153dba1b9f47e949564de079`, used Python 3.12.12 and a disposable PostgreSQL container on dynamically assigned loopback port 41914, and verified the single Alembic head `0018_r7b_lifecycle_review_date` on separate focused/full-suite databases.

Focused tests, run independently:

| Test file | Result |
|---|---:|
| `tests/test_experience_distiller.py` | 81 passed |
| `tests/test_knowledge_revalidation.py` | 22 passed |
| `tests/test_knowledge_lifecycle.py` | 27 passed |
| `tests/test_knowledge_approval.py` | 10 passed |
| `tests/test_operator_application.py` | 43 passed |
| `tests/test_r7b_assessment_models.py` | 9 passed |
| `tests/test_r7b_assessment_migration.py` | 13 passed |
| `tests/test_task_runtime.py` | 33 passed |
| **Total** | **238 passed** |

- `uv run ruff check core tests migrations` — passed.
- `uv run mypy core` — passed; 38 source files.
- Fresh focused and full-suite PostgreSQL databases each migrated to the sole head `0018_r7b_lifecycle_review_date`.
- `uv run pytest -q` — **946 passed, 113 warnings in 192.71s**.
- Warnings are existing Alembic `path_separator` deprecations: 36 assessment-migration, 65 history-migration, and 12 Team Experience projection-migration warnings.
- The disposable container `watch-b38-exact-ae71b1581782` was removed. `DATABASE_URL` and `TEST_DATABASE_URL` were restored. The checkout returned to clean `main` at `0a588bc43ee6bfab8c6fccd86dbb28c5c2c803dc`.
- The cumulative diff inventory remained the reviewed 12-file B3.7 set. The scoped cumulative `git diff --check` over `core/knowledge_lifecycle.py` and `tests/test_experience_distiller.py` passed; the clean-checkout `git diff --check` passed.

**Diff-check qualification:** the initial whole cumulative diff-check reported trailing spaces on three Markdown metadata lines (lines 3–5) in `docs/development/historical-r7-b-b3-7-integrated-regression-matrix.md`. Those spaces were Markdown hard-break syntax, not Python source/test whitespace. The full cumulative diff-check is therefore recorded as qualified, not passed. B3.9 normalizes the current matrix metadata formatting; this does not retroactively alter the tested SHA.

## R7-B B3.9 — Documentation closeout and formal B3 exit (2026-11-10)

The closeout traceability matrix and formal exit record are in [historical-r7-b-b3-9-closeout.md](development/historical-r7-b-b3-9-closeout.md). The current status is authoritative in `PLAN.md`. The documentation reconciliation updates PLAN, CHANGE_MAP, CONTEXT, README, testing records, Task documentation, the B3.7 matrix, the R7-B implementation plan, the R7 entry gate, ADR-0032, and the ADR index. No implementation, migration, Task registration, approval expansion, or next-phase work is part of B3.9.

**Formal disposition:** B3 is COMPLETE and formally closed on 2026-11-10 following the Operator's explicit instruction to proceed to B3.9 and establish the formal exit status. B4, B5, B6, and R7-C remain NOT AUTHORIZED and require separate written Operator decisions. The approval allowlist remains exactly `{"create"}`.

## R7-B B4.1 — proposal contracts and replay corrections (2026-11-11)

PR [#97](https://github.com/abtn/Watch-Architecture-Rev2/pull/97) implements the B4.1 revise/revalidate proposal and assessment contracts. The implementation reuses the existing `propose_learning_change` Task and TaskRuntime, keeps the proposal write scope at `["LearningChange"]`, routes revise to `KnowledgeQualityAssessment` and revalidate to `KnowledgeRevalidationAssessment`, leaves canonical `KnowledgeItem` state unchanged, retains the create-only approval allowlist, and introduces no migration.

### Operator-local verification of the pre-replay-fix implementation head

Exact tested SHA: `34282c724b17d6e4c3e07816de58dae24b677605`.

- Fresh disposable PostgreSQL 16 database; migration from empty database succeeded.
- Exactly one Alembic head; current revision `0018_r7b_lifecycle_review_date`.
- Ruff and Mypy passed.
- `git diff --check origin/main...HEAD` passed.
- Full suite: **947 passed, 113 warnings, 267.34 seconds**.
- Disposable PostgreSQL container removed; `DATABASE_URL` and `TEST_DATABASE_URL` restored.
- The 113 warnings were Alembic `path_separator` deprecation warnings.

This result is exact evidence for SHA `34282c7...` only. It predates the replay corrections described below and must not be represented as local verification of the later PR head.

### Replay review corrections

The source review identified two completed-Task replay defects:

1. Revalidation checked for an existing proposal only after requiring a running Task. It now validates the original Task identity/write scope with completed Tasks permitted for an existing matching proposal, then returns the persisted proposal read-only. Conflicting operation, target, evidence IDs, or rationale still fail. A completed Task without an existing proposal cannot create one.
2. Revise replay checked provider configuration before checking for an existing proposal. The provider check now occurs only after the existing-proposal replay path and running-Task validation. A matching completed proposal can therefore replay without a configured provider.

Regression coverage now verifies:
- Revalidation proposal replay after TaskRuntime completion returns the same LearningChange ID.
- Reusing the completed revalidation Task with a conflicting rationale is rejected.
- Replay creates no additional LearningChange or proposal Event.
- Revise replay after Task completion succeeds with `provider=None` and creates no additional LearningChange or proposal Event.

### Latest-head verification

The replay corrections and regression tests are committed to the same draft PR branch. Exact-head hosted CI passed on `fb20a3b1a0943926b9cea60a33efdfe329b919dc`: [run #874](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42984911531). Fresh PostgreSQL migration/single-head, Ruff, Mypy, patch whitespace, and the full suite (**948 passed, 113 warnings**) all passed. The 113 warnings are existing Alembic `path_separator` deprecations. The Operator approved the frozen B4.1 contract matrix on 2026-11-11 and authorized B4.2. B4.1's executable verification and Operator review gates are complete; PR #97 remains draft and unmerged.

## R7-B B4.2 — revise canonical commit (MERGED — PR #99)

B4.1 was merged first in PR #97 at `d1c70a312688b8b297027500abcb57d13f53961d`. The stacked B4.2 work was then placed on a clean branch based directly on that merged main tree; the superseded stacked PR #98 was closed rather than merged, avoiding a duplicate B4.1 diff.

PR [#99](https://github.com/abtn/Watch-Architecture-Rev2/pull/99) merged to `main` at `1c69073990b8ccd7a1ee29a806faf04c066d95ad`. Exact PR head `802d0aafacf3ccaee8a8c496416bbf9f09caf2aa` passed hosted CI run [#897](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42993908728):
- Fresh PostgreSQL migration and single Alembic-head verification.
- Ruff, Mypy, and PR patch-whitespace check.
- Full suite: **951 passed, 113 warnings**.
- Disposable PostgreSQL container and network cleanup.

B4.2 enables only revise canonical commit through the existing Operator Task and TaskRuntime path. No migration, new Task type, second runtime, dispatcher, scheduler, public API, or authentication subsystem was introduced. B4.3 remained separate until the Operator explicitly authorized it after B4.2 merged.

## R7-B B4.3 — revalidate canonical commit (PR #100 merge verification record)

Merged branch: `r7b-b4-3-revalidate-commit`; PR [#100](https://github.com/abtn/Watch-Architecture-Rev2/pull/100) squash-merged to `main` at `f9c585c174799cf26fc0d7bf8ed57a8396e2b5aa`. Final PR head: `2f4135a7affe38cf1b564409e5b1b077ba4cb3ae`.

The current implementation work:
- Enables revalidate in the existing trusted Operator approval path, while keeping supersede and retire outside the allowlist.
- Binds the exact same-Team needs_review target, current pointer, content version/hash/scheme, full-state snapshot, and recorded supported KnowledgeRevalidationAssessment.
- Adds a locked target recheck and compare-and-set for the needs_review → active transition.
- Preserves semantic content, confidence, content hash, content version, origin, and supersession links; sets last_validated_at and recomputes review_after from the approval Task's pinned TeamPolicy.
- Adds revalidation-specific decision Event assessment references and TaskRuntime admission/finalization/replay validation.
- Adds accepted and rejected commit regression tests plus a Team Experience projection test proving the old projection stays hidden until republished against the advanced pointer.

The initial implementation and pre-reconciliation PR heads are historical evidence: `77b14203feee844d0ad43bc3d7c6bb3008ed1b72` passed CI run #923 and `19bf0f491728539d548dd3702b2c076e608066b4` passed exact-head CI run #926 (each reported 949 passed, 113 existing Alembic `path_separator` deprecation warnings). The final PR head `2f4135a7affe38cf1b564409e5b1b077ba4cb3ae` passed exact-head hosted CI run [#932](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43023350956). The hosted job completed successfully: fresh PostgreSQL migration and single-head verification, Ruff, Mypy, patch whitespace, the full test step, and disposable PostgreSQL/runner cleanup all passed. The job metadata confirms the test step passed but does not expose its test count, so no count is asserted here. PR #100 was squash-merged to `main` at `f9c585c174799cf26fc0d7bf8ed57a8396e2b5aa`.

No migration, new Task type, second runtime, dispatcher, scheduler, API, authentication subsystem, production evaluator/provider, B5 lifecycle commit, B6, or R7-C work is included. B5, B6, and R7-C remain unauthorized.


## R7-B B4.4 — integrated regression audit (CLOSED 2026-11-13; G1–G6 and formal closeout complete)

The initial read-only source/test audit is recorded in [the B4.4 audit](development/r7-b-b4-4-integrated-regression-audit.md), against exact merged main SHA 5f37927ff33d9e740c0ff56512d261dace36ab67. It identified six regression-proof gaps. G1–G6 are now implemented and verified in separately authorized slices. G6 is the accepted revise-from-needs_review proof in PR #113. Hosted CI run [#43386762345](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43386762345) passed on exact PR head `d5b9ac9806b5af31fa337ee01cf1c9a5a7e6f6fd`: fresh PostgreSQL migration/single-head, Ruff, Mypy (38 source files), patch whitespace, full suite (**956 passed, 113 warnings**), and disposable-container cleanup. Operator-local exact-head verification on `d5b9ac9806b5af31fa337ee01cf1c9a5a7e6f6fd`: fresh disposable PostgreSQL migration reached `0018_r7b_lifecycle_review_date`; the full suite, run first and alone against that fresh database, passed **956 tests with 113 Alembic `path_separator` deprecation warnings in 292.91s**. The script restored the original process `DATABASE_URL` and `TEST_DATABASE_URL`, removed only its disposable container, and confirmed the exact branch/HEAD and clean worktree. The earlier 36-failure run did not reproduce in this isolated full-suite run; its cause remains undetermined. Local Ruff/Mypy and focused-only runs are not claimed; those checks passed in hosted CI. B4.4 was formally closed on 2026-11-13 by PR #114 at merge commit `e21216d1870a1c0f3f2fbf7c895dc20d9c8c2cd6`, after G1–G6 completion, documentation-authority reconciliation, exact-head hosted CI, and explicit Operator acceptance. This closure does not authorize B5.2–B5.4, B6, or R7-C.

### Supplemental B4.3 Operator-local verification on exact merged-main tree

The Operator ran the verification script on branch r7b-b4-3-merged-verification, exact HEAD 5f37927ff33d9e740c0ff56512d261dace36ab67. Fresh disposable PostgreSQL migration and single-head checks passed; 232 focused B4.3 tests passed; Ruff passed; Mypy passed across 38 source files; and the full suite passed **949 tests with 113 warnings in 211.03s**. Pytest exit code was 0. The disposable container was removed. The 113 warnings were Alembic path_separator deprecations. This supplements, but does not replace, the exact-PR-head hosted CI evidence for PR #100 (run #932). The test log was saved at %TEMP%\watch-b43-full-tests-20261111-164732.log.

### B4.4 G1 — Concurrent revise/revalidate proofs (updated 2026-11-12)

**Superseded approaches:** the initial combined test removed production `FOR UPDATE` clauses with a SQL event hook and synchronized full approval transactions at the KnowledgeItem CAS. That was not valid evidence for the real application locking path. A narrower barrier behind the Team lock deadlocked because the first approval waited while the second was blocked on that lock. Both approaches were discarded; no production lock was removed or bypassed.

**Test A — application serialization and loser lifecycle:** `test_concurrent_revise_approvals_advance_one_knowledge_item_once` and `test_concurrent_revalidate_approvals_advance_one_knowledge_item_once` run two independently proposed changes, approval Tasks, requests, and idempotency keys concurrently through `OperatorApplicationAdapter`. Their barrier is only at worker entry, before either workflow begins. There is no SQL event hook, lock suppression, arbitrary sleep, or barrier behind a production lock. The normal LearningChange, Team, KnowledgeItem, Task, and other workflow locks remain intact; the shared Team lock serializes the approvals and one competing proposal becomes stale.

The stale loser is now terminalized through the existing `TaskRuntime` path. The Task becomes `failed`, with one durable `task_execution` Outcome and the `task_attempt_failed` / `task_failed` Events carrying the operation-specific stale reason. TaskRuntime independently reconstructs that same failure from the immutable request, current target state, and original attempt-start Event. A repeated request validates against the stored immutable approval binding and replays the same failure; it does not create another Outcome or terminal Event. The losing LearningChange remains proposed and uncommitted; only the winner advances the canonical item.

**Test B — production CAS statement race:** `test_concurrent_revise_knowledge_item_cas_allows_one_update` and `test_concurrent_revalidate_knowledge_item_cas_allows_one_update` use two independent PostgreSQL connections/transactions. Each worker reads the same initial pointer/version/status, records its backend PID, and synchronizes immediately before executing `UPDATE ... RETURNING`. The tests call `_knowledge_item_cas_statement` from `core.learning_commit`; this is the same statement builder used by `LearningCommitService`, not a separately authored test predicate. The builder includes item ID, Team ID, expected pointer, expected version, and for revalidation the `needs_review` status predicate. Exactly one update returns the item ID; the other returns no row, and the persisted winner state is checked.

**Proof boundary:** Test A proves application-level serialization through the real approval path. Test B exercises the exact production CAS statement construction under two concurrent PostgreSQL transactions. Because the Team lock serializes full approval workflows before the CAS, these tests do not claim that two full production approval workflows simultaneously reach the CAS statement.

**Production changes:** the Operator adapter now terminalizes the recognized stale revise/revalidate approval conflict through TaskRuntime. TaskRuntime validates and reconstructs the stale failure for initial finalization and replay. Existing failed approval requests verify their immutable stored request binding when the current target has moved, rather than misclassifying a legitimate retry as a different idempotency request. The production CAS predicate itself is unchanged; its statement construction is shared with the database tests. No migration, schema change, or lock change was introduced.

**Exact-head hosted verification:** implementation commit `e7ca526ac2720ab44e58b768a5c702f3e669d1c1` passed [CI run #43174903501](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43174903501), with the workflow checking out that exact SHA. Fresh PostgreSQL migration and single-head checks, Ruff, Mypy, patch whitespace, full suite (**953 passed, 113 warnings in 132.06s**), and disposable PostgreSQL/runner cleanup all passed. A local full-suite run of this final revision is not claimed.

PR [#103](https://github.com/abtn/Watch-Architecture-Rev2/pull/103) was squash-merged to `main` on 2026-11-12 at `313f379e75f3ab40d0805de371caa8745b998add` from exact PR head `81b3b8a40fda49e8c398cacdd1b9010e9dad5814`. The final exact-head hosted CI run [#43175397785](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43175397785) passed with 953 tests and 113 warnings. The Operator's local run on the same exact head also passed fresh disposable PostgreSQL migration/single-head checks, Ruff, Mypy, and **953 passed, 113 warnings in 306.89s**. The local script removed the disposable container and restored `DATABASE_URL` and `TEST_DATABASE_URL`. G1 is complete and merged.

### B4.4 G2 — Accepted-revalidation approval crash/recovery (PR #105 merged 2026-11-12)

PR [#105](https://github.com/abtn/Watch-Architecture-Rev2/pull/105) was squash-merged at `ac01836b8548c147690f33cffdd66fd7b7c5af74` from exact PR head `60790c6e4ec19393f0c236238ab290c8df60fb05`. Its sole changed file is `tests/test_experience_distiller.py`; no production source, schema, or migration changed.

The regression `test_operator_commits_and_recovers_revalidation_after_finalize_crash` uses the real trusted Operator approval path and injects a deterministic one-shot interruption after the accepted revalidation decision commits but before TaskRuntime finalization. It verifies recovery of the same approval Task through `TaskRuntime.recover_interrupted`, preservation of the immutable approval request and assessment provenance, exactly one terminal Outcome/Snapshot/Event set, no duplicate KnowledgeItem transition or decision Event, and idempotent repeated recovery/replay. The interruption is simulated at the commit/finalization boundary; it is not an OS process kill. The proof covers accepted revalidation only and does not claim G5 rejected-approval replay.

**Hosted exact-head CI:** run [#43182375964](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43182375964) passed on `60790c6e4ec19393f0c236238ab290c8df60fb05`: fresh PostgreSQL migration/single-head, locked dependency install, Ruff, Mypy, patch whitespace, full suite (**953 passed, 113 warnings**), and disposable-container cleanup.

**Operator-local exact-head verification:** the same SHA passed migration/single-head at `0018_r7b_lifecycle_review_date`, Ruff, Mypy (38 source files), `git diff --check`, and full pytest (**953 passed, 113 warnings in 286.09s**). The worktree was clean; `DATABASE_URL` and `TEST_DATABASE_URL` were restored; the disposable container was removed.


### B4.4 G3 — Revalidation approval replay after a later history transition (PR #107 merged 2026-11-12)

The focused regression `test_original_revalidation_approval_replays_after_later_history_transition` in `tests/test_experience_distiller.py` proves replay of the original accepted revalidation approval after a later accepted revise on the same KnowledgeItem. It uses the existing fixtures/helpers and trusted `OperatorApplicationAdapter` canonical path. The original request and idempotency key are replayed only after the later revision is current. The test verifies the original approval Task, LearningChange, commit time, and persisted Outcome identity; unchanged later KnowledgeItem state/current pointer; exactly one terminal Event across `task_completed`/`task_failed`; and no duplicate request, decision Event, or Outcome. It is test-only: no manual canonical-row fabrication, production correction, schema/migration, runtime, lock, or approval-scope change.

**Historical implementation-head evidence:** hosted CI run [#43188355825](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43188355825) passed on `24591c2e5a3597d36506ca5f5926d540e87f3dee`: fresh PostgreSQL migration/single-head, Ruff, Mypy, patch whitespace, full pytest (**954 passed, 113 warnings in 111.28s**), and disposable PostgreSQL cleanup. Operator-local verification on that implementation head passed migration/single-head at `0018_r7b_lifecycle_review_date`, Ruff, Mypy (38 source files), focused G3 test (**1 passed in 6.27s**), and full pytest (**954 passed, 113 warnings in 303.61s**). The disposable container was confirmed absent. The first script's environment-restoration assertion raised; subsequent inspection showed the three process variables present with empty values, but no independent pre-run snapshot had been emitted. Environment restoration on that historical run therefore remains **not independently verified**. This historical caveat is retained rather than retroactively changed.

**Prior documentation-updated-head verification (before the assertion-strengthening correction):** PR head `ef963eda7f9a0031ec767b5734a34391c782c275` passed hosted CI run [#43242981821](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43242981821): fresh PostgreSQL migrations/single-head, Ruff, Mypy, patch whitespace, full pytest (**954 passed, 113 warnings**), and disposable PostgreSQL cleanup. Operator-local exact-head verification on the same SHA passed dependency sync, fresh disposable PostgreSQL migrations/single-head at `0018_r7b_lifecycle_review_date`, Ruff, Mypy (38 source files), focused G3 test (**1 passed in 5.50s**), full pytest (**954 passed, 113 warnings in 314.39s**), explicit environment restoration, and disposable-container cleanup. The 113 warnings are Alembic `path_separator` deprecations.

The `ef963` run resolves the environment-restoration uncertainty for that source tree, but it predates the terminal-Event/Outcome-identity assertion correction. **Corrected current-head verification:** exact PR head `97fc75afff7d6e349bcfef167d93b4f82a8f7c86` passed hosted CI run [#43246996445](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43246996445). Operator-local verification on that exact SHA passed `uv sync --locked`, disposable PostgreSQL migration/single-head at `0018_r7b_lifecycle_review_date` (dynamic loopback port `20477`), Ruff, Mypy (38 source files), `git diff --check`, the focused G3 test (**1 passed in 6.88s**), and the full suite (**954 passed, 113 warnings in 324.58s**). The script's final success checks confirmed environment restoration, disposable-container removal, exact branch/HEAD, and a clean worktree. The 113 warnings are Alembic `path_separator` deprecations. The historical implementation-head restoration caveat above remains attached only to that earlier run.

PR #107 was squash-merged on 2026-11-12 at `647526c44d26e61069c23ddd2bc4ceaf2c15b713` from final documentation head `a6a76631a5cc4211b22084580f7768d67ee36cab`. Hosted CI run [#43249090515](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43249090515) passed on that exact head. Operator-local exact-head documentation verification passed: five-file incremental documentation-only delta, complete-PR `git diff --check`, exact remote/local SHA, and clean worktree. The corrected code/test head `97fc75afff7d6e349bcfef167d93b4f82a8f7c86` separately passed hosted CI run [#43246996445](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43246996445) and local full-suite verification (954 passed, 113 warnings). At the G3 documentation checkpoint, G4 planning had been authorized while G5/G6 remained unauthorized. That status is historical; the current G4 merge and G5 planning authorization are recorded below.


## R7-B B4.4 G4 — Same-item revise/revalidate regression (merged 2026-11-12)

PR #109 was squash-merged to main at 15d565956cde44a7bd3d124e0bb62d188063846f from exact PR head 5a510305bdddc287ba69ce12a699445ed341239c. The sole changed file was tests/test_experience_distiller.py; no production source, migration, schema, dependency, runtime, or approval-scope change was included.

The regression test_revise_then_revalidate_rejects_stale_pre_revision_assessment proves the same-item sequence: accepted revise, stale pre-revise revalidation assessment rejection through the ordinary Operator path, fresh post-revise assessment, accepted revalidation, history reconstruction, and projection eligibility. Hosted exact-head CI run #43255646691 passed. Operator-local exact-head verification passed the focused G4 test (1 passed), Ruff, Mypy, and the full suite (955 passed, 113 warnings); the isolated disposable PostgreSQL containers were removed and DATABASE_URL / TEST_DATABASE_URL were restored. The warnings are existing Alembic path_separator deprecations.

**G4 disposition:** complete and merged. G5 is complete and merged by PR #111; its exact-head local and hosted verification is recorded below.

## R7-B B4.4 G5 — Rejected revalidation approval replay (PR #111 merged 2026-11-13)

PR [#111](https://github.com/abtn/Watch-Architecture-Rev2/pull/111) was squash-merged to `main` at `09cb8e6dfae078662e55631ae2f79e31fa8fb8cf` from exact PR head `89710b033d5c2d7025c18ba84e901f6fb09ad87c`. The sole changed file was `tests/test_experience_distiller.py`; no production source, schema, migration, dependency, runtime, or approval-scope change was made.

The extended `test_rejected_revalidation_does_not_mutate_the_knowledge_item` uses `OperatorApplicationAdapter.decide_learning_change` for the original rejection and the exact replay. It verifies the same principal/request/idempotency key returns the original Task, LearningChange, rejection, Operator identity, commit timestamp, and Outcome identity. It asserts exactly one request Event, one rejection Event, one terminal `task_completed` Event, and one task-execution Outcome; no failed terminal Event or accepted-decision Event is present. The rejected LearningChange retains its reason and attribution with `committed_state` unset, while the target KnowledgeItem's canonical state and semantic content hash remain unchanged after both calls.

**Hosted exact-head CI:** run [#43309878568](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43309878568) passed on exact PR head `89710b033d5c2d7025c18ba84e901f6fb09ad87c` (fresh PostgreSQL migration/single-head, Ruff, Mypy, patch whitespace, full suite, and disposable-container cleanup).

**Operator-local exact-head verification:** the same SHA passed the focused G5 regression (**1 passed in 4.57s**), Ruff, Mypy (38 source files), fresh disposable PostgreSQL migration/single-head at `0018_r7b_lifecycle_review_date`, `git diff --check`, and the full suite (**955 passed, 113 warnings in 331.30s**). The warnings are Alembic `path_separator` deprecations. The disposable container was removed and the original process `DATABASE_URL` / `TEST_DATABASE_URL` values were restored. G5 is complete; no production correction was required.

## R7-B B4.4 G6 — Accepted revise from needs_review (implementation and verification complete)

G6 is the final B4.4 regression proof and is implemented and verified in PR #113. The [G6 plan](development/historical-r7-b-b4-4-g6-needs-review-revise-plan.md) records the frozen acceptance contract, pre-edit coverage map, implementation sequence, and exact verification evidence. The regression proves accepted revise preserves `needs_review`, advances canonical pointer/version once, changes semantic content/hash, clears validation time, derives review scheduling from the pinned policy, reconstructs exact history with the D7 overlay, and keeps stale Team Experience projections out of ordinary retrieval.

**Status:** G6's bounded test-only regression is implemented and verified in PR #113. Hosted CI run [#43386762345](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43386762345) passed on exact PR head `d5b9ac9806b5af31fa337ee01cf1c9a5a7e6f6fd`: fresh PostgreSQL migration/single-head, Ruff, Mypy (38 source files), patch whitespace, full suite (**956 passed, 113 warnings**), and disposable-container cleanup. Operator-local exact-head verification on `d5b9ac9806b5af31fa337ee01cf1c9a5a7e6f6fd`: fresh disposable PostgreSQL migration reached `0018_r7b_lifecycle_review_date`; the full suite, run first and alone against that fresh database, passed **956 tests with 113 Alembic `path_separator` deprecation warnings in 292.91s**. The script restored the original process `DATABASE_URL` and `TEST_DATABASE_URL`, removed only its disposable container, and confirmed the exact branch/HEAD and clean worktree. The earlier 36-failure run did not reproduce in this isolated full-suite run; its cause remains undetermined. Local Ruff/Mypy and focused-only runs are not claimed; those checks passed in hosted CI. No production correction was required. G6's regression proof is complete. B4.4 formally closed on 2026-11-13 through PR #114; see the B4.4 integrated audit and `PLAN.md` for the closeout record.


## R7-B B5.1 — Create-with-successor candidate (PR #116; hosted verification)

**Status:** Draft PR open; exact-head hosted CI passed; local Operator verification and acceptance remain pending. The implementation is not merged.

PR [#116](https://github.com/abtn/Watch-Architecture-Rev2/pull/116) passed hosted CI run [#43407484704](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43407484704) on exact head `56fe206634875ac8b6e80f93d7190c320b80a9e0`.

- Fresh PostgreSQL migration and migration-head verification passed; head is `0018_r7b_lifecycle_review_date`.
- Ruff, Mypy, and PR patch-whitespace checks passed.
- Full suite: **961 passed, 113 warnings in 160.22s**.
- Disposable PostgreSQL container cleanup passed.
- No migration, new LearningChange operation, Task type, runtime, scheduler, dispatcher, or retrieval redesign was added.

New regressions cover successful candidate creation through the existing trusted approval path, candidate invisibility before reciprocal supersession, content-hash separation, one-pending-candidate enforcement, concurrent candidate-commit serialization, stale predecessor rejection after revise, `needs_review`/D7-due predecessor rejection, missing approval-policy review interval rejection, and replay. Hosted verification does not replace the pending local exact-head run; no merge or B5.1 closeout is claimed.


## R7-B B5.2 Retire — initial implementation verification (historical snapshot; superseded)

PR [#118](https://github.com/abtn/Watch-Architecture-Rev2/pull/118), code head `3d102d8e4a9204580bf187018c51da358aa6c121`, passed Operator-local verification against a fresh disposable PostgreSQL instance:
- Alembic upgraded to `0018_r7b_lifecycle_review_date`; one head.
- Ruff passed.
- Mypy passed (38 source files).
- Integrated test `test_b5_2_integrated_retirement_candidate_lifecycle_sequences`: 1 passed.
- Full suite: **962 passed, 113 warnings in 319.76s**.
- Disposable container was removed. The verification script completed its final exact-head and clean-worktree checks.

Hosted exact-head GitHub Actions CI run [#43456366139](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43456366139) completed successfully.

The 113 warnings are Alembic `path_separator` deprecation warnings. They did not fail the test run.

The initial PR regression proves the main ordinary-retirement, candidate-cancellation/replacement, predecessor-no-cascade, history, semantic-immutability, and replay sequences. Supplemental acceptance tests were added in test commit `1a6e704b5ee6fcf45536923401b37e258b06e34f`:
- `test_concurrent_retirements_of_one_item_commit_one_transition`
- `test_retiring_predecessor_races_candidate_commit_without_cascade`
- `test_retiring_pending_candidate_races_replacement_proposal`
- `test_competing_replacement_candidates_after_cancellation_have_one_winner`
- `test_retirement_stale_bindings_reject_without_rewriting_evidence` (six binding dimensions at both approval boundaries)
- `test_retirement_approval_idempotency_conflicts_on_different_target`
- `test_rejected_retirement_replay_keeps_disposition_after_later_retirement`
- Extended `test_b5_2_integrated_retirement_candidate_lifecycle_sequences` for accepted retirement replay after subsequent lifecycle activity.

On that exact test commit, focused B5.2 verification passed **19 tests, 100 deselected**. The full `scripts/test-disposable-postgres.ps1` run passed: Alembic upgrade and single-head check (`0018_r7b_lifecycle_review_date`), Ruff, Mypy (38 source files), and **980 tests, 113 warnings in 306.14s**. The disposable container was removed. The warnings are Alembic `path_separator` deprecations.

At the time of this initial 2026-11-13 record, supplemental concurrency, stale-binding, and replay proofs and final Operator acceptance were still pending. Those requirements were subsequently completed and accepted; the authoritative final-head evidence and disposition are recorded in the following B5.2 final verification section.


## R7-B B5.2 Retire — final verification and technical acceptance (2026-11-14)

**Implementation/test head:** `dca48969f5f104eb306092906e12aeb39a2c5352`. Operator-local verification on that exact code head passed fresh disposable-PostgreSQL migration and single-head checks at `0018_r7b_lifecycle_review_date`, Ruff, Mypy (38 source files), `git diff --check`, and the full suite (**985 passed, 113 warnings in 359.40s**). The verification script confirmed restoration of both database environment variables, removal of its disposable container, exact branch/HEAD, and a clean worktree. The 113 warnings are Alembic `path_separator` deprecations.

Exact implementation-head hosted CI passed in [run #43597709449](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43597709449). The final documentation-inclusive PR #118 head was `c7061d73350d458338611cd9a6aa1426ae476739`; exact-head hosted CI passed in [run #43601002645](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43601002645) (run #1085), including fresh PostgreSQL migration/single-head, Ruff, Mypy, patch whitespace, the full suite, and disposable-container cleanup. PR #118 was squash-merged at `dcc77b350985facdcc3ec840f499efd959f2d7bd`. The earlier documentation-inclusive head `d715a868a95a3d8e4856e0428ab678445637cf14` and run #43599132517 (run #1083) were intermediate and are retained only as historical verification.

The Operator accepted D1–D3 concurrency, stale-binding, and replay proofs; D4 verification/review; and D5 scope. The review found no blocking code findings. **B5.2 technical acceptance: APPROVED.** The earlier 2026-11-13 verification and review entries above are historical snapshots; their pending-acceptance statements were superseded by this final record. B5.3 Supersede was separately authorized on 2026-11-14; B5.4 remains gated; B6 and R7-C remain unauthorized.


## R7-B B5.3 Supersede — integrated regression and hosted verification (2026-11-14)

**Historical status at the pre-closeout checkpoint (superseded):** B5.3.1–B5.3.6 implementation, exact-head hosted/local verification, and final review were complete in PR #120. The pending-acceptance disposition below was superseded by the formal closure record at the end of this section.

- Fresh PostgreSQL migration and single-head checks passed at `0018_r7b_lifecycle_review_date`.
- Ruff, Mypy, and PR patch-whitespace checks passed.
- Full suite: **996 passed, 113 warnings in 145.56s**. The warnings are Alembic `path_separator` deprecations.
- CI disposable PostgreSQL container cleanup passed.
- No schema change or migration was added.

The B5.3.4 regressions exercise reciprocal publication across Team Experience projection/indexing, ordinary retrieval, and Task Context. They verify candidate invisibility before the predecessor's reciprocal pointer is committed, candidate visibility after the canonical commit, predecessor exclusion, invalid/cross-Team reciprocal bindings, and D7 eligibility at projection, retrieval, and Context boundaries.

The B5.3.5 regressions cover competing supersede approvals, supersede-versus-retirement serialization, accepted replay after later candidate retirement, rejected replay after a later accepted supersede, stale successor-history replay after state restoration, and idempotency conflicts. Completed-request replay uses the immutable recorded binding while reconstructing the candidate's current history and checking its immutable Team/predecessor relation.

The integrated run exposed and corrected three issues before the passing head: rejected supersede requests must preserve their lifecycle-assessment binding; stale successor-history failures must use the same durable replay path as predecessor-history failures; and the D7 Context test must use a refreshed passage after the projection is rebuilt. These corrections are included in `d39834548cfe6d1b96246e3108bd48ded103e7ff`.

**Historical remaining-work note at the earlier `d398345` checkpoint (superseded):** At that checkpoint, Operator-local sync/test, final review, and documentation closeout were still pending. The final exact-head evidence below supersedes that status.


## R7-B B5.3.6 — final exact-head verification and implementation review (2026-11-14)

**Final PR/implementation head:** `6821dba35da3fecd1540483f2e30cbff7aebcf15` on branch `r7b-b5-3-implementation-20261114`.

**Operator-local verification on the exact final head:**
- Preflight confirmed the expected repository, branch, origin, clean starting worktree, and Docker availability; the script advanced by fast-forward to the exact target head.
- `uv sync --locked` passed.
- A fresh disposable PostgreSQL container was created on a dynamically assigned localhost port. `uv run alembic upgrade head`, `heads`, and `current` passed; exactly one head was present: `0018_r7b_lifecycle_review_date`.
- `uv run ruff check core tests migrations` passed.
- `uv run mypy core` passed with no issues in 38 source files.
- `uv run pytest -q` passed: **996 passed, 113 warnings in 407.23s**. The warnings are Alembic `path_separator` deprecations.
- The disposable PostgreSQL container was removed. The script restored the original `DATABASE_URL` and `TEST_DATABASE_URL`, then confirmed the expected branch, exact HEAD, and clean worktree.

**Hosted CI on the same exact final head:** run [#1146](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43618529970) passed.

**Final implementation/scope review:** no blocking code findings. Supersede uses the existing proposal, lifecycle-assessment, trusted Operator approval, TaskRuntime, and canonical LearningCommit paths. The commit locks the Team first and both affected KnowledgeItems in ascending UUID order, rechecks exact predecessor/candidate bindings, and mutates only the predecessor. The accepted successor row and immutable `supersedes_item_id` remain unchanged. Reciprocal publication checks and D7 eligibility remain enforced. No migration, schema change, new Task/runtime/dispatcher/scheduler/authentication boundary, second canonical write path, or B5.4/B6/R7-C/R8 scope was introduced.

**Test-isolation correction included before this final head:** distillation assertions for absent LearningChange records now scope to the test's `distillation_task_id`; ingestion Event-count assertions now scope to the proposal's `task_id`. These test-only scopes prevent unrelated stale records in a reused local test database from affecting results. Production recovery and lifecycle safeguards were not weakened.

**Historical closeout boundary at the pre-acceptance checkpoint (superseded):** B5.3 implementation and verification were complete, while Operator technical acceptance and merge were pending. The final formal closure record below supersedes this checkpoint. B5.4 remained gated; B6 and R7-C remained unauthorized.


## R7-B B5.3 Supersede — formal closure (2026-11-14)

B5.3 was explicitly closed by the Operator and squash-merged in PR [#120](https://github.com/abtn/Watch-Architecture-Rev2/pull/120) at `7fbac0656f9eda9983a73dfe84fae859fd7e98f9`.

- Exact implementation/test head: `6821dba35da3fecd1540483f2e30cbff7aebcf15`; Operator-local fresh disposable-PostgreSQL verification passed (**996 passed, 113 warnings in 407.23s**), Ruff, Mypy (38 source files), migration single-head checks, cleanup, environment restoration, and exact branch/HEAD/worktree checks.
- Hosted CI run [#1146](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43618529970) passed on the exact implementation/test head.
- Documentation-inclusive PR head `2aa6cb09419feb2342dbc1d1ba38b4c1fc1394c1` passed hosted CI run [#1150](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43622220433).
- The 113 warnings are Alembic `path_separator` deprecations.
- Final implementation/scope review found no blocking code findings. The canonical supersede path changes only the predecessor; the accepted candidate row remains unchanged. Reciprocal publication and D7 eligibility remain enforced.
- Test-isolation assertions are scoped to records owned by each test Task; no production lifecycle/recovery safeguards were weakened.

**Disposition:** B5.3 is formally closed. B5.4.0 audit is complete. B5.4.1–B5.4.4 are implemented and hosted-verified; B5.4.5 hosted verification passed, while Operator-local exact-final-head verification, final review, and explicit acceptance remain pending. The B5.4 planning PR [#121](https://github.com/abtn/Watch-Architecture-Rev2/pull/121) passed hosted CI run [#1153](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43623117784) on exact documentation head `7c0dfb141e5f52dbabf532433d9de18d919f2545`. See [the B5.4 plan](development/r7-b-b5-4-integrated-regression-plan.md).


## R7-B B5.4.0 — read-only baseline and coverage audit (2026-11-14)

The remote B5.4.0 inventory is recorded in [the baseline/coverage audit](development/r7-b-b5-4-baseline-audit.md), against the exact implementation-branch base `eef7815db922984c798e95ebd91d6d5c6c87e3b0`. The documentation-only planning PR #121 was squash-merged at that SHA; hosted CI [#1155](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43634784291) passed on reconciled docs head `64682393320b3f66f7fdde1392498c9cf31ab60b`.

The audit found substantial existing B5.2/B5.3 coverage for candidate retirement/replacement, terminal retirement, supersede publication, concurrency and replay. Two bounded test-only gaps remain for a later, separately authorized checkpoint: a cohesive full `create → review → revise → revalidate → create-with-successor → supersede` history, and replay of an accepted revise approval after a subsequent lifecycle transition. The create-with-successor interpretation in the B5.4.4 generic “Create” replay row is recorded for Operator decision. No production, schema, migration, model, TaskRuntime or other architectural gap was identified by the read-only inventory.

This statement describes the remote B5.4.0 audit only: it did not access the Operator's local Windows checkout, Docker daemon, environment variables or database. The Operator subsequently completed local preflight and final B5.4.1–B5.4.3 verification, recorded below.

## R7-B B5.4.1–B5.4.3 — integrated lifecycle regression implementation (2026-11-15)

**Implementation branch:** `r7b-b5-4-implementation-20261114`
**Exact code/test head:** `145aaa2c58c10923e96d2d41d84968ff8a79fc4e`

Hosted CI run [#1166](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43690650329) passed on the exact code/test head: fresh PostgreSQL migration and single-head verification, Ruff, Mypy, patch whitespace, full pytest (**998 passed, 113 Alembic `path_separator` deprecation warnings in 194.96s**), and disposable-container cleanup.

- **B5.4.1:** Added `test_b5_4_1_complete_lifecycle_sequence_uses_existing_trusted_paths` in `tests/test_experience_distiller.py`. It proves `create → review → revise → revalidate → create-with-successor → supersede` through the existing trusted application paths. Assertions cover durable Task/LearningChange/Outcome/Event attribution, immutable history and state transitions, unchanged candidate content/link, reciprocal publication, ordinary retrieval, and Context eligibility.
- **B5.4.2:** Reuses `test_b5_2_integrated_retirement_candidate_lifecycle_sequences`; it already proves canonical pending-candidate retirement, predecessor preservation, terminal candidate state and immutable `supersedes_item_id`, release of the single-candidate slot, and replacement-candidate creation. No duplicate test or production change was needed.
- **B5.4.3:** Added `test_b5_4_3_terminal_retirement_hides_item_from_retrieval_and_context`. It uses the canonical trusted retirement path and proves the item becomes terminally retired without a successor, history records create and retire, and both retrieval and Context reject the retired item.

The local baseline preflight was separately confirmed on 2026-11-15 at `3910da29531e0ef8428a22ec4feb688d3d8be4a3`: correct branch, clean worktree, migration head `0018_r7b_lifecycle_review_date`, and Docker 29.9.2 available. Final local verification subsequently synchronized to `1d16da86bdd2e97d1b9b86dbd07622225f9e75a1`; 3 focused tests and the full suite (998 passed, 113 Alembic path_separator deprecation warnings) passed, as did Ruff, Mypy, migration checks, and Git whitespace verification. Cleanup inspection found no disposable container and both database URL environment variables empty. The final worktree is clean.

**Scope:** Test/documentation only. No production modules, migrations, schemas, models, dependencies, TaskRuntime, dispatcher, scheduler, authentication boundary, or canonical write paths changed. B5.4.4 is implemented and hosted-verified; B5.4.5 hosted verification passed. Operator-local exact-final-head verification, final review, and explicit acceptance remain pending; B6 and R7-C remain unauthorized.

Documentation-inclusive PR head \`ce58d1f2af895ff84ac27c942f5f36e14a0b80b6\` also passed hosted CI run [#1168](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43691381433): fresh PostgreSQL migration/single-head, Ruff, Mypy, patch whitespace, full pytest (**998 passed, 113 warnings in 161.18s**), and disposable-container cleanup. Operator-local exact-head verification at `1d16da86bdd2e97d1b9b86dbd07622225f9e75a1` passed: 3 focused tests, Ruff, Mypy, migration checks, and full pytest (998 passed, 113 warnings). Cleanup inspection found no disposable container, both database URL variables were empty, and the Git worktree was clean.


## R7-B B5.4.4–B5.4.5 — approval replay and hosted integrated verification (2026-11-15)

The Operator selected ordinary root creation only for the B5.4.4 Create replay row; create-with-successor later-history replay was not added as an additional mandatory case.

Added `test_original_revise_approval_replays_after_later_retirement` to `tests/test_experience_distiller.py`. It uses the trusted Operator decision path for both the revision and subsequent retirement, then replays the original revision approval. The replay must return the original Task, LearningChange, decision, Operator attribution, commit timestamp, and Outcome identity. The test captures and compares the Team lifecycle snapshot around replay; that snapshot includes LearningChanges, KnowledgeItems, Events, Outcomes, and Tasks. Existing later-history replay proofs continue to cover ordinary root Create, Revalidate, Retire, and Supersede.

The first CI attempt found a test setup error: the retirement helper had already created an approval request before the test called the decision method, so the supposedly first retirement decision was itself a replay. The test was corrected to create only the retirement proposal/assessment before issuing a fresh approval request. No production change was required.

Hosted CI [#1173](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43696425996) passed on exact code/test head `2a2f222ec43d88a38d993fe8737d54aa89f9b915`: fresh disposable PostgreSQL migration and single-head verification, Ruff, Mypy, patch whitespace, full pytest (**999 passed, 113 Alembic `path_separator` deprecation warnings in 172.04s**), and disposable-container cleanup. The full suite includes B5.4, B5.1–B5.3 lifecycle regressions, and relevant R7-B regressions.

**B5.4.5 status:** B5.4 is formally complete and closed by PR [#122](https://github.com/abtn/Watch-Architecture-Rev2/pull/122), merged at `29c954fe8685e0a5ddb9b205277a28b1a158c57e`. Its final local/hosted verification and Operator acceptance are recorded in the B5.4 closeout above and `PLAN.md`. No production modules, migrations, schemas, models, dependencies, runtime, dispatcher, scheduler, authentication boundary, or canonical write paths changed.


## R7-B B6 — legacy lifecycle hardening (COMPLETE — PR #124 merged 2026-11-16)

**Operator-approved scope and disposition:** B6 was limited to regression proofs for legacy lifecycle reconstruction and retirement. The implementation is test-only; no production code, migration, schema, dependency, or runtime boundary changed. The Operator explicitly accepted B6 after reviewing the exact-head local and hosted verification evidence.

**Regression proofs added:**
- `test_legacy_review_event_with_unique_state_match_is_applied` in `tests/test_learning_history.py`: a pointerless legacy review Event is applied when its item/version/review-date evidence identifies one unambiguous history node. The existing ambiguous-match rejection remains covered.
- `test_repeated_legacy_review_and_revalidation_cycles_reconstruct_in_order` in `tests/test_learning_history.py`: repeated review/revalidation cycles reconstruct in history order.
- `test_b6_legacy_create_root_with_backfilled_pointer_can_be_retired` in `tests/test_experience_distiller.py`: a post-0015 legacy-root/backfilled-pointer representation is retired through the existing trusted proposal, assessment, Operator approval, LearningCommitService, and TaskRuntime path. The proof checks immutable snapshot preservation, pointer advancement, history reconstruction, and replay without duplicate durable effects.

The actual 0014 → 0015 migration remains covered by the existing populated migration tests. The B6 retirement integration test separately reproduces the post-backfill row representation for the trusted lifecycle path; it does not claim to rerun the migration itself.

**Exact implementation/test head:** `485db7f91fab0a0d17e32fdbb470ee10f63fe07a` on `r7b-b6-legacy-lifecycle-hardening-20261115`.

**Operator-local verification on that exact head:**
- `uv sync --locked` passed.
- Fresh disposable PostgreSQL migration reached the single head `0018_r7b_lifecycle_review_date`; Alembic current/head verification passed.
- `uv run ruff check core tests migrations` passed.
- `uv run mypy core` passed with no issues in 38 source files.
- `uv run pytest -q` passed: **1,002 passed, 113 warnings in 356.84s**.
- The 113 warnings are Alembic deprecations for the unset `path_separator` configuration; they did not fail checks.
- The disposable PostgreSQL container was removed, database environment variables were restored, and exact HEAD/clean-worktree checks passed.

**Hosted verification:** GitHub Actions [run #1218](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43733711342) passed on the exact implementation/test head, including fresh PostgreSQL migrations and single-head verification, Ruff, Mypy, patch whitespace, and the full test suite.

**Review and closure:** PR [#124](https://github.com/abtn/Watch-Architecture-Rev2/pull/124) contained only `tests/test_learning_history.py` and `tests/test_experience_distiller.py` (230 additions, no deletions). The Operator accepted B6 on 2026-11-16. The PR was merged with a merge commit—not squash-merged—at `419312bc678901e2d22179313e6285086bee42da`. Local `main` was subsequently fast-forwarded to that exact merge commit and verified clean. No R7-C or R8 work was included.

## RW-1 — world-memory schema and EvidenceLink implementation (PR #128; 2026-11-16)

**Disposition:** implementation PR [#128](https://github.com/abtn/Watch-Architecture-Rev2/pull/128) was merged to `main` at `7213a17e5ae96c3cae22ec1082af05d47b9c0d1d`. The final PR code/test commit was `aa947983fc72f771946ebf5b0d9a781aba80d7f3`; its parent was `7dfa57f37e71a739d44085fc2268e849212fbe9b`. Migration `0019_rw1_world_memory` is included. This record documents implementation and local verification. Formal Operator acceptance was subsequently recorded on 2026-11-18 within the documented physical schema/ORM/migration boundary; see the RW-1 formal disposition record at the end of this file.

**Operator-local verification (reported from the local Windows checkout):**
- The local branch HEAD at test time was `7dfa57f37e71a739d44085fc2268e849212fbe9b`, with one unstaged change in `tests/test_rw1_schema_migration.py`: removal of an unused `original =` assignment from a query call.
- That one-line correction is exactly the change committed in final PR code/test commit `aa947983fc72f771946ebf5b0d9a781aba80d7f3`. The tested working-tree content therefore matches the final PR code/test tree, but the Git HEAD used for the run was the parent commit, not `aa947983`. Do not describe this as a test run whose HEAD was `aa947983`.
- Fresh disposable PostgreSQL migration to `0019_rw1_world_memory` passed. The disposable container was removed; no persistent database was used.
- Ruff passed.
- Mypy passed: 38 source files.
- Focused migration tests passed: **7 passed**.
- Full test suite passed: **1,013 passed**.
- The full suite reported **130 Alembic `path_separator` deprecation warnings**; these were warnings, not test failures.
- `git diff --check` passed.

**Hosted CI:** GitHub Actions [run #1247](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43901592622) ran on the exact final PR code/test commit `aa947983fc72f771946ebf5b0d9a781aba80d7f3` and completed successfully. Its disposable PostgreSQL migration, Alembic single-head verification, Ruff, Mypy, patch-whitespace check, and full test suite all passed. This is exact-SHA hosted verification; it is separate from the Operator-local run above.

**Scope and boundary:** the PR implements the accepted RW-1 physical design only. It does not implement RW-2–RW-5, R7-C, persistent-database operations, newsroom scored execution, a new runtime/scheduler/authentication path, or provider changes. Merge and local verification did not themselves constitute formal Operator acceptance; the separate disposition is recorded below.


## RW-1 schema-level negative-test follow-up (PR #132; 2026-11-17)

Test-only PR [#132](https://github.com/abtn/Watch-Architecture-Rev2/pull/132) extends `tests/test_evaluations.py` with 16 parameterized PostgreSQL negative cases covering:

- Thread status and Hypothesis status/confidence CHECK constraints.
- EvidenceLink subject and source exclusivity, including missing, dual, and kind/column-mismatch combinations.
- ConfidenceChange cause shape and rejection of unsupported cause kinds.
- Same-Team EvidenceLink Evaluation subject, Hypothesis subject, and originating Task foreign keys.

The exact test nodes are listed in the RW-1 proposal §8 and the RW implementation proof matrix.

**Hosted exact-head verification:** GitHub Actions [run #1269](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44087840152) passed on `61fa0a214e05993637695e75d8aa019449fc540d`:
- Fresh disposable PostgreSQL migration and Alembic single-head/current verification passed.
- Ruff, Mypy, and PR patch-whitespace checks passed.
- Full suite: **1,029 passed, 130 warnings in 229.32s**. The warnings are existing Alembic `path_separator` deprecations.
- The disposable PostgreSQL container and network were removed successfully.

**Scope:** tests only. No production code, ORM model, migration, schema, provider, runtime, or persistent database changed. Operator-local exact-head verification also passed on exact head `61fa0a214e05993637695e75d8aa019449fc540d`: disposable PostgreSQL migration/current-head checks, Ruff, Mypy (38 source files), 31 focused tests, and full suite (**1,029 passed, 130 existing Alembic deprecation warnings**). The disposable container was removed and environment variables restored. The branch was subsequently updated with `main` after PR #133 merged; current PR #132 head is `3c77a52af6b4fc619b6274fadabb97f3738248c5`. Hosted CI run [#1309](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44265244934) passed on exact head `3c77a52af6b4fc619b6274fadabb97f3738248c5`; disposable PostgreSQL migrations, Alembic single-head verification, Ruff, Mypy, patch whitespace, and the full test suite all completed successfully. Operator-local verification on updated exact head `3c77a52af6b4fc619b6274fadabb97f3738248c5` now passed: fresh disposable PostgreSQL migration to `0019_rw1_world_memory`, single-head/current verification, 31 focused Evaluation tests, Ruff, Mypy (38 source files), full suite (**1,082 passed, 130 Alembic `path_separator` deprecation warnings**), and `git diff --check`. The disposable container and anonymous volume were removed; follow-up confirmed both database URL environment variables are empty, the exact branch and HEAD are intact, and the worktree is clean. The script's final environment-equality assertion reported a mismatch after cleanup, so exact restoration of the pre-run variable state is not claimed. The Operator formally accepted RW-1 on 2026-11-18 within the documented physical schema/ORM/migration boundary. The earlier checks close the schema-level negative-test coverage gap on their exact SHA; they do not authorize RW-2 or establish that any persistent database has passed migration validation.


## PR #133 — offline Experiment A canonical-fixture contract (2026-11-18)

PR [#133](https://github.com/abtn/Watch-Architecture-Rev2/pull/133) adds an offline canonical-fixture contract for the accepted Experiment A research baseline. Its scope is limited to the canonical fixture JSON Schema, closed evidence-assessment and RW-3 model-output schemas, flat and decision-structured JSON renderers, Representation Invariant #7 multiset-equivalence assertions, and fixtures RW3-03, RW3-13, and SP-01. The PR adds no production code, migration, provider call, database access, or experiment execution.

**Final PR head and merge:** `82d5d618174c54d7f9946ebeda3b279b89f851b1` on branch `research/experiment-a-canonical-fixtures`; PR #133 was merged at `77337f8a68454078ab154596228946acdd148fb8`.

**Hosted CI:** GitHub Actions [run #1307](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44263407392) completed successfully on the final PR head `82d5d618174c54d7f9946ebeda3b279b89f851b1`. The standard CI workflow passed its disposable PostgreSQL migration/single-head checks, Ruff, Mypy, whitespace check, and full test suite.

**Earlier Operator-local verification record:** the recorded transcript is for earlier commit `51c24c0d4d29229ead57e8f06f6edd04a457d7be`, not the final PR head. It reported a disposable PostgreSQL migration to `0019_rw1_world_memory`, Ruff, Mypy across 38 source files, and **1,057 passed** with 130 existing Alembic deprecation warnings; the disposable container was removed, database URL variables were restored, and the worktree was clean. This evidence is retained with its original SHA and is not represented as a local run on the final PR head.
The 130 warnings are existing Alembic path_separator deprecation warnings: 36 from tests/test_r7b_assessment_migration.py, 65 from tests/test_r7b_history_migration.py, 17 from tests/test_rw1_schema_migration.py, and 12 from tests/test_team_experience_projection_migration.py. They did not fail the suite. They are recorded as existing maintenance debt; this research-artifact PR does not change Alembic configuration.

**Boundary:** PR #133 is merged. Its passing checks establish only the offline fixture/schema/rendering contract at the exact SHA above. They do not establish that Experiment A has been run, that RWN-01 scored runs are authorized, or that RW-1 has been formally accepted. No provider/model calls, persistent database access, RW-2/RW-3 implementation, Experiment A execution, or scored newsroom runs are authorized by this PR.


## RW-1 formal disposition — 2026-11-18

**Operator disposition: ACCEPT.** RW-1 is formally accepted within the documented physical schema, ORM, relational-ownership, and migration boundary described in the RW-1 physical design proposal and implementation proof record. This acceptance recognizes the merged implementation and the recorded exact-head verification evidence; it does not expand the accepted scope.

The acceptance does not waive the application-level obligations assigned to later slices, including quote/Snapshot validation, Signal and Team/Snapshot eligibility, confidence-cause semantics and append-only history, competing-Hypothesis behavior, lifecycle transitions and Events, atomic proposal commit/rejection, replay, concurrency, initial-confidence commit-path proofs, and evidence-driven touch time. These remain binding proof obligations in their assigned RW-2–RW-5 slices.

No persistent database was inspected or migrated. Disposable PostgreSQL verification does not establish the state or migratability of a persistent database. The local verification record also retains its qualification: the script's final environment-equality assertion reported a mismatch after cleanup, so exact restoration of the pre-run environment-variable state is not claimed.

This disposition does not authorize RW-2–RW-5, R7-C, provider/model calls, persistent-database operations, Experiment A execution, or scored RWN-01 runs. Each remains subject to its own explicit gate. PR #132 (test-only schema-negative proofs) was squash-merged on 2026-11-18 at `a16a931ea79e915323447a1379cd0d9fe7063fb8`. PR #131 (documentation reconciliation, including the PowerShell local sync/test script guide) was squash-merged on 2026-11-18 at `db5f19928f0a853df244da465e50b26fa848309d`. These merges do not expand the RW-1 acceptance boundary or authorize any separately gated work.


## RW-2 hosted CI verification — 2026-11-18

Draft PR [#134](https://github.com/abtn/Watch-Architecture-Rev2/pull/134), branch `rw-2-operator-reasoning-commit-20261118`, passed hosted GitHub Actions run [#1355](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44308179367) on implementation/test head `c990c702cad39558b17819cb4970462e11aedfb1`. A later README-only commit advanced the PR to `d5bc764b8196cbed1bff1681fa8b55a88f8cfb83`; hosted CI run [#1357](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44313224977) passed on that exact current head.

- Locked dependency installation — passed.
- Fresh disposable PostgreSQL migration to `0019_rw1_world_memory` — passed.
- Alembic single-head/current verification — passed.
- Ruff — passed.
- Mypy — passed.
- Pull-request patch whitespace check — passed.
- Full suite — **1,103 passed, 130 existing Alembic deprecation warnings**.

The RW-2 tests cover exact quote/hash/offset validation, Signal/Outcome source eligibility, Team/Thread ownership, initial `low` confidence, evidence-caused ConfidenceChanges, legal Hypothesis transitions, competing Hypotheses, mixed/all-invalid proposal batches, atomic rollback, Task/proposal replay, concurrency, touch-time rules, and interrupted Task recovery.

This was hosted CI on a fresh disposable database. It did not inspect or migrate a persistent database and made no provider/model calls.

### Programmer-local verification — exact tested tree `9860281eff7e79c2a720df4b3d899884376f0b3e`

Programmer-local Windows verification passed:

- Fresh disposable PostgreSQL migration; Alembic reported exactly one head, `0019_rw1_world_memory`.
- Focused RW-2 tests — **21 passed**.
- Ruff — passed.
- Mypy — no issues in 39 source files.
- Full test suite — **1,103 passed**.
- `git diff --check` — passed.
- Disposable PostgreSQL container removed; `DATABASE_URL` and `TEST_DATABASE_URL` restored; branch/HEAD unchanged and worktree clean at the end of the run.
- The run emitted 130 existing Alembic `path_separator` deprecation warnings; no test failures resulted.

The local verification was performed on `9860281eff7e79c2a720df4b3d899884376f0b3e`. The current PR head `d5bc764b8196cbed1bff1681fa8b55a88f8cfb83` is a later README-only commit; implementation and test code are unchanged. Hosted CI run #1357 passed on that exact current head, including the full suite (**1,103 passed**). The PR remains draft and unmerged. These results do not establish formal RW-2 acceptance.


## RW-2 formal acceptance and exact-head verification — 2026-11-18

**Operator disposition: ACCEPT.** RW-2 is formally accepted within the bounded deterministic, host-invoked Operator reasoning commit path defined in §3 of the [RW implementation plan](development/rw-implementation-plan.md). This acceptance is based on the corrected exact implementation/test head `a8f453dec7a4668c91fd4df113bf597c1751dac8`, the two regression proofs below, and successful Programmer-local and hosted verification. It does not authorize RW-3–RW-5, R7-C, persistent-database access, provider/model calls, or scored newsroom execution.

### Correctness findings and regression proofs

1. **Cross-Thread Hypothesis supersession:** the commit validator now requires an existing successor Hypothesis to belong to the immutable Task request's target Thread. A PostgreSQL regression test proves that a successor in another Thread is rejected, both Hypotheses remain active, and no supersession Event/state transition is written.
2. **Creation-time confidence validation:** terminal validation checks the immutable `hypothesis_created` Event's initial `low` confidence claim and verifies the created row's expected Team/Thread ownership. It does not incorrectly require the mutable Hypothesis row to remain `low`.
3. **Deterministic interleaving:** a PostgreSQL regression test pauses the creator Task before terminal finalization, executes a second valid Operator Task that raises the new Hypothesis confidence to `moderate`, then resumes the creator. Both Tasks finalize successfully.

The two original P1 review findings are resolved. These proofs are in `tests/test_world_memory.py`.

### Programmer-local Windows verification — exact head `a8f453dec7a4668c91fd4df113bf597c1751dac8`

The Programmer ran the verification script on the corrected exact head. The transcript confirms:

- Fast-forward from `d5bc764` to the expected exact SHA; no rebase or reset.
- `uv sync --locked` passed.
- Fresh disposable PostgreSQL started on a dynamically assigned host port; migration completed.
- Alembic reported exactly one head and current revision `0019_rw1_world_memory`.
- Focused RW-2/world-memory tests: **23 passed in 4.80s**.
- Ruff passed.
- Mypy passed with no issues in 39 source files.
- Full suite: **1,105 passed in 356.18s**.
- `git diff --check` passed.
- Disposable container `watch-rw2-verify-c2b9f6e1bb00` was removed.
- Final branch was `rw-2-operator-reasoning-commit-20261118`; final HEAD was exactly `a8f453dec7a4668c91fd4df113bf597c1751dac8`; worktree was clean.
- The script reported its final success line. The supplied output is consistent with successful environment restoration and cleanup.
- The full suite emitted 130 existing Alembic `path_separator` deprecation warnings; they were warnings, not failures.

### Hosted exact-head verification

GitHub Actions [run #1359](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44322369751) completed successfully on exact head `a8f453dec7a4668c91fd4df113bf597c1751dac8`:

- Locked dependency installation — passed.
- Fresh disposable PostgreSQL migration and Alembic single-head/current verification — passed.
- Ruff — passed.
- Mypy — passed.
- PR patch whitespace check — passed.
- Full suite — **1,105 passed**, with 130 existing Alembic deprecation warnings.
- Hosted disposable PostgreSQL service/network cleanup — passed.

### Scope and merge disposition

RW-2 adds no schema migration. Its Task business writes remain limited to Hypothesis, EvidenceLink, and ConfidenceChange; Event and Outcome remain Kernel/TaskRuntime side effects. SignalDisposition/triage remain RW-4; Thread-summary/retrieval projections remain deferred; Artifact/Consultation source rows remain staged until their canonical entities exist.

This acceptance closes RW-2 only. PR [#134](https://github.com/abtn/Watch-Architecture-Rev2/pull/134) was squash-merged to `main` on 2026-11-18 at merge commit `601f7816eaa51495d7d40d4b9d32d846122b4a59`. The tested documentation-inclusive PR head was `61071de2e0c2cce3e33313b2bae73d3e7296a002`; hosted CI run [#1361](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44326093630) completed successfully on that exact head. RW-3 is the next proposed slice and requires a separate explicit authorization.


---

## CG-01 bounded technical run — conversation-preserved record (2026-11-28)

**Record status:** execution observed; behavioral test passed; overall protocol disposition **INCONCLUSIVE — evidence/authorization record incomplete**. This is not a formal CG-01 PASS or scenario closeout.

### Run identity and frozen inputs

| Field | Recorded value |
|---|---|
| Run ID | `R8IT-CG01-20261128T1812Z-01` |
| Scenario / attempt | `CG-01` / 1 |
| Run type | `authorized-local-technical-run`; the execution action is observed, while the separate textual confirmation record is qualified below |
| Repository | `abtn/Watch-Architecture-Rev2` |
| Tested source SHA | `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4` |
| Checkout state | Detached HEAD; clean worktree reported immediately before execution |
| Scenario/proof contract | PR #223 merge `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2` |
| Result-recording protocol | PR #224 merge `6c9732b41f3a701ecb11ce2b4bbab7a6e40badc4` |
| Disposable runner | PR #225 merge `b5d6a79c85e30f0dd41ed40b5c86e3fb7a60e001` |
| Identity-manifest instrumentation | `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| Test node | `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence` |
| Command | Exact multiline invocation shown immediately below this table |
| Evidence location supplied by Operator | `C:\Users\ABTN\Desktop\Watch-R8-Evidence\CG-01` |

The Run ID was assigned before execution. Exact UTC start/end timestamps were not captured.
```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence",
    "-s"
  )
```
 The explicit run-specific authorization phrase requested in the conversation was not separately supplied as text; the Operator subsequently executed the exact bounded command after receiving the run-specific execution instruction. Preserve this as an authorization-record qualification rather than silently treating the missing textual confirmation as present.

### Environment recorded after execution

- OS: Microsoft Windows 11 Pro, version `10.0.26300`, build `26300`.
- PowerShell: `7.6.6`.
- Python: `3.12.12`.
- uv: `0.9.9 (4fac4cb7e 2025-11-12)`.
- Docker: `29.9.3`, build `5457199`.
- PostgreSQL image digest is pinned above; the exact PostgreSQL server patch version was not captured.
- Runner output states that bootstrap administrator variables were used for provisioning, `DATABASE_URL` was configured for `watch_migrator` during Alembic CLI migrations, and `watch_owner`, `watch_migrator`, and read-only `watch_runtime` were provisioned.
- Effective `session_user`, `current_user`, and observed Alembic role were not queried/captured. The effective identity is therefore not independently established.
- `uv run alembic upgrade head` succeeded. Exact `alembic current` and `alembic heads` output/revision values were not captured.
- Exact UTC start/end times and elapsed runner duration were not captured. The pytest-reported duration was 2.15 seconds.

### Conversation-captured execution output

The following is preserved from the Operator's pasted terminal output in this conversation. It is a conversation-captured record, **not** an original PowerShell transcript file. The local file named `CG-01-console-output.txt` is an Operator-created summary and must not be represented as the raw transcript.

```text
> docker run -d --name watch-local-test-0ddee6abf3 -e POSTGRES_DB=watch_local_disposable -e POSTGRES_USER=watch_test -e POSTGRES_PASSWORD=watch_test_only -p 127.0.0.1::5432 pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f
dd6a6d3c42e90fb41118e16bb28547c7636b0cf1817c77120d7a6697c01dfb8e
Disposable container: watch-local-test-0ddee6abf3
DATABASE_ADMIN_URL and TEST_DATABASE_URL use the isolated bootstrap administrator.
DATABASE_URL uses watch_migrator for Alembic CLI migrations.

> uv run python scripts/provision_database_roles.py
Provisioned watch_owner, watch_migrator, and read-only watch_runtime for fresh database 'watch_local_disposable'.

> uv run alembic upgrade head

> uv run ruff check core tests migrations
All checks passed!

> uv run mypy core
Success: no issues found in 45 source files
Running targeted pytest selection: tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence -s

> uv run pytest -q tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence -s
```

The test emitted the following identity manifest, preserved verbatim:

```text
R8_IDENTITY_MANIFEST={"identities": {"commit_event_ids": ["ce71b88a-a906-4a2b-9552-bb3776a751cd"], "completion_event_ids": ["0b984e90-5ab0-42f2-ab9e-fb4141cc175e"], "durable_outcome_ids": ["225e548c-0c26-44a5-90b5-c622c5754b2d"], "evidence_link_id": "a5fe04c5-b371-4da3-a90c-1713954c4f62", "hypothesis_id": "3aeae596-c523-46ab-a30b-f89e0530c7a4", "operator_request_idempotency_key": "29e903c9-1f2c-4586-93db-9b63804eea08", "operator_task_id": "4f509c17-155e-561b-b206-f98246e92274", "outcome_id": "225e548c-0c26-44a5-90b5-c622c5754b2d", "preexisting_thread_id": "b94f27ed-2291-4817-abde-07c6ed41412f", "request_event_ids": ["848d91de-772f-49e5-9058-93690ab27a88"], "signal_id": "e99587bc-f060-4b66-9343-90ef003cf395", "snapshot_hash": "sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "snapshot_ref": "snap://sha256/3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "source_task_id": "419b9cb2-ed63-440c-8865-352e5cd6cf00", "team_id": "e8d3941b-4be4-443a-9f1e-6fe86b224ce8", "team_policy_id": "e11d9387-033e-41a7-a71c-10b89de863c7"}, "observations": {"commit_event_count": 1, "completion_event_count": 1, "confidence_change_count": 0, "evidence_link_count": 1, "first_result_committed_count": 2, "first_result_status": "done", "replay": true, "replay_outcome_id": "225e548c-0c26-44a5-90b5-c622c5754b2d", "replay_task_id": "4f509c17-155e-561b-b206-f98246e92274", "request_event_count": 1, "team_experience_after_commit": 0, "team_experience_after_replay": 0, "team_experience_before": 0}, "scenario": "CG-01"}
```

The remaining pasted output was:

```text
.
1 passed in 2.15s
Disposable PostgreSQL verification completed successfully.
All tracked database and role-bootstrap environment variables restored exactly.
Removing disposable container and its anonymous volumes...
watch-local-test-0ddee6abf3
Verified disposable container and all attached anonymous volumes are removed.
```

### Expected-versus-observed evidence

| Evidence | Expected by CG-01 | Observed in supplied output | Assessment |
|---|---|---|---|
| Targeted test | Frozen CG-01 node passes | `1 passed in 2.15s` | PASS |
| Static checks | Ruff and Mypy pass | Ruff passed; Mypy passed for 45 files | PASS |
| Database setup | Fresh disposable PostgreSQL; roles provisioned; migrations succeed | Container created; three roles provisioned; `alembic upgrade head` returned successfully | PASS, with exact migration revision unrecorded |
| First operation | Operator Task reaches terminal done state | `first_result_status=done`; first-result committed count 2 | PASS as emitted by test manifest |
| Request Event | Exactly one | `request_event_count=1`; one request Event ID | PASS |
| Commit Event | Exactly one | `commit_event_count=1`; one commit Event ID | PASS |
| Completion Event | Exactly one | `completion_event_count=1`; one completion Event ID | PASS |
| Hypothesis | One low-confidence active Hypothesis | The selected test passed; the manifest records one Hypothesis ID. The emitted manifest does not independently serialize its confidence/status fields | PASS by test assertion; no separate row snapshot |
| EvidenceLink | Exactly one | `evidence_link_count=1`; one EvidenceLink ID | PASS |
| ConfidenceChange | Zero duplicate/unexpected rows for this path | `confidence_change_count=0` | PASS |
| Exact replay | Replay recognized; same Task and Outcome identities | `replay=true`; replay Task and Outcome IDs equal first-operation IDs | PASS |
| Team Experience | Zero before operation, after commit, and after replay | All three manifest counts are zero | PASS |
| Cleanup | Container and attached anonymous volumes absent | Runner explicitly verified both removed | PASS |
| Environment restoration | Tracked variables restored exactly | Runner explicitly reported exact restoration | PASS, as reported by runner |
| Effective database identity | Observe `session_user`, `current_user`, and Alembic role | Not captured | NOT OBSERVED |
| Exact Alembic revision | Record current/head revision | Upgrade succeeded, but current/head values not captured | NOT OBSERVED |
| Raw transcript integrity | Preserve original raw log and checksum | Only conversation-captured output and a separately authored local summary are available | NOT OBSERVED as original raw transcript |
| Authorization reference | Explicit run-specific authorization record | Exact command was executed after run-specific instruction; separate textual confirmation is absent | QUALIFIED / NOT FULLY RECORDED |

### Generated identity manifest

The manifest above records the Team, pre-existing Thread, Signal, Snapshot, source Task, Operator Task, Outcome, Hypothesis, EvidenceLink, request/commit/completion Event IDs, and idempotency key. The Snapshot hash is `sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`.

Do not treat the manifest as independent SQL inspection: it is emitted by the selected test after its assertions and replay checks.

### Local evidence files reported by the Operator

The Operator created the directory `C:\Users\ABTN\Desktop\Watch-R8-Evidence\CG-01`. The reported files were:

- `CG-01-console-output.txt` — 708 bytes; SHA-256 `5FE28A60D3D3785E44E23115668081F49731C036030860344665EAD02BE3CAA4`. The displayed content is a manually prepared summary, not a raw transcript.
- `CG-01-run-metadata.txt` — 410 bytes at the last reported directory listing. The file was created before the environment version commands were run; its final contents were not shown or reverified after those values were collected.

These local paths and checksums are Operator-reported and were not independently read from the repository runner environment.

### Disposition and limitations

**Overall disposition: INCONCLUSIVE (EVIDENCE / OBSERVABILITY), with an authorization-record qualification.** The targeted test and all reported behavioral assertions passed. The complete protocol PASS criteria are not met because effective database identities, exact Alembic current/head revisions, exact run timestamps, and an original raw transcript/checksum were not captured. The run is not classified as a behavioral FAIL.

No rerun is proposed to reconstruct historical evidence. The disposable database was removed, and recreating it would be a new attempt requiring a new Run ID and separate explicit authorization.

This run does not prove configured-source intake, Thread creation, retrieval/Context, retained-experience use, treatment comparison, scoring, production host/runtime identity, or R8 readiness. C-01 has not been executed or authorized. Project state remains Pre-R8-ready.


---

## C-01 bounded technical run — execution record (2026-11-29)

**Record status:** authorized bounded technical execution; targeted scenario and static checks passed; overall result-recording protocol disposition **INCONCLUSIVE — EVIDENCE / OBSERVABILITY**. The raw transcript does not contain the required manifest line, and no sanitized human-readable excerpt was supplied. This is not a behavioral test failure or formal R8 acceptance.

### Run identity and frozen inputs

| Field | Recorded value |
|---|---|
| Run ID | `R8IT-C01-20261129T080231Z-01` |
| Scenario / attempt | `C-01` / 1 |
| Run type | `authorized-local-technical-run` |
| Repository | `abtn/Watch-Architecture-Rev2` |
| Tested source SHA | `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` |
| Checkout state | Detached HEAD; clean worktree verified before execution |
| Scenario/proof contract | PR #223 merge `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2` |
| Result-recording protocol | PR #224 merge `6c9732b41f3a701ecb11ce2b4bbab7a6e40badc4` |
| Runner identity observation | PR #231 merge `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| PostgreSQL server | `16.16` |
| Test node | `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update` |
| Evidence directory | `C:\Users\ABTN\Desktop\Watch-R8-Evidence\C-01` |
| Raw transcript | `R8IT-C01-20261129T080231Z-01-transcript.txt` (4,918 bytes) |
| Sanitized human-readable excerpt | Not supplied in the evidence provided for this record |
| Transcript SHA-256 | `5B093FAF46669B58CF4CA4D86F4F49E70065C15AD4C270C2CBDF0C8B799ED57D` |

Exact command executed:

```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update",
    "-s"
  )
```

### Authorization and environment

The Operator explicitly authorized C-01 execution in the conversation before the run. The exact source SHA, run ID, command, immutable image digest, and evidence directory are recorded above.

- OS: Microsoft Windows 11 Pro, version `10.0.26300`, build `26300`. The initial `Get-ComputerInfo` projection labeled the product as Windows 10 Pro; the subsequent authoritative `Get-CimInstance Win32_OperatingSystem` observation returned Microsoft Windows 11 Pro. Record the CIM result.
- PowerShell: `7.6.6`, Core edition.
- Python: `3.12.12`.
- uv: `0.9.9 (4fac4cb7e 2025-11-12)`.
- Docker Engine: `29.9.3`, build `5457199`; Docker Desktop `4.99.0 (245822)`.
- PostgreSQL server: `16.16` (Debian `16.16-1.pgdg12+1`).
- UTC start: `2026-11-29T08:02:32.0082075Z`.
- UTC end: `2026-11-29T08:02:49.0871082Z`.
- Elapsed wall time from recorded timestamps: approximately 17.08 seconds.
- Alembic head/current: both `0020_rw4_task_identity`.

Observed connection identities, captured by live queries:

| Connection | `session_user` | `current_user` | Server |
|---|---|---|---|
| Migration (`DATABASE_URL`) | `watch_migrator` | `watch_migrator` | PostgreSQL 16.16 |
| Test (`TEST_DATABASE_URL`) | `watch_test` | `watch_test` | PostgreSQL 16.16 |

The exact emitted observations were:
```text
MIGRATION_DATABASE_ROLE_OBSERVATION=["watch_migrator", "watch_migrator", "PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 12.2.0-14+deb12u1) 12.2.0, 64-bit"]
TEST_DATABASE_ROLE_OBSERVATION=["watch_test", "watch_test", "PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 12.2.0-14+deb12u1) 12.2.0, 64-bit"]
```

### Exact execution output and identity manifest

- Disposable PostgreSQL container created successfully using the immutable image digest.
- Role provisioning succeeded for `watch_owner`, `watch_migrator`, and read-only `watch_runtime`.
- `uv run alembic upgrade head` succeeded.
- Alembic head/current equality verified.
- Ruff: `All checks passed!`
- Mypy: `Success: no issues found in 45 source files`.
- Targeted pytest: **1 passed in 2.11s**.
- PowerShell runner exit code: `0`.

The following `R8_IDENTITY_MANIFEST` line is preserved verbatim from the Operator-pasted execution output. It is generated by the selected test and is not independent SQL inspection:

```text
R8_IDENTITY_MANIFEST={"identities": {"configured_origin_url": "https://news.example.test/feed/e7a7f9d8-bcd2-4e0a-89ad-47a0c702c7e5", "evaluation_task_id": "fcf44f01-179b-5a0b-a07c-935cf6478ceb", "evidence_link_id": "2675a6b7-8b1a-4c96-9f8f-420255c3eb37", "hypothesis_id": "2c161842-8f7d-4b8d-8322-3c5bdaade40d", "objective_id": "866f190e-9765-44f1-9ada-1ff981877ee8", "operator_event_ids": ["45c2d4a6-6e25-4cc4-a5fe-0e041f80377e", "82ef17ab-e455-4e7f-b7dd-77e28281f7d4", "92b4d3ee-b7e3-4ab0-992b-de05933ad336", "e3d55fe0-6d64-401f-b067-03489f1f07c9", "3480fe71-01bb-4f13-b706-55c4a246325f", "f0f7cfc5-2c10-4b98-a991-e556a59b8846"], "operator_outcome_id": "48fb9712-d0a5-4bd2-b4a5-2dad3d0f6a1b", "operator_request_idempotency_key": "c68b61d8-f60a-4180-a7fd-d97633085720", "operator_task_id": "3bc96c79-bca9-59c2-8437-6a75274b862b", "plan_action_id": "ee7270d0-bfca-54e9-8b01-9486d6cdb98b", "plan_event_id": "b46d8c5f-1cad-47cb-a8f6-834b49c8cebe", "plan_event_ids": ["fddb042a-e525-4336-be25-bb37a683c409", "b46d8c5f-1cad-47cb-a8f6-834b49c8cebe", "b30cd0ed-c7de-4a98-b533-ed223716d001"], "plan_id": "3be93565-fc7a-41e2-adba-6a99b67170e0", "plan_task_id": "c03f8964-23e2-4128-bb22-d12a18dad5e2", "preexisting_thread_id": "29afd3e5-febb-4911-8dd4-d7c39dde5cd9", "signal_id": "caa51bf8-3501-469b-86ef-6a4b6d38d775", "snapshot_hash": "sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "snapshot_ref": "snap://sha256/3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "source_event_ids": ["042634e6-496f-4a97-a35c-d6cfddd1a825", "5609479f-9ad4-4b05-88b7-07846fda718a", "b11a81d4-fc1e-4592-8b90-10fb251cea01"], "source_outcome_id": "5b689e9a-132a-4a3b-8fcd-bb6bf41b2913", "source_task_id": "b416ccf5-1515-44fe-b218-36e2c149a7c0", "strategy_event_id": "0c53e6b6-98f0-4431-8e16-2d607de45242", "strategy_event_ids": ["82085b02-cc18-4dc4-a42c-5adc4a3346b3", "0c53e6b6-98f0-4431-8e16-2d607de45242", "22225f7b-ed6c-4249-a80c-ce69b3251450"], "strategy_task_id": "f4563277-81ed-4b86-9300-3987a8ccb75d", "team_id": "45b8e2dc-1aab-4745-9b79-645bef552d5a", "team_policy_id": "853e9652-5522-4213-9e67-c3a0437caaed"}, "observations": {"fake_fetcher_request_count": 1, "fake_fetcher_request_origins": ["https://news.example.test/feed/e7a7f9d8-bcd2-4e0a-89ad-47a0c702c7e5"], "fake_fetcher_request_source_types": ["rss"], "intake_event_count": 1, "operator_commit_event_count": 1, "operator_completion_event_count": 1, "operator_confidence_change_count": 0, "operator_confidence_change_count_after_replay": 0, "operator_evidence_link_count": 1, "operator_outcome_count": 1, "operator_replay": true, "operator_request_event_count": 1, "operator_task_status": "done", "plan_terminal_status": "done", "replay_outcome_id": "48fb9712-d0a5-4bd2-b4a5-2dad3d0f6a1b", "replay_task_id": "3bc96c79-bca9-59c2-8437-6a75274b862b", "source_task_completed_event_count": 1, "source_task_status": "done", "strategy_terminal_status": "done", "team_experience_after_intake": 0, "team_experience_after_operator_update": 0, "team_experience_after_replay": 0, "team_experience_before": 0}, "scenario": "C-01"}
```

### Expected-versus-observed evidence

| Evidence | Expected | Observed | Assessment |
|---|---|---|---|
| Exact source | Frozen executable SHA and clean detached checkout | SHA matched exactly; clean worktree verified | PASS |
| Disposable PostgreSQL | Immutable image; fresh isolated DB | Exact digest used; PostgreSQL 16.16 | PASS |
| Migrations | Upgrade succeeds; current equals sole head | Upgrade succeeded; both `0020_rw4_task_identity` | PASS |
| Connection identity | Observe migration and test connections independently | `watch_migrator/watch_migrator` and `watch_test/watch_test` | PASS |
| Static checks | Ruff and Mypy pass | Ruff passed; Mypy passed for 45 files | PASS |
| Strategy and Plan | Accepted Strategy and Plan materialization terminalize | Strategy and Plan status `done`; IDs recorded | PASS by test assertions/manifest |
| Source Task | One configured-source intake Task completes | Source Task `done`; one completion Event | PASS |
| Fetcher | Exactly one deterministic request; no live network | One request; origin `https://news.example.test/feed/e7a7f9d8-bcd2-4e0a-89ad-47a0c702c7e5`; source type `rss` | PASS |
| Snapshot provenance | Exact synthetic content hash and Snapshot reference | Hash `sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`; matching `snap://` reference | PASS |
| Intake Event | Exactly one source-attributed intake Event | `intake_event_count=1` | PASS |
| Operator update | Authenticated update completes with one EvidenceLink | Operator Task `done`; one Outcome and one EvidenceLink | PASS by test assertions/manifest |
| Operator Events | Exactly one request, commit, completion Event | Each count equals 1 | PASS |
| Hypothesis | One low-confidence Hypothesis | One Hypothesis ID; selected test passed its confidence assertion | PASS by test assertion; manifest does not serialize confidence value |
| Exact replay | Replay returns same Task and Outcome; no duplicate business writes | `operator_replay=true`; replay IDs equal original IDs; event/write cardinality assertions passed | PASS |
| ConfidenceChanges | Zero before/after replay | Both manifest counts are 0 | PASS |
| Team Experience | Zero before intake, after intake, after update, and after replay | All four manifest counts are 0 | PASS |
| Cleanup | Container and attached anonymous volumes removed | Runner explicitly verified removal | PASS |
| Environment restoration | Tracked environment variables restored exactly | Runner explicitly reported exact restoration | PASS |
| Raw transcript file | Original transcript retained and checksum verified | File exists, 4,918 bytes; SHA-256 independently recomputed and matches | PASS (file integrity only) |
| Manifest in raw transcript | Exact generated `R8_IDENTITY_MANIFEST=` line must be present in raw log | Supplementary marker search did not find the line; manifest is preserved from the conversation output instead | NOT OBSERVED — protocol gap |
| Sanitized human-readable excerpt | Full raw log plus sanitized excerpt retained | No sanitized excerpt was supplied | NOT OBSERVED — protocol gap |

### Transcript integrity qualification

The raw transcript file was independently checked by the Operator after execution. It exists at the evidence path above, is 4,918 bytes, and its SHA-256 matches the checksum reported at transcript creation. The follow-up marker search found the run ID, source SHA, UTC timestamps, Alembic head/current, exit code, and cleanup marker. It found the migration/test observation command lines, but did not return the emitted observation values or an `R8_IDENTITY_MANIFEST=` line. Therefore, the full database observation values and manifest reproduced above are preserved from the original execution output pasted into the conversation; they are not independently established as transcript contents. The required manifest-in-raw-log criterion is not met. A sanitized human-readable excerpt was also not supplied. These are evidence-protocol gaps; do not describe the transcript as containing the missing output or classify the overall run as PASS.

### Disposition and limitations

**Behavioral test disposition: PASS. Overall C-01 result-recording protocol disposition: INCONCLUSIVE — EVIDENCE / OBSERVABILITY.** The selected test passed, and the original pasted execution output includes the manifest and both database-observation values. However, the required manifest line was not found in the raw transcript, and a sanitized human-readable excerpt was not supplied. Under the accepted protocol, a run cannot be marked PASS while required evidence artifacts are missing. This is not a behavioral FAIL. Do not reconstruct or modify the raw transcript, and do not rerun this historical attempt merely to repair its evidence package. Any new attempt requires a new Run ID and separate explicit authorization.

This result does not establish live network/provider behavior, Thread creation, retrieval/Context, retained-experience use, cross-origin canonicalization, triage/disposition, treatment, scoring, production host/runtime identity, or R8 readiness. It does not change the historical CG-01 INCONCLUSIVE disposition. The initial technical scope's two scenarios therefore remain **CG-01 INCONCLUSIVE; C-01 INCONCLUSIVE (behavioral test passed; evidence protocol incomplete)**. Project state remains Pre-R8-ready. No formal/scored R8, treatment comparison, or broader campaign is authorized by this run.


---

## CG-01 evidence-remediation attempt — conversation-preserved record (2026-11-29)

**Record identifier:** `CG01-ATTEMPT-20261129-UNPINNED-01` (tracking identifier only; not a protocol Run ID).  
**Run ID:** Not captured in the supplied execution output.  
**Disposition:** **Behavioral test PASS; overall INCONCLUSIVE — EXECUTION PROVENANCE / EVIDENCE.** This is a separate attempt from the historical CG-01 run on 2026-11-28. It does not amend or replace that historical record.

### Execution identity and source qualification

| Field | Observed value |
|---|---|
| Scenario | CG-01 |
| Test node | `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence` |
| Exact command | Disposable PostgreSQL runner with the immutable image below and `-PytestArgs @(..., "-s")` |
| Actual source SHA | `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` |
| Required remediation baseline | `66e88ce09f6851af9bf04e9eeca9843c7c19ea60` |
| Worktree | `git status --short` returned no entries |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| PostgreSQL server | `16.16` |
| PowerShell | `7.6.6` |
| uv | `0.9.9 (4fac4cb7e 2025-11-12)` |
| Docker | `29.9.3`, build `5457199` |
| Python / OS | Not captured in the supplied metadata |
| UTC start/end | Not captured |
| Raw transcript / checksum | Not supplied; whether `Start-Transcript` was active is unconfirmed |
| Sanitized excerpt | Not supplied |

Exact PowerShell invocation, as supplied by the Operator:

```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence",
    "-s"
  )
```

**Authorization record:** the Operator supplied the completed command output. No separate textual authorization reference or protocol Run ID was included with the supplied execution record; this absence is retained as a recording limitation rather than inferred or backfilled.

**Baseline mismatch:** the observed SHA `754c498...` is the earlier executable baseline associated with PR #231 and the C-01 attempt. It predates PR #236, which introduced the checked-native-output relay and `NATIVE_COMMAND_EXIT_CODE` markers. The supplied output contains the manifest and database observations in the interactive console, but does not show the PR #236 native-command exit markers. Therefore this attempt did **not** exercise the corrected runner baseline pinned by the CG-01 remediation proposal. Do not relabel its source SHA or treat it as validation of PR #236's capture correction.

The Operator supplied the command output and subsequent metadata commands. The supplied output does not include a formal Run ID or explicit execution timestamps. The subsequent `$LASTEXITCODE` observation was made after additional diagnostic commands; it is recorded as `0` but is not treated as an independently captured pytest process exit code. The runner's successful completion message and cleanup output are preserved as console evidence.

### Observed execution

- Disposable PostgreSQL container created successfully.
- Role provisioning succeeded for `watch_owner`, `watch_migrator`, and read-only `watch_runtime`.
- Alembic upgrade succeeded; head/current both `0020_rw4_task_identity`.
- Migration connection observation: `session_user=current_user=watch_migrator`.
- Test connection observation: `session_user=current_user=watch_test`.
- PostgreSQL server reported as 16.16.
- Ruff: `All checks passed!`
- Mypy: `Success: no issues found in 45 source files`.
- Targeted pytest: **1 passed in 1.63s**.
- Runner reported exact restoration of tracked database and role-bootstrap environment variables.
- Runner verified disposable container and all attached anonymous volumes were removed.
- PowerShell metadata reported `$LASTEXITCODE=0` after the subsequent metadata commands; see qualification above.

Exact database-role observations from the supplied console output:

```text
MIGRATION_DATABASE_ROLE_OBSERVATION=["watch_migrator", "watch_migrator", "PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 12.2.0-14+deb12u1) 12.2.0, 64-bit"]
TEST_DATABASE_ROLE_OBSERVATION=["watch_test", "watch_test", "PostgreSQL 16.16 (Debian 16.16-1.pgdg12+1) on x86_64-pc-linux-gnu, compiled by gcc (Debian 12.2.0-14+deb12u1) 12.2.0, 64-bit"]
```

### Generated identity manifest

The following line is preserved verbatim from the Operator-supplied console output. It is generated by the selected test, not independent SQL inspection:

```text
R8_IDENTITY_MANIFEST={"identities": {"commit_event_ids": ["4210a0ae-9c43-4484-a831-34e70c35deb7"], "completion_event_ids": ["d6ded7a8-9803-43f6-a0df-ad3a166b9aa3"], "durable_outcome_ids": ["464979d1-3b85-4ae8-80e0-145270a24190"], "evidence_link_id": "218b386a-b7f6-45c5-8713-958b4084c715", "hypothesis_id": "a6315013-aaa8-4f34-8579-d049369722dd", "operator_request_idempotency_key": "02c07657-b305-4a35-ab99-c0175db80ea5", "operator_task_id": "ac8ef3f2-5614-5f78-b982-e26eaeeb4c51", "outcome_id": "464979d1-3b85-4ae8-80e0-145270a24190", "preexisting_thread_id": "28ceeb87-4fc0-4439-923c-e5babf5fe976", "request_event_ids": ["93972a2d-1a87-4a73-9d23-630e846ceee1"], "signal_id": "c95286b2-eeed-4328-aa0e-27a41eb29590", "snapshot_hash": "sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "snapshot_ref": "snap://sha256/3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "source_task_id": "5456f517-396e-4cfa-97eb-29193b8bce6a", "team_id": "8e82c175-0be6-4cdc-aa7c-b215d684c470", "team_policy_id": "7a718909-9e34-4b79-a1db-df0a99b078ec"}, "observations": {"commit_event_count": 1, "completion_event_count": 1, "confidence_change_count": 0, "evidence_link_count": 1, "first_result_committed_count": 2, "first_result_status": "done", "replay": true, "replay_outcome_id": "464979d1-3b85-4ae8-80e0-145270a24190", "replay_task_id": "ac8ef3f2-5614-5f78-b982-e26eaeeb4c51", "request_event_count": 1, "team_experience_after_commit": 0, "team_experience_after_replay": 0, "team_experience_before": 0}, "scenario": "CG-01"}
```

Manifest observations:

| Evidence | Observed |
|---|---|
| Request Event | 1 |
| Commit Event | 1 |
| Completion Event | 1 |
| EvidenceLink | 1 |
| ConfidenceChanges | 0 |
| First result status | `done` |
| Exact replay | `true` |
| Replay Task ID | Same as original Operator Task ID |
| Replay Outcome ID | Same as original Outcome ID |
| TeamExperienceChunk before operation | 0 |
| TeamExperienceChunk after commit | 0 |
| TeamExperienceChunk after replay | 0 |

The selected test passed, including its assertions for the low-confidence Hypothesis and Snapshot-backed EvidenceLink. The manifest itself records the Hypothesis and EvidenceLink identities, but does not serialize the confidence value.

### Evidence assessment and disposition

| Requirement | Observation | Assessment |
|---|---|---|
| Behavioral test | 1 passed in 1.63s | PASS |
| Static checks | Ruff and Mypy passed | PASS |
| Database identities | Both connection roles observed in supplied console output | PASS as conversation-captured evidence |
| Alembic | Head/current both `0020_rw4_task_identity` | PASS as conversation-captured evidence |
| Replay/cardinality | Manifest reports expected counts and stable replay IDs | PASS by test assertions/manifest |
| No Team Experience | Zero at all three checkpoints | PASS by test assertions/manifest |
| Source baseline | Actual `754c498...`; required `66e88ce...` | NOT MET |
| Corrected runner relay | Actual source predates PR #236; no native exit markers in supplied output | NOT ESTABLISHED |
| Raw transcript and checksum | Not supplied; transcript use unconfirmed | NOT OBSERVED |
| Sanitized excerpt and checksum | Not supplied | NOT OBSERVED |
| Formal Run ID and UTC timestamps | Not captured | NOT OBSERVED |
| Cleanup | Container and attached volumes verified removed | PASS |
| Environment restoration | Runner reported exact restoration | PASS |

**Final disposition: INCONCLUSIVE — EXECUTION PROVENANCE / EVIDENCE.** The behavioral test passed, but the tested source SHA did not match the remediation proposal's frozen SHA, and the supplied record does not establish that the corrected PR #236 runner was used. A raw transcript and sanitized excerpt have not been supplied; whether a transcript exists remains unconfirmed. This is not a behavioral FAIL, but it cannot count as a successful evidence-remediation run or validate the corrected capture path.

Do not reconstruct a transcript, invent a Run ID/timestamps, or alter the observed source SHA. Preserve this attempt as conversation-captured evidence. Do not rerun it merely to repair the record.

### Follow-up boundary

The separate CG-01 remediation proposal remains pinned to `66e88ce09f6851af9bf04e9eeca9843c7c19ea60`. Any later attempt must use a new formal Run ID, clean detached checkout at that exact SHA, the corrected PR #236 runner, a retained raw transcript and sanitized excerpt, and per-run marker/checksum verification. It requires separate explicit authorization. This record does not authorize another CG-01 attempt or C-01 execution. Project state remains Pre-R8-ready.


---

## CG-01 corrected-runner remediation attempt — conversation-preserved record (2026-11-29)

**Tracking identifier:** `CG01-REMEDIATION-20261129-PR236-01` (record identifier only; not a formal protocol Run ID).  
**Retry relationship:** `retry_of: R8IT-CG01-20261128T1812Z-01`. This is a separate attempt; it does not amend or replace the historical 2026-11-28 record or the intervening baseline-mismatched attempt.  
**Formal Run ID:** Not supplied.  
**Disposition:** **Behavioral test PASS; overall INCONCLUSIVE — EVIDENCE.**

### Execution identity

| Field | Observed value |
|---|---|
| Scenario / test node | CG-01 / `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence` |
| Exact source SHA | `66e88ce09f6851af9bf04e9eeca9843c7c19ea60` (PR #236 squash merge; corrected native-output relay baseline) |
| Checkout | Detached HEAD at exact SHA; `git status --short` empty before execution |
| Sync/preflight | `git fetch origin --prune`; fetched `origin/main` was `0df88bcd71b39412f740737ab8aee8928d86bbe0`; pinned SHA existed locally; runner marker `NATIVE_COMMAND_EXIT_CODE` present |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| PostgreSQL server | `16.16` |
| PowerShell / uv / Docker | PowerShell `7.6.6`; uv `0.9.9 (4fac4cb7e 2025-11-12)`; Docker version not re-reported in this attempt |
| Python / OS | Not separately captured in the supplied attempt output |
| UTC start/end | Not supplied |
| Raw transcript / checksum | Not supplied; the supplied output is the interactive console record, not a verified raw transcript |
| Sanitized excerpt / checksum | Not supplied |

Exact command supplied and executed:

```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence",
    "-s"
  )
```

### Observed execution

- Disposable PostgreSQL container created successfully.
- Role provisioning succeeded for `watch_owner`, `watch_migrator`, and read-only `watch_runtime`.
- Alembic upgrade succeeded; `ALEMBIC_HEAD` and `ALEMBIC_CURRENT` both reported `0020_rw4_task_identity`.
- Migration database identity: `session_user=current_user=watch_migrator`; PostgreSQL 16.16.
- Test database identity: `session_user=current_user=watch_test`; PostgreSQL 16.16.
- Ruff: `All checks passed!`
- Mypy: `Success: no issues found in 45 source files`.
- Targeted pytest: **1 passed in 0.85s**.
- Native checked-command exit markers reported `0`; the pytest command's marker also reported `NATIVE_COMMAND_EXIT_CODE=0`.
- Runner reported successful disposable PostgreSQL verification, exact restoration of tracked database and role-bootstrap environment variables, and removal/verification of the disposable container and attached anonymous volumes.

### Identity manifest and behavioral observations

The following exact manifest line was supplied in the interactive console output. It is preserved here as conversation-captured output; it is **not** claimed to have been verified in a raw transcript.

```text
R8_IDENTITY_MANIFEST={"identities": {"commit_event_ids": ["0d31665f-4a95-4dde-b815-73cf0b633171"], "completion_event_ids": ["cc7b0e05-e0b2-44db-a9c8-8d202ec708d7"], "durable_outcome_ids": ["56f6888e-3de6-4e1e-ab4e-41a5249582f6"], "evidence_link_id": "8f221419-5b8a-44d8-b2e8-34381e67fe8d", "hypothesis_id": "7299181e-72e9-4c7a-8884-a3402779efe2", "operator_request_idempotency_key": "4edcb9b8-2b03-41ab-b67d-66cee0f33a45", "operator_task_id": "4a0392a3-af2a-5bef-8304-e673ae504217", "outcome_id": "56f6888e-3de6-4e1e-ab4e-41a5249582f6", "preexisting_thread_id": "86df377c-55f0-456c-8ac1-2a4ae8f1afde", "request_event_ids": ["a2e64e2e-1a09-44b2-b3fc-0ad0ece2ec8a"], "signal_id": "440a0bce-ea13-4ac1-a8f6-8111c1fbec6e", "snapshot_hash": "sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "snapshot_ref": "snap://sha256/3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7", "source_task_id": "98d20bbe-3efd-473c-85de-8d3f17f4df49", "team_id": "2d64805c-9a86-4d95-872e-b99e7ea76982", "team_policy_id": "786555e6-4e1a-4d43-9fa5-0e026ced33ae"}, "observations": {"commit_event_count": 1, "completion_event_count": 1, "confidence_change_count": 0, "evidence_link_count": 1, "first_result_committed_count": 2, "first_result_status": "done", "replay": true, "replay_outcome_id": "56f6888e-3de6-4e1e-ab4e-41a5249582f6", "replay_task_id": "4a0392a3-af2a-5bef-8304-e673ae504217", "request_event_count": 1, "team_experience_after_commit": 0, "team_experience_after_replay": 0, "team_experience_before": 0}, "scenario": "CG-01"}
```

The manifest and passing test establish the following selected-test observations:

- One request Event, one commit Event, and one completion Event.
- One EvidenceLink and zero ConfidenceChanges.
- First result status `done`.
- Exact replay succeeded and returned the same Operator Task and Outcome IDs.
- TeamExperienceChunk count was zero before the operation, after commit, and after replay.
- The selected test assertions for the low-confidence Hypothesis and Snapshot-backed EvidenceLink passed. The manifest contains the Hypothesis identity but does not serialize its confidence value.

### Evidence qualification and disposition

**Behavioral test: PASS. Overall result-recording protocol: INCONCLUSIVE — EVIDENCE.**

This attempt used the exact corrected PR #236 executable baseline, and its supplied console output includes the identity manifest, both database-role observations, Alembic head/current, native exit-code markers, pytest result, and cleanup/restoration confirmations. This closes the source-baseline mismatch affecting the preceding 2026-11-29 attempt.

However, no formal Run ID, UTC timestamps, raw PowerShell transcript, raw-transcript checksum, sanitized human-readable excerpt, or excerpt checksum was supplied. The supplied console output must not be relabeled as a checksummed raw transcript. The required artifact chain is therefore incomplete under the accepted result-recording protocol.

This is not a behavioral FAIL. Do not reconstruct or backfill a transcript, invent timestamps/Run ID, or rerun this attempt merely to repair its record. The original 2026-11-28 CG-01 result remains INCONCLUSIVE; the prior 2026-11-29 baseline-mismatched attempt remains separately INCONCLUSIVE. This corrected-baseline attempt is behaviorally successful but does not establish a protocol-level PASS.

No production code, schema, migration, grant, role, provider, retrieval/Context, triage/disposition, scoring, treatment, or R8-ready capability was changed or authorized. C-01 remains separately gated. Project state remains Pre-R8-ready.

## CG-01 disposable application-identity attempts — 2026-11-30

**Scope:** the on-demand CG-01 application-identity packet, Revision 4 for the second attempt. These are two distinct, separately authorized scenario attempts. Their Run IDs and evidence are immutable; the second attempt is not a retry under the first Run ID. Neither attempt authorizes C-01, production operations, or R8-ready entry.

### Attempt 1 — disposable application INSERT grant failure

| Field | Observed value |
|---|---|
| Formal Run ID | `R8IT-CG01-20261130T083842Z-53d81d5b` |
| Evidence directory | `%LOCALAPPDATA%\Watch-Project\Evidence\CG-01\R8IT-CG01-20261130T083842Z-53d81d5b` |
| Executable source SHA | `3d04376edd508b216d7fdd5d63abb6ed71a2bbb9` |
| Authorized packet / wrapper blobs | Packet `38487cf621fe12ad534b91f00b5dc1c63c8c0bba`; wrapper `0314cb8695d27ecb9dad4d2142bbd1fd770b23dd` |
| Scenario | CG-01; frozen Operator-update test node |
| Application identity | Actual application session role observed as `watch_test_app` |
| Result | Target operation failed with `psycopg.errors.InsufficientPrivilege: permission denied for table tasks` |
| Cleanup / restoration | Disposable cleanup and environment restoration reported PASS |
| Overall disposition | **FAIL — application role grant defect** |

The failure was caused by the disposable `watch_test_app` column-level `INSERT` allow-list omitting `signal_id` and `identity_version`. PR [#250](https://github.com/abtn/Watch-Architecture-Rev2/pull/250) added those two columns to the disposable-only grant and corrected regression assertions to cover the full 15-column allow-list. The grant remains column-scoped; no table-level `INSERT` privilege was added. PR #250's CI demonstrated the grant setup and task insert, but did not itself execute the opt-in CG-01 path end to end.

This Run ID was consumed when the scenario runner was invoked. Preserve the attempt as FAIL; do not retry or rewrite it.

### Attempt 2 — scenario assertions passed; wrapper evidence validation failed

| Field | Observed value |
|---|---|
| Formal Run ID | `R8IT-CG01-20261130T093607Z-71cebe92` |
| Evidence directory | `%LOCALAPPDATA%\Watch-Project\Evidence\CG-01\R8IT-CG01-20261130T093607Z-71cebe92` |
| UTC start | `2026-11-30T09:36:07Z` (Run ID timestamp) |
| UTC end | `2026-11-30T09:36:36.2605668Z` |
| Executable source SHA | `9f64d6c0d87dc5f3ffae6360e190bdeaeeb749a5` |
| Packet | Revision 4; blob `605af431f8260cbdd3ff8c2e8130a2d740bb3ac6` |
| Wrapper blob at execution | `925fdf06b8ccb23598751943608fb7bf4036a235` |
| Test node | `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| Application opt-in | `CG01_APPLICATION_IDENTITY_OPT_IN=1`; `UV_OFFLINE=1` |
| Runner / targeted test | Exit code `0`; pytest **1 passed in 0.96s** |

**Observed execution checks:**

- Exact detached source SHA and pinned local immutable image: PASS.
- Migration head/current: both `0020_rw4_task_identity`.
- Database role observations: migration `watch_migrator`, test bootstrap `watch_test`, application test role `watch_test_app`, and actual application session `watch_test_app`.
- Ruff and Mypy: PASS.
- Manifest: `first_result_status="done"`, `first_result_committed_count=2`; one request, commit and completion Event; one EvidenceLink; zero ConfidenceChanges; replay true with matching Task and Outcome IDs; TeamExperienceChunk counts zero before commit, after commit and after replay.
- Container and captured anonymous-volume cleanup: PASS.
- Environment restoration and worktree cleanup: PASS.

**Snapshot identity observed in the manifest:**

- `snapshot_ref`: `snap://sha256/3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`
- `snapshot_hash`: `sha256:3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`

The digest itself matched the packet-pinned fixture. The wrapper validation compared the manifest's canonical `sha256:<digest>` value against the bare packet digest, so its strict string comparison necessarily failed. The wrapper therefore ended with `VALIDATION=False` and `VALIDATION_ERROR=Manifest snapshot_hash does not match the packet-pinned fixture hash.`, despite runner exit code zero and passing scenario assertions. This is a wrapper evidence-validation defect, not evidence that the Snapshot content or digest was wrong.

**Retained evidence artifacts:**

- `R8IT-CG01-20261130T093607Z-71cebe92-metadata.txt`
- `R8IT-CG01-20261130T093607Z-71cebe92-raw-transcript.txt` — SHA-256 `319C5E280EB800292328DAC9C79C4A98140D8325241728738E03BD5C747361F0`
- `R8IT-CG01-20261130T093607Z-71cebe92-sanitized-excerpt.txt` — SHA-256 `8E338F38073DA54BF7B4BF03DCCCF3529728EEBE2AF8FF57D179130211EE1736`

**Disposition: behavioral test PASS; overall attempt INCONCLUSIVE — WRAPPER EVIDENCE VALIDATION.** Do not upgrade this attempt to PASS: the wrapper's final manifest validation failed. The scenario runner had already been invoked, so this Run ID is consumed. Do not retry under this Run ID, mutate the evidence, or retroactively apply a later wrapper fix to the captured validation result.

### Corrective change and remaining gate

PR [#251](https://github.com/abtn/Watch-Architecture-Rev2/pull/251) reconciled the Revision 4 packet and wrapper to the corrected disposable-grant source baseline `9f64d6c0d87dc5f3ffae6360e190bdeaeeb749a5`. PR [#252](https://github.com/abtn/Watch-Architecture-Rev2/pull/252) then corrected snapshot validation to compare both the exact `snap://sha256/<digest>` reference and canonical `sha256:<digest>` hash. Its regression test asserts the exact fixture reference/hash and reads back the Snapshot content. Exact PR-head CI [#2550](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46392609591) passed. PR #252 was squash-merged at `212174a2b3eb3ae4fc36d9d631080fda19402729`; local verification subsequently confirmed the exact wrapper and test blobs, PowerShell parser success, and a clean worktree.

This correction fixes the validation defect in the current code. It does not rerun the scenario, revalidate the consumed second attempt, or change either attempt's historical disposition. The first attempt remains **FAIL**; the second remains **INCONCLUSIVE**. Any future CG-01 scenario invocation requires a new Run ID and separate explicit authorization against the then-current packet, wrapper, source and evidence contract. C-01 remains separately gated. Project state remains **Pre-R8-ready**; CG-01 protocol-level acceptance and the combined CG-01 + C-01 scope remain open. No production code, persistent database, production role/grant, provider, retrieval/Context, triage/disposition, treatment, scoring, or R8-ready transition was authorized or performed by these attempts or corrective PRs.


### Revision 6 — persisted EvidenceLink read-back contract correction (2026-11-30)

A focused post-merge review of Revision 5 and its pinned wrapper found that the selected CG-01 test asserted the submitted quote and Snapshot hash but did not explicitly read back and verify the persisted EvidenceLink's `source_kind`, `signal_id`, `snapshot_ref`, `quote_start`, and `quote_end`. The wrapper therefore had no manifest fields with which to independently validate those persisted values. The test also asserted `rejected_count` and `attempt_count` but did not emit them in the identity manifest.

The corrective branch `fix-cg01-persisted-evidence-contract-20261130` updates the test to compare the persisted EvidenceLink's source and Signal identity, Snapshot reference/hash, quote text, and offsets against the fixture and submitted proposal, and to verify that slicing the immutable Snapshot bytes at the persisted offsets yields the exact quote. The manifest now emits the persisted EvidenceLink fields and the rejected/attempt counts. The wrapper validates the nested persisted-evidence object against the pinned fixture quote, exact offsets (15–44), Signal identity, and Snapshot reference/hash; it also requires rejected_count=0 and attempt_count=1. It records the exact packet and wrapper Git blob SHAs in both the raw transcript and metadata. The wrapper's own blob SHA is resolved from the clean main checkout at runtime rather than hard-coded into itself.

Revision 6 advanced the packet and wrapper to the persisted EvidenceLink read-back contract. It did not execute CG-01, allocate a Run ID, alter either historical disposition, authorize C-01, or change the Pre-R8-ready state. The original exact-head CI run [#2557](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46405577626) passed on the initial code head; after documentation reconciliation, final-head CI [#2558](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46407479684) also passed on `f204ca4aad2e2168f3b7bd110fa438fdaab2a361`. PR #255 was squash-merged at `8b024168dea4807c935144c50187c8c14463d69e`.

### Revision 7 — post-squash executable-source pin reconciliation (2026-11-30)

The Revision 6 packet pinned executable source commit `071d3ea9f055f5d57e5867aabd6b4931d97aa722`, which belonged to the PR #255 correction branch. The PR was squash-merged, so that branch commit is not part of `main` ancestry. Revision 7 therefore pins the executable source baseline to the actual squash-merge commit `8b024168dea4807c935144c50187c8c14463d69e`, which contains the corrected test and wrapper. The wrapper is repinned to the exact Revision 7 packet blob and its revision guard is advanced to Revision 7. The wrapper records its own current Git blob SHA dynamically.

This is a source-pin reconciliation only. It does not execute CG-01, allocate a Run ID, change the FAIL/INCONCLUSIVE historical dispositions, authorize C-01, or change Pre-R8-ready status. Exact-head CI and review for the Revision 7 follow-up PR remain pending.


---

## CG-01 Revision 8 execution-hardening reconciliation — 2026-11-30

PR [#258](https://github.com/abtn/Watch-Architecture-Rev2/pull/258) was squash-merged at `696905b9898783938dd726947e689295e31d8506`. Its exact-head CI run [#46415834401](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46415834401) completed successfully, including PowerShell parsing, isolated database provisioning and identity observation, lint, type-check, full tests, and cleanup. The change hardens CG-01 preflight by normalizing the expected GitHub HTTPS origin, requiring the packet-pinned source commit to be an ancestor of current `main`, validating exactly one dynamically assigned PostgreSQL port bound to `127.0.0.1`, and adding an opt-in Python socket guard for loopback-only DNS/TCP/UDP. The guard is not an OS firewall or a complete native-extension sandbox; the frozen CG-01 path remains limited to synthetic fixtures, local SnapshotStore, and loopback PostgreSQL. Any future native network client or external dependency requires OS/container-level egress restriction and another packet revision.

Revision 8 pins the exact PR #258 squash-merge commit, not the PR branch head, and repins the wrapper to the exact Revision 8 packet blob. This is a source and execution-contract reconciliation only. It does not execute CG-01, allocate a Run ID, authorize C-01, upgrade either historical attempt, or change the Pre-R8-ready state. Attempt 1 remains FAIL; attempt 2 remains INCONCLUSIVE. A new, separate explicit authorization is required after the Revision 8 packet and wrapper are merged and synchronized.


## CG-01 Revision 9 source-pin reconciliation — 2026-12-01

PR [#263](https://github.com/abtn/Watch-Architecture-Rev2/pull/263) was squash-merged at `56f2c7972631fb8d996322691ac329874932c4c9`; exact-head CI run [#46615890780](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46615890780) passed. Post-merge traceability review found that the CG-01 wrapper executes `scripts/test-disposable-postgres.ps1` from a detached worktree at the packet-pinned executable source SHA. Revision 8 pinned `696905b9898783938dd726947e689295e31d8506`, whose runner blob is `71dd0125830d1a6c73182238ee9ea733c6b7c344`; that is the pre-PR-263 runner and does not contain PR #263's cleanup hardening. The cleanup-hardened runner on the PR #263 merge commit is blob `041494253fca55a6d11207d04d55d9959a5fc0b3`. Therefore PR #263's cleanup fixes were covered by mainline CI but would not have been used by the Revision 8 CG-01 detached execution worktree. Revision 9 advances the packet source pin to the PR #263 merge commit and updates the wrapper's packet/revision/source guards together. The scenario test, fixture, identity contract, image, and evidence assertions remain unchanged. This is a source-provenance correction only: no CG-01 scenario was invoked, no Run ID was allocated, and neither historical disposition is upgraded. The Revision 9 packet/wrapper correction is under review; separate exact-artifact execution authorization remains mandatory after it is merged and synchronized.


## CG-01 Revision 9 application-identity execution — PASS — 2026-12-01

**Disposition: PASS.** One separately authorized on-demand CG-01 invocation completed against the exact Revision 9 packet, wrapper, executable source, scenario, and immutable PostgreSQL image. This is the first accepted end-to-end application-identity execution on the corrected Revision 9 baseline. It does not upgrade or rewrite any earlier attempt.

**Provenance and execution pins**
- Run ID: R8IT-CG01-20261201T105246Z-d3815a88 (consumed; never reuse).
- Repository: abtn/Watch-Architecture-Rev2; branch main; main baseline 421a69da39f2a6bd144d616ea25198c9b85af2c6.
- Packet: docs/development/r8-cg01-application-identity-verification-proposal.md; blob SHA e99a25954654575a79fa7b1db3847564f20e7790; Revision 9.
- Wrapper: scripts/verification/CG-01-application-identity-on-demand.ps1; blob SHA 1516ad1fa6bc9b59752c67549f555aae16668a96.
- Detached executable source: 56f2c7972631fb8d996322691ac329874932c4c9; runner blob SHA 041494253fca55a6d11207d04d55d9959a5fc0b3.
- Scenario: tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence.
- Image: pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f.
- UTC interval: 2026-12-01T10:52:46.3536870Z to 2026-12-01T10:53:25.5371621Z.
- Live origin/main freshness and detached-source assertions passed before invocation. The Run ID was reserved after preflight, then consumed exactly once when the runner was invoked.

**Observed verification**
- Fresh disposable PostgreSQL 16.16 database migrated successfully; Alembic head and current both equaled 0020_rw4_task_identity.
- Migration session identity: watch_migrator; bootstrap test identity: watch_test; disposable application identity: watch_test_app.
- The actual application Session emitted APPLICATION_SESSION_ROLE_OBSERVATION=["watch_test_app","watch_test_app",...], proving the operation used the non-superuser application identity.
- Ruff passed; Mypy reported no issues in 46 source files.
- Targeted pytest result: **1 passed in 1.18s**; native command and runner exit codes were zero.
- Manifest reported one request Event, one commit Event, one completion Event, one EvidenceLink, one attempt, zero rejected operations, and zero ConfidenceChanges. The persisted EvidenceLink included the expected Signal/Snapshot identity, canonical sha256: hash, quote text and offsets.
- Replay returned the same Task and Outcome identities; no duplicate request, commit, completion, EvidenceLink, or ConfidenceChange was reported. TeamExperienceChunk remained zero before commit, after commit, and after replay.
- Wrapper metadata recorded VALIDATION=True and an empty VALIDATION_ERROR.
- Disposable container and all attached anonymous volumes were removed and verified absent. Tracked database/role-bootstrap environment variables were restored exactly. Wrapper worktree cleanup passed.

**Immutable evidence and independent integrity check**

Evidence directory: %LOCALAPPDATA%/Watch-Project/Evidence/CG-01/R8IT-CG01-20261201T105246Z-d3815a88/.

| Artifact | Size | SHA-256 |
|---|---:|---|
| Metadata | 862 bytes | 854E596D330286DADD65A6FD606DBCC94B3BB9D2E2A459185E349DB1281C3499 |
| Raw transcript | 10,673 bytes | FB9808A4B238D1B8A47550EB086A8BA70F3EC5F6B86065DC24B0B78BAD245652 |
| Sanitized excerpt | 4,893 bytes | 7D03FBC0584FDC6F59F918C5DB9711FF802C3F0A0C0FCC7286104B1CB6FCB92A |

The raw-transcript and sanitized-excerpt hashes were independently recalculated from the preserved files and matched the values recorded in metadata. The metadata file was present and its own SHA-256 was recorded above. The raw transcript and excerpt remain unmodified; no redactions were reported.

**Interpreter provenance qualification**

The wrapper's preflight excerpt records PYTHON_VERSION=Python 3.12.12. During the actual uv run commands, uv warned that the active .venv did not match the project environment path, ignored that active environment, and created/used a project environment with **CPython 3.14.7**. Therefore Python 3.12.12 is the preflight/host observation, not the interpreter used by the uv-managed test and static-check commands. The targeted test and static checks passed in the uv-selected environment. This discrepancy is recorded rather than treated as a test failure; any future requirement for interpreter parity must be addressed by a separately reviewed environment/configuration change. No claim is made that this local execution ran under Python 3.12.12.

**Disposition boundary**

CG-01 Revision 9 application-identity execution and its result-recording evidence are accepted as **PASS**. The earlier attempts remain immutable: the 2026-11-30 grant-denial attempt remains FAIL, and the 2026-11-30 wrapper-validation attempt remains INCONCLUSIVE; older historical attempts retain their original dispositions. This PASS applies only to the exact bounded CG-01 scenario and execution contract. It does not authorize C-01, production runtime/database changes, persistent grants/roles, SignalDisposition, treatment/scoring, a broader campaign, or an R8-ready transition. The combined CG-01 + C-01 scope and R8-ready entry remain separately gated. No post-execution hosted CI result is claimed by this local evidence record.


## C-01 bounded technical run — evidence PASS — 2026-12-01

**Run ID:** `R8IT-C01-20261201T144350Z-51e212b6`  
**Disposition:** **PASS — bounded behavioral execution and recording protocol.**  
**Invocation baseline:** `de2c46e3334c761251c35a0366b1809db45bc7d2` (PR #266 merge).  
**Executable source:** `8a48d090d823336e53e3f9d2aacdeb5036622ccd`.  
**Scenario freeze blob:** `f1e7c13e653ac3f02eab67411bee899fd0ec2859`.  
**Preparation blob:** `13442852c68f1b90c0cd91b3eecba2ffe32bcfa2`.  
**Test blob:** `54ed867cc9ef4fd35c4193cbd061269d23645044`.  
**Runner blob:** `041494253fca55a6d11207d04d55d9959a5fc0b3`.  
**Wrapper blob:** `7ad8879cfcd22097bf06480c6a1a5e1b7e81f961`.  
**Test node:** `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update`.  
**Image:** `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`.

The exact pinned wrapper was executed once. UTC start: `2026-12-01T14:43:50.9117956Z`; UTC end: `2026-12-01T14:44:27.8871201Z`. The wrapper recorded `RUN_ID_STATE=CONSUMED_RUNNER_INVOKED`, `SCENARIO_ATTEMPT_STARTED=YES`, and runner exit code 0. No retry occurred.

**Verification:** disposable PostgreSQL 16.16; Alembic head/current both `0020_rw4_task_identity`; migration role `watch_migrator`; bootstrap test role `watch_test`; application-test probe role `watch_test_app`; Ruff passed; Mypy passed across 46 source files; targeted pytest **1 passed in 1.85s**. Manifest: one synthetic FakeFetcher request, one intake Event, one Operator request/commit/completion Event each, one EvidenceLink, one Outcome, exact replay identity, zero ConfidenceChanges, and zero TeamExperienceChunk at all four checkpoints. The actual-session role observation marker was absent from the supplied transcript; do not claim it was observed. The APP_TEST connection probe reported `watch_test_app`.

**Evidence:** `%LOCALAPPDATA%\\Watch-Project\\Evidence\\C-01\\R8IT-C01-20261201T144350Z-51e212b6`. Metadata records `VALIDATION=True`, empty `VALIDATION_ERROR`, and runner exit code 0. Independently recalculated hashes matched metadata:
- Raw transcript SHA-256: `8AED79E5F49D711079FBDA1708EE07A1ABCF87CEB53B1487B150D9E0499CB8AA`
- Sanitized excerpt SHA-256: `730D038BEC043B7D0356913CFF846248BCDDA095ECACB2C828A60510AA6498B6`

Environment restoration, disposable container and anonymous-volume removal, and worktree cleanup reported PASS. Preserve the evidence directory unchanged.

**Interpreter qualification:** preflight reported Python 3.12.12, but `uv` ignored the mismatched active environment and used CPython 3.14.7. No Python 3.12.12 runtime-parity claim is made.

This new run does not rewrite the 2026-11-29 C-01 attempt, whose overall disposition remains INCONCLUSIVE. It does not alter historical CG-01 FAIL/INCONCLUSIVE records or authorize production changes, retrieval/Context, SignalDisposition/triage, treatment/scoring, broader campaign execution, or R8-ready transition.

## CG-01 Revision 9 bounded execution — evidence PASS — 2026-12-01

**Run ID:** `R8IT-CG01-20261201T105246Z-d3815a88`. **Disposition:** **PASS — bounded behavioral execution and recording protocol.** The run used main baseline `421a69da39f2a6bd144d616ea25198c9b85af2c6`, Revision 9 packet blob `e99a25954654575a79fa7b1db3847564f20e7790`, wrapper blob `1516ad1fa6bc9b59752c67549f555aae16668a96`, executable source `56f2c7972631fb8d996322691ac329874932c4c9`, and the pinned PostgreSQL image. Targeted pytest: **1 passed in 1.18s**; Ruff and Mypy passed; actual application Session role was observed as `watch_test_app`; manifest, persisted EvidenceLink read-back, replay, and no-TeamExperienceChunk invariants passed. Cleanup and environment restoration passed. Independently verified hashes:
- Raw transcript SHA-256: `FB9808A4B238D1B8A47550EB086A8BA70F3EC5F6B86065DC24B0B78BAD245652`
- Sanitized excerpt SHA-256: `7D03FBC0584FDC6F59F918C5DB9711FF802C3F0A0C0FCC7286104B1CB6FCB92A`

The interpreter qualification is retained: preflight observed Python 3.12.12, while `uv` used CPython 3.14.7. This run does not upgrade earlier historical attempts.

## Combined bounded technical-scope disposition — 2026-12-01

The latest authorized CG-01 Revision 9 and C-01 executions both have bounded behavioral PASS and independently matched transcript/excerpt hashes. The selected **CG-01 + C-01 technical scope is PASS for the exact frozen paths and limitations**. Earlier runs remain immutable with their original FAIL or INCONCLUSIVE dispositions. This is not R8-ready entry, formal R8 acceptance, production readiness, treatment/value evidence, or authorization for any previously gated capability.


## C-01 opt-in application-session identity preparation — merged, not executed — 2026-12-01

PR [#268](https://github.com/abtn/Watch-Architecture-Rev2/pull/268) was squash-merged to `main` at `f5fdc90369c97d586a8ff453c77c28636b1f87a3`. Its exact tested PR head was `7d68b9233a84ad335a190d1c57346ae2d04ac372`; exact-head CI run [#46679034740](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46679034740) succeeded: 1,379 passed, 1 skipped, 137 warnings. The skipped scenario is gated to on-demand wrapper invocation. The first earlier PR CI run before that gate, #46675589616, unintentionally included C-01 under bootstrap identity; it was not an on-demand wrapper run, allocated no formal Run ID, and created no evidence. The incident and correction are recorded in PR #268.

**Merged source pins at squash commit `f5fdc90369c97d586a8ff453c77c28636b1f87a3`:**
- Preparation/audit: `docs/development/c01-application-identity-preparation.md`, blob `587d7cb5ba1219cafbf6a8e4c433b39f962ebab7`.
- On-demand wrapper: `scripts/verification/C-01-one-source-evidence-on-demand.ps1`, blob `859a2c70619733125a3352acd3dd7f081527f97b`.
- Identity selector: `tests/c01_application_identity.py`, blob `cae026a5d107ec5cb33ee06a8cedf7671be4b049`.
- Fixture wiring: `tests/conftest.py`, blob `3d26011230c5448783be0568cd9275973cf8f3b2`.
- Non-scenario identity contract tests: `tests/test_c01_application_identity_contract.py`, blob `1bee33ca6c3bcd6cc18aff352b40b6db496e3224`.
- Wrapper contract tests: `tests/test_c01_evidence_wrapper_contract.py`, blob `197ec14c301736afa03a1cffdc8c53ac3e3c02ed`.
- Frozen scenario test wiring/gate: `tests/test_c01_intake_to_operator_update.py`, blob `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612`.

The preparation preserves bootstrap `session_factory` as the default. Only explicit `WATCH_C01_USE_APPLICATION_TEST_IDENTITY=1` selects `application_session_factory` for the six audited application services; fixture setup, assertions, manifest reads, and cleanup remain bootstrap operations. The wrapper's `-UseApplicationTestIdentity` option verifies compatible source/test pins before Run ID allocation, sets and restores the opt-in environment, and requires exactly one valid `APPLICATION_SESSION_ROLE_OBSERVATION` when enabled. The C-01 scenario is skipped in ordinary CI and only enabled by the on-demand wrapper.

**Historical disposition at the time of this entry (superseded by the 2026-12-02 execution record below):** C1–C4 preparation and non-scenario regression coverage were merged. The 2026-12-01 C-01 run remains a valid bounded behavioral/evidence-protocol PASS for its original frozen execution, which used bootstrap `watch_test`; it did not prove `watch_test_app` application sessions. At that historical point, no C-01 app-identity scenario invocation, Run ID allocation, or evidence creation had occurred under the new wiring. The separately authorized 2026-12-02 application-identity attempts and their dispositions are recorded in the section below. The packet and execution pins remain historical and immutable. Project state remains Pre-R8-ready.


---

## C-01 application-identity execution history — 2026-12-02

This section records two separate on-demand invocations against the same frozen C-01 scenario. The failed attempt remains immutable; the later successful attempt uses a new Run ID and is the accepted bounded application-identity result. Neither run changes the scenario scope or authorizes further execution.

### Attempt 1 — application-session privilege failure

| Field | Observed value |
|---|---|
| Run ID | `R8IT-C01-20261202T092815Z-9bb7524c` (consumed; never reuse) |
| Main/source baseline | `169f8836cbcf7b7fff083d793407e9f7761d4b5b`; frozen scenario source `f5fdc90369c97d586a8ff453c77c28636b1f87a3` |
| Packet / wrapper | Packet `d4f812e4cc82116e238d78db9d361987be7b1c17`; wrapper `7f343ef199b3378127f6aaf9baeded6b2cf42c00` |
| Scenario / test node | C-01 / `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| Actual application identity | `watch_test_app` for both `session_user` and `current_user` |
| Result | Targeted test failed with `psycopg.errors.InsufficientPrivilege: permission denied for table plans` during `PlanService.create()` |
| Cleanup | Disposable container/anonymous volumes and detached worktree cleanup verified; tracked environment restoration passed |
| Evidence directory | `%LOCALAPPDATA%\Watch-Project\Evidence\C-01\R8IT-C01-20261202T092815Z-9bb7524c` |
| Raw transcript SHA-256 | `68C8065BB931F93BB7C3CDCDF4DCCA39B5335B9E644EC09CAB76AF1DC62102E1` |
| Sanitized excerpt SHA-256 | `AD7A6587988CC10F427D472711B9FDE62D8FEFC436E5F3F473FDEE0CC0AD232D` |

**Disposition: FAIL — disposable application-role INSERT grant defect.** The `plans` column-level INSERT grant omitted `stopped_reason` and `successor_plan_id`, both used by the Plan INSERT. The runner had been invoked, so this Run ID is permanently consumed. Do not retry it or alter its evidence. PR #271 corrected the disposable-only 13-column allow-list and its schema-derived regression proof; PR #272 then pinned and preflighted the corrected mainline provisioner. No table-level INSERT grant was introduced.

### Attempt 2 — successful C-01 application-identity execution

| Field | Observed value |
|---|---|
| Run ID | `R8IT-C01-20261202T105559Z-906e9237` (consumed; never reuse) |
| Mainline baseline | `a092b8c035db30343c11eddf8cc724a0d8f828f0` |
| Frozen executable scenario source | `f5fdc90369c97d586a8ff453c77c28636b1f87a3` |
| Execution packet | `docs/development/c01-application-identity-execution-packet.md`, blob `2bc80fcc2de255d6f247330acea0db799b6a832b` |
| Wrapper | `scripts/verification/C-01-one-source-evidence-on-demand.ps1`, blob `9c8ab8c15607d2c8305d560efeab005715241378` |
| Provisioner | `scripts/provision_disposable_test_app.py`, blob `1e555057c36f0698091667d88c731bdd572ffb32`, sourced from mainline `a092b8c035db30343c11eddf8cc724a0d8f828f0` |
| Scenario freeze | `docs/development/r8-ready-c01-one-source-scenario-freeze.md`, blob `f1e7c13e653ac3f02eab67411bee899fd0ec2859` |
| Identity preparation | `docs/development/c01-application-identity-preparation.md`, blob `4694f792c3dfe5ea56e699362123864395faf5be` |
| Test | `tests/test_c01_intake_to_operator_update.py`, blob `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612` |
| Disposable runner | `scripts/test-disposable-postgres.ps1`, blob `041494253fca55a6d11207d04d55d9959a5fc0b3` |
| Test node | `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update` |
| PostgreSQL image | `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` |
| UTC interval | `2026-12-02T10:55:59.2159325Z` to `2026-12-02T10:56:32.6408395Z` |
| Evidence directory | `%LOCALAPPDATA%\Watch-Project\Evidence\C-01\R8IT-C01-20261202T105559Z-906e9237` |

**Result: PASS — bounded C-01 application-identity path.** The wrapper crossed the runner invocation boundary once; the Run ID is consumed. Provisioner staging and the exact 13-column `plans` INSERT privilege preflight passed. The effective `watch_test_app` INSERT privilege set matched the expected 13 columns and no table-level INSERT privilege was present. Alembic head/current both equaled `0020_rw4_task_identity`.

Migration, bootstrap test, app-test, and actual application sessions were observed under their expected roles: `watch_migrator`, `watch_test`, `watch_test_app`, and actual application `watch_test_app` respectively. Both `session_user` and `current_user` for the actual application session were `watch_test_app`. Ruff and Mypy passed; targeted pytest passed (**1 passed in 1.58s**).

The scenario manifest and frozen test assertions established one fake fetch request and one intake Event; terminal source/strategy/plan/operator Task lifecycle; one Operator request, commit and completion Event; one EvidenceLink and Outcome; exact replay identity returning the original Task and Outcome; no confidence change before/after replay; and zero TeamExperience at all recorded checkpoints. The frozen test owns the detailed Signal/Snapshot/EvidenceLink assertions; the wrapper manifest is not a complete database-state export.

Runner exit code was zero. Tracked database and role-bootstrap environment variables were restored exactly. Disposable PostgreSQL container and attached anonymous volumes were removed and verified; wrapper environment restoration and detached worktree cleanup passed.

**Evidence artifact integrity (SHA-256 independently recomputed by the Operator and matched the recorded metadata):**

| Artifact | SHA-256 |
|---|---|
| Metadata | `619C2FE6478370CEA0F5361F31DF403B0795B425788FBF11F34F9015C3766E57` |
| Raw transcript | `C594DA6A75D675A024760CD8335AA686369E4AF395AA614C0050AB71A34DFF06` |
| Sanitized excerpt | `75DB7E67A2770D061592B9592961CFD1D81B8B26356C826CEF152F599AA12757` |

The evidence directory contains exactly those three files. Preserve it unchanged; raw transcripts and sanitized evidence remain local and are not committed to the repository.

**Interpreter provenance qualification:** preflight observed host Python 3.12.12. During the `uv` commands, the active `.venv` did not match the project environment; `uv` ignored it and created/used CPython 3.14.7. The test and static checks passed under CPython 3.14.7. This is not Python 3.12.12 runtime-parity evidence.

**Disposition boundary:** this PASS closes the specific C-01 application-session identity and disposable `plans` INSERT grant gap for the frozen one-source path. It does not upgrade the earlier failed 09:28 attempt, establish formal R8 acceptance, authorize R8-ready entry, establish production readiness, or prove retrieval/Context, SignalDisposition/triage, treatment/scoring, cross-origin canonicalization, or all integrated negative/failure/concurrency cross-products. No further C-01 invocation is authorized or needed for this bounded acceptance. The packet remains a frozen pre-execution artifact; its historical authorization wording is not edited because its blob is pinned by the execution record.

## Live Evaluation Record — Iterations 1–4 and Strong-Model 2x2 (PRs #322–#334, 2026-12-29 to 2027-01-01)

This record consolidates the live evaluation evidence carried through the post-R8 hardening sequence. Scores are Supervisor / GLM-5.3, followed by the arithmetic two-grader mean, each total out of 72. The AMR/phage run is a within-biomedical holdout; the later Macro, AMOC, and Hubble runs are wholly non-biomedical.

### Longitudinal cross-domain scoreboard

| Live evaluation | Exact evaluation base SHA | Corpus size | A (Sup/GLM; mean) | B (Sup/GLM; mean) | C (Sup/GLM; mean) | A_FULL (Sup/GLM; mean) | Key integrity / qualification |
|---|---|---|---:|---:|---:|---:|---|
| Iteration 1 — History Regression | `10df43e882cc6974bd2cee1428eae041acb1eb46` | Size not preserved in the current summary | `58/66; 62.0` | `67/67; 67.0` (`B_4A`) | `70/66; 68.0` (`C_4A`) | `71/72; 71.5` | `B_4A/C_4A` reached 15/16 on K01–K16; the 1b B/H12 recovery completed on Attempt 2 with idempotency preserved; B_4A + 4B reached 16/16 K01–K16. |
| Iteration 2 Dev — Grid-Scale Energy Storage | `10df43e882cc6974bd2cee1428eae041acb1eb46` | 12 documents; character count not preserved in the summary | `58/64; 61.0` | `65/63; 64.0` | `69/66; 67.5` | `72/71; 71.5` | Zero offset/polarity errors; 21/21 replay PASS; 12/12 `watch_runtime` DENIED; B had 4 and C had 1 JSON/schema drops. |
| Iteration 2 Sealed Holdout — AMR / Bacteriophage Therapy | `14aa3f09d1bc4eb21c9c8db4a8a7cdbcb1d42f20` | 12 documents; character count not preserved in the summary | `59/69; 64.0` | `66/68; 67.0` | `67/68; 67.5` | `70/70; 70.0` | Zero JSON/schema drops across 26 Watch turns; B 13/13 Attempt-1 `done`; 25/25 replay PASS and 12/12 `watch_runtime` DENIED. C retained a separate P9 `running` lifecycle defect and a P13 length truncation at the time of grading. |
| Iteration 3 — Non-Biomedical Macroeconomics | `aace04858b3e0c2be5171970763947c5f2d39b7f` | 12 papers; 15,756 characters | `67/69; 68.0` | `62/63; 62.5` | `67/67; 67.0` | `71/71; 71.0` | Header parity true; M9 was an exoplanet off-topic control. C_330 ablation on `77a06f78b7e8d613070ff8a270a48b641140ff8e` scored 71/70 (70.5), with zero false-absence errors and 12/12 dates. |
| Iteration 4 — Long-Horizon AMOC / Climate / Ocean Sciences | `77a06f78b7e8d613070ff8a270a48b641140ff8e` → completed resume `fca22f39fc101426fc877f2ad64eef4c40bac166` | 22 papers; 31,708 characters | `57/57; 57.0` | `70/71; 70.5` | `67/68; 67.5` | `70/70; 70.0` | Complete B/C: 23/23 `done` each, 23/23 replay PASS each, zero offset/polarity errors, 12/12 DENIED, mean AuthCov 1.000. |
| Strong-Model 2x2 — Hubble Tension H_0 | `c367d53df0e6d0aa8e882ccf17dadf7014697b79` | 22 papers; 36,864 characters | `ORD_A 50/68; 59.0` | `ORD_B 70/71; 70.5` | n/a | `STR_A_FULL 72/72; 72.0` | `STR_A 59/69; 64.0` and `STR_B 69/69; 69.0`; 46/46 Watch turns `done` and replay PASS. See the 2x2 record below. |

History and Energy Storage share the Slice 4C history/regression baseline at `10df43e...`; the exact complete SHAs are retained in the rows above. The AMOC row distinguishes its initial run baseline from the completed resume baseline. The `C_330` ablation is a single-variable follow-up, not a seventh cross-domain evaluation.

### Strong-Model 2x2 — Hubble Tension H_0

**Frozen setup and parity.** Experiment `exp2x2-hubble-tension-22doc-v1` is wholly non-biomedical Astrophysics / Cosmology. Its 22 arXiv papers (`H1–H22`) total 36,864 characters, or 153.6% of Condition A's 24,000-character rolling cap. Canonical corpus digest: `sha256:a0ddc423ec3b15fd70740c599067e665dcd3bd2d4a5e203ed5d718395e471d21`. H1–H15 are dated Oct–Dec 2024; H16 is the off-topic pure-math control (`2023-12-29`, `arXiv:2312.17519v1`); H17–H22 are dated Dec 15–30, 2026. The frozen checks report `q6_forbidden_matches=0` and `header_parity=True`.

The ordinary arm used `qwen4-35b-a3b` through AvalAI with a `$2.00` cap. The strong arm used `deepseek-v4.1-flash-1214` through Tars (`https://api.tars.chat/v1`), with conservative official list ceiling `$0.15/$0.60` per million input/output tokens and Tars 2× discounted rates `$0.075/$0.30`; its budget cap was `$3.00`. `claude-haiku-5-5` was excluded after a 60-second timeout on a 25-token smoke test. All compared arms used a 600-second deadline and 14,336 maximum output tokens; Watch Core B had no playbook and retained the frozen 6-signal / 12,000-character retrieval budget and 64 balanced EvidenceLink cap, under real `watch_runtime`.

**Unblinded aggregate grade table.** Blinding was independent and separate-message: `secrets.SystemRandom` assigned five arms (`V/W/X/Y/Z`); the Design Supervisor and frozen external grader `GLM-5.3` each locked their grade independently before unblinding.

| Arm | Condition | Supervisor /72 | GLM-5.3 /72 | Mean /72 | Additional observed loss |
|---|---|---:|---:|---:|---|
| `STR_A_FULL` | Strong-model raw oracle | 72 | 72 | **72.0** | Full-raw upper bound for the strong model. |
| `ORD_B` | Ordinary model + Watch Core | 70 | 71 | **70.5** | +11.5 mean vs ORD_A; +6.5 vs STR_A; also +1.5 mean vs STR_B. |
| `STR_B` | Strong model + Watch Core | 69 | 69 | **69.0** | +5.0 mean vs STR_A; Supervisor +10, GLM-5.3 tie. |
| `STR_A` | Strong model, no Watch | 59 | 69 | **64.0** | 13/22 character-truncated; H13/H14 and H13–H22 dates were omitted. |
| `ORD_A` | Ordinary model, no Watch | 50 | 68 | **59.0** | 7/22 token-limit truncations and 19/22 character truncations; all 22 H1–H22 document IDs were lost. |

**Locked per-question scores (Supervisor / GLM-5.3, each question out of 12).** These are transcribed from the locked grading sheets; each row's Supervisor and GLM-5.3 marks sum to the arm totals shown above.

| Arm | Q1 | Q2 | Q3 | Q4 | Q5 | Q6 | Supervisor total | GLM-5.3 total |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `STR_A_FULL` (Y) | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 | 12/12 | **72** | **72** |
| `ORD_B` (Z) | 12/12 | 12/12 | 12/12 | 11/11 | 12/12 | 11/12 | **70** | **71** |
| `STR_B` (W) | 12/12 | 10/11 | 12/11 | 11/11 | 12/12 | 12/12 | **69** | **69** |
| `STR_A` (V) | 9/11 | 12/12 | 7/11 | 7/11 | 12/12 | 12/12 | **59** | **69** |
| `ORD_A` (X) | 8/12 | 7/10 | 8/11 | 8/11 | 9/12 | 10/12 | **50** | **68** |

**Arithmetic verification:** Supervisor totals are `72, 70, 69, 59, 50`; GLM-5.3 totals are `72, 71, 69, 69, 68`. Each matches the aggregate grade table exactly.

**Watch integrity and live evidence-coverage proof.** Across ORD_B and STR_B, 46/46 Watch turns completed `done` (zero failed), 46/46 replays passed, offset/polarity errors were 0/0, all 12/12 negative `watch_runtime` checks were DENIED, and mean AuthCov was 1.000. ORD_B generated 80 candidate links and the balanced selector retained 64; the retained set covers 21/21 linked documents (H16 has zero) and leaves zero dangling `ConfidenceChange.evidence_link_id` references (17/17) across all six questions. STR_B generated 42 links, covers 21/21 linked documents, leaves zero dangling references (3/3), and completed all 23/23 Watch turns on Attempt 1.

**Blinding and grader calibration.** `ORD_B >= STR_A` holds independently on both graders: Supervisor 70 vs 59 (+11) and GLM-5.3 71 vs 69 (+2). `ORD_B > ORD_A` also holds on both: Supervisor +20 and GLM-5.3 +3. GLM-5.3 scored rolling-summary omissions more leniently than the Supervisor's stricter C3 enforcement; this changes the size of the measured gains but not either cross-model ordering. For the Strong model, Watch improved the mean by 5.0 while the grader split is preserved rather than collapsed into a unanimous win.

**Budget accounting.** Total observed spend was `$2.151328 / $5.00`: AvalAI `$1.827767 / $2.00` and Tars `$0.323561 / $3.00` ceiling (approximately `$0.15` at the actual discounted Tars rate). Provider compatibility: `deepseek-v4.1-flash-1214` completed 23/23 Tars Watch calls on Attempt 1 with the `openai_compatible` adapter; `claude-haiku-5-5` timed out at 60 seconds during its 25-token smoke test.

### Engineering diagnostics carried forward

1. **Write-side quote sparsity on the concise frontier model.** STR_B wrote only 42 sparse EvidenceLinks and 5 hypotheses, compared with ORD_B's 80 links and 22 hypotheses. `acc=1` on eight papers caused STR_B deductions on Q2 H6/H9, Q3/Q4 H20, and Q4 H18. The next prompt change should request quote-rich, source-diverse evidence while leaving application validation authoritative.
2. **Homogeneous-domain retrieval weakness.** The cosmology corpus uses dense, similar vocabulary across documents; Stage D mean retrieval recall was only `0.2504` (Q1 `R=0.125`, Q2 `R=0.200`, Q3 `R=0.333`). The next retrieval improvement is exact snapshot-header/document-ID lexical matching, not an unbounded increase to the excerpt budget.
3. **Tars adapter compatibility.** `deepseek-v4.1-flash-1214` was compatible with `openai_compatible` and finished all 23/23 Attempt-1 Watch turns. `claude-haiku-5-5` did not pass the 60-second smoke timeout and is not part of the scored comparison.

### Disposition and next authorized experiment

The Architecture Equalizer criterion is confirmed on both independent blind graders: ordinary + Watch beat strong without Watch, and ordinary + Watch also exceeded strong + Watch. The Ordinary Watch Main Effect is robust; the Strong Watch Main Effect is positive on the mean but mixed by grader. The strong-model ceiling remains open because STR_B (69.0) did not reach STR_A_FULL (72.0).

The authorized next engineering step is a narrowly scoped core PR with (1) write-side quote-richness guidance in `core/update_thread_worker.py` and (2) read-side exact header/document-ID lexical matching in `core/synthesis_retrieval.py`. Then run the inexpensive (`~$0.15–$0.25`) Tars-only STR_B ablation against the frozen Hubble corpus. No unrelated code, tests, or migrations are authorized by this record.

### Score deltas and question-level attribution

| Contrast | Supervisor delta | GLM-5.3 delta | Mean delta |
|---|---:|---:|---:|
| `ORD_B − ORD_A` (ordinary Watch main effect) | +20 | +3 | +11.5 |
| `ORD_B − STR_A` (architecture equalizer) | +11 | +2 | +6.5 |
| `ORD_B − STR_B` (ordinary Watch vs strong Watch) | +1 | +2 | +1.5 |
| `STR_B − STR_A` (strong Watch main effect) | +10 | 0 (tie) | +5.0 |
| `STR_B − STR_A_FULL` (strong-model ceiling gap) | −3 | −3 | −3.0 |

Paper-level deduction notes identify `acc=1` on eight papers as the common write-side weakness; the named STR_B deductions are Q2/H6 and H9, Q3/H20, Q4/H20, and Q4/H18. These tags explain where sparse quote coverage appeared, but do not encode the graders' numeric per-question marks.

The locked Q1–Q6 marks above complete the criterion-level score ledger; the aggregate totals and contrast deltas remain independently cross-checkable.
