# R8 initial internal-test scope and proof freeze

**Status (reconciled 2026-12-02):** the CG-01 + C-01 scope and proof contract remain frozen. CG-01 and C-01 each now have a bounded application-identity technical PASS on their exact recorded paths. Historical FAIL/INCONCLUSIVE attempts remain immutable. This does not establish R8-ready entry or authorize another scenario execution.
**Development state:** Pre-R8-ready. This document does not declare R8-ready entry, formal R8, scored RWN-01 execution, or production readiness.
**Decision:** initial scope is CG-01 + C-01. Model-assisted C-02 and retained-experience/retrieval tests are deferred.
**Contract baseline:** PR #223 merge `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2`. The C-01 executable run used the separately pinned source SHA `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd`; later documentation-only merges do not change that executable baseline. Current main includes the corrected-baseline CG-01 remediation record through PR #240 merge `8d3d692dfe9b4a71381d3a815a76e9f52e82d6fa`.
**Authority:** PLAN.md, [R8 development states](r8-development-states.md), [Path A scope and capability matrix](r8-ready-scope-and-capability-matrix.md), [CG-01 foundation plan](r8-ready-internal-test-foundation-plan.md), and [C-01 scenario freeze](r8-ready-c01-one-source-scenario-freeze.md).

## 1. Decision and interpretation

The initial internal technical-test scope contains exactly two scenarios:

1. **CG-01 — experience-free authenticated Operator update baseline.**
2. **C-01 — one configured source intake followed by an authenticated Operator update.**

CG-01 is the shorter baseline; C-01 composes the configured-source and Operator-update paths. These are technical correctness and controlled exploratory foundations, not a control/treatment value comparison. The phrase "Control Group" refers only to the test-harness condition; it is not a production model or experiment subsystem.

This selection does not freeze the entire R8-ready feature set or waive any predecessor gate. It does not authorize a new test execution campaign, production implementation, live provider, persistent database, formal/scored R8, or transition from Pre-R8-ready.

## 2. Frozen scenario boundaries

### 2.1 CG-01 — authenticated Operator update baseline

**Question:** Does the existing authenticated operator_update path create and finalize a low-confidence Hypothesis and exact Snapshot-backed EvidenceLink on a pre-existing active Thread, while preserving authorization, Team isolation, atomicity, replay, and no-retained-experience invariants?

**Setup and path:**
- Isolated Team and active pre-existing Thread.
- Immutable same-Team Signal/Snapshot and source-attribution Task are fixture-seeded prerequisites.
- Authenticated test principal has the exact Team-level operator_update grant.
- Operator request Task is created through Control Room.
- WorldMemory commit and Task lifecycle remain owned by their existing services, including TaskRuntime.
- No Team Experience is supplied or retrieved; no TeamExperienceChunk is created before, after first update, or after exact replay.

**Expected evidence:** one completed Operator Task, expected request/commit/completion Events, one low-confidence Hypothesis, one exact verified EvidenceLink, replay identity without duplicate writes, and no Team Experience creation.

**Limitations:** no configured-source intake; Signal/Snapshot are fixture prerequisites; no Thread creation; no retrieval/Context; no treatment comparison; no scoring or product-value claim.

**Implementation evidence:** PR #209 and assertion follow-up #211; closure record #212. Exact-head CI #2338 passed and post-merge main CI passed. The test is in tests/test_world_memory.py using r8_control_group and the existing world_memory_context fixture.

### 2.2 C-01 — one-source intake-to-Operator integration

**Question:** Can one active Team and one policy-pinned configured HTTPS source materialize an ordinary ingest_source Task through PlanService/Control Room, fetch deterministic synthetic bytes through the injected fake fetcher, persist immutable Signal/Snapshot and Task-attributed intake evidence, then allow an authenticated Operator to cite that exact evidence in a low-confidence Hypothesis on a pre-existing active same-Team/domain Thread?

**Frozen cardinality:** one Team, one TeamPolicy version, one configured origin, one Objective, one accepted Strategy proposal, one Plan, one PlanAction, one materialized ingest_source Task, one Signal/Snapshot, one pre-existing active Thread, and one Operator update request.

**Expected evidence:**
- Accepted Strategy and Plan/PlanAction with the exact configured source.
- Plan-materialized source Task with Team/Objective/policy pins.
- Exactly one fake fetch request; no live network.
- Signal/Snapshot bytes/hash/origin/source type and Task attribution.
- Source Task Outcome/terminal Task/completion Event and existing evaluation follow-on.
- Authenticated Operator Task, low-confidence Hypothesis, exact quote/offset/hash EvidenceLink.
- Request/commit/completion Event cardinality before and after exact replay.
- No duplicate business writes and no TeamExperienceChunk creation, including after replay.

**Limitations:** Thread is fixture-seeded; only one configured source; no cross-origin canonicalization; no retrieval/Context or retained-experience use; no triage/disposition; no live network/provider; no scoring or causal claim.

**Implementation evidence:** PR #215 and assertion completion PR #216; documentation reconciliation PRs #217/#218. Exact-head CI #2355 and #2357 passed; PR #217 post-merge main CI passed. Test: tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update.

### 2.3 Recorded execution results and evidence dispositions

Each frozen scenario has one original bounded technical execution. CG-01 additionally has two separately recorded remediation attempts: one at a baseline predating the corrected runner, and one at the corrected PR #236 baseline. These are distinct historical records, not standing authorization to repeat either scenario.

| Scenario | Run | Behavioral result | Overall evidence disposition | Canonical record |
|---|---|---|---|---|
| CG-01 | `R8IT-CG01-20261128T1812Z-01`, source `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4` | Selected test passed; one request/commit/completion Event, one EvidenceLink, exact replay identity, zero TeamExperienceChunk at all recorded checkpoints | **INCONCLUSIVE** — original PowerShell transcript was not retained; the local console file is a manually authored summary; required environment/connection/Alembic observations are incomplete. Manifest is preserved from conversation-captured output, not a raw transcript. | `docs/testing.md`, CG-01 bounded technical run record (2026-11-28) |
| CG-01 remediation — baseline mismatch | No formal Run ID; source `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` | **PASS** — selected test 1 passed in 1.63s; console output included manifest, DB-role observations, static checks and cleanup | **INCONCLUSIVE — EXECUTION PROVENANCE / EVIDENCE** — source predates PR #236 corrected native-output relay; no formal Run ID, timestamps, raw transcript/checksum or sanitized excerpt; transcription status unconfirmed. Does not satisfy corrected-baseline specification. | `docs/testing.md` and `docs/development/r8-cg01-evidence-remediation-proposal.md` §1.1 |
| CG-01 remediation — corrected baseline | Tracking identifier `CG01-REMEDIATION-20261129-PR236-01` (not a formal Run ID); source `66e88ce09f6851af9bf04e9eeca9843c7c19ea60` | **PASS** — selected test 1 passed in 0.85s; corrected runner emitted manifest, both DB-role observations, native exit markers; Alembic/static checks and cleanup passed | **INCONCLUSIVE — EVIDENCE** — no formal Run ID, UTC timestamps, raw transcript/checksum or sanitized excerpt/checksum supplied. Console output is not represented as a verified transcript. | `docs/testing.md`, corrected-runner remediation attempt record (2026-11-29), and remediation specification §1.2 |
| C-01 | `R8IT-C01-20261129T080231Z-01`, source `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` | **PASS** — targeted test 1 passed in 2.11s; Ruff/Mypy, migration/head checks, both DB identity observations, replay/cardinality assertions, cleanup and environment restoration passed | **INCONCLUSIVE — EVIDENCE / OBSERVABILITY** — required `R8_IDENTITY_MANIFEST=` line was not found in the checksummed raw transcript; no sanitized human-readable excerpt was supplied. Manifest and observation values are preserved from the original conversation-captured output, not represented as transcript contents. | `docs/testing.md`, C-01 bounded technical run execution record (2026-11-29) |

The combined initial technical scope is **not fully passed**. Do not edit or reconstruct any historical evidence package, and do not rerun any recorded attempt merely to repair its record. Any new attempt is a distinct run with a new Run ID, exact source/command/evidence plan, and separate explicit authorization. These results do not authorize a broader campaign.

## 3. Current capability-to-proof matrix

Classifications apply only to the two selected scenarios. "Required — satisfied" means there is a current implementation and identified test/CI evidence; it does not mean every conceivable failure combination is proven. "Unknown" remains a blocker if a scenario is later expanded to depend on it.

| Capability / invariant | CG-01 | C-01 | Current implementation / proof | Residual qualification |
|---|---|---|---|---|
| Task creation authority | Required — satisfied | Required — satisfied | D1 PR #207/#208; ten supported producers delegate to named Control Room operations; exact-head CI #2326 | External/out-of-repository writers are not covered by the ten-producer source audit |
| Task lifecycle / terminal atomicity | Required — satisfied for exercised path | Required — satisfied for exercised path | TaskRuntime; CG-01/C-01 terminal Outcome and completion Event assertions; C-01 PR #216 closes source/operator completion Event gap | Does not qualify every Task type or all recovery states |
| Operator authentication and action grant | Required — satisfied | Required — satisfied | Existing Operator application tests and integration path; exact Team/action grant used by both fixtures | No deployed host authentication/composition proof |
| Thread / Team ownership | Required — satisfied for existing Thread | Required — satisfied for existing Thread | WorldMemory same-Team validation and cross-Team failure tests; C-01 same-Team/domain fixture | Thread creation and domain mutation lifecycle are not exercised |
| Signal/Snapshot provenance and integrity | Required — satisfied for fixture source | Required — satisfied for intake-created source | Ingestion and WorldMemory tests; C-01 asserts immutable Snapshot bytes/hash, origin, type and source Task linkage | Does not prove RW4-3 Team-wide cross-origin canonical Signal arbitration |
| Evidence quote/hash/offset validation | Required — satisfied | Required — satisfied | WorldMemory exact quote/offset validation; C-01 derives quote/offset from ingested Snapshot | Not a claim about truth/relevance of the source |
| Hypothesis/EvidenceLink durable commit | Required — satisfied | Required — satisfied | WorldMemory Operator update, rollback, concurrency and confidence-cause tests; C-01 integrated assertions | No autonomous model interpretation claim |
| Idempotency and replay | Required — satisfied for exact replay | Required — satisfied for exact replay | Operator application concurrency/replay tests; CG-01 replay assertion; C-01 PR #216 post-replay Event counts | Conflicting-key and broader concurrent interleavings remain component-level proofs, not one exhaustive integrated matrix |
| Atomic rollback | Required — component proof | Required — component + integrated path proof | test_database_failure_rolls_back_the_entire_valid_proposal_set; ingestion rollback tests; TaskRuntime rollback tests | Not every possible failure injection is integrated end-to-end; do not duplicate existing coverage without a demonstrated gap |
| PostgreSQL constraints/transactions/locks | Required — relied-upon subset verified | Required — relied-upon subset verified | Hosted CI provisions disposable PostgreSQL, applies migrations and runs full suite; concurrency/locking tests use PostgreSQL fixtures | No production host runtime workflow proof |
| Migration identity and test DB role isolation | Required — test boundary verified | Required — test boundary verified | PR #221 Windows run (1,341 passed) and hosted CI #2376; role provisioning and migrator Alembic path | watch_runtime remains SELECT-only; this is not a deployable app identity or DML grant proof |
| No retained Team Experience input/output | Required — satisfied | Required — satisfied | CG-01 checks no chunks before/after/replay; C-01 checks no TeamExperienceChunk and no retrieval path | No retrieval capability is exercised or proven |
| Configured source / Plan / Dispatcher composition | Not required | Required — satisfied | C-01 test integrates StrategyService, PlanService, Control Room, TaskDispatcher, FakeFetcher, IngestionService and TaskRuntime | One source only; fake fetcher only |
| Evaluation follow-on behavior | Not required | Required — observed and asserted | C-01 verifies the existing evaluation request and its Task identity/type | Not a separate evaluation quality/value test |
| Context assembly / Team Experience retrieval | Not required | Not required | Neither scenario invokes retrieval/Context | RW4-4 contract/gate and Experiment A disposition remain required before a retrieval-dependent scenario |
| Claim-level knowledge-use attribution | Not required | Not required | No claim-level use assertion is made | RW-D99/D133 mapping, implementation authorization and proof remain separate |
| SignalDisposition / triage | Not required | Not required | Neither scenario creates a disposition | Path A deferral and RW4-1/RW4-2 Stage B/RW-5/RW4-3 gates remain binding |
| Thread creation / dormant reactivation | Not required | Not required | Both scenarios use fixture-seeded active Thread | activate_team/RW-5/RW4-5 remain outside scope |
| Live model provider | Not required | Not required | Neither scenario invokes a live provider | Live provider authorization remains closed |
| Production application host / runtime identity | Not required for in-process tests | Not required for in-process tests | Current repo has no production host/composition root; pytest composes services directly | If a future scenario requires a deployed interface/worker, define host and identity as a separate prerequisite; do not build speculatively |
| Scored newsroom corpus / Control-Treatment experiment | Not required | Not required | Synthetic deterministic fixtures only | RWN-01 and formal/scored R8 remain blocked |

## 4. Test-environment and evidence boundary

- Use the existing pytest integration path and disposable PostgreSQL; do not create a production host solely to run these in-process tests.
- The local disposable runner uses bootstrap authority only for container/database setup and role provisioning; Alembic runs as watch_migrator. Runtime role remains read-only. No test in this scope should quietly rely on a production-like DML runtime login.
- Preserve the exact fixture, source bytes, generated identities, test SHA, migration head, CI run, logs, and cleanup evidence when a new authorized test execution is undertaken.
- No persistent local watch database, production database, live source URL, live model provider, publisher corpus, or production credential.
- Historical baseline note: at the time this scope document was first frozen, PR #222 was open/unmerged; its `has_any_column_privilege` hardening was not part of the PR #221 baseline and must not be retroactively attributed to that baseline. This is a chronology note, not a statement that the current main branch is still at PR #221. Use the exact source SHA and CI evidence recorded for each later change/run.

## 5. Explicitly deferred or blocked

| Capability | Classification for this scope | Reopen trigger | Preserved gate |
|---|---|---|---|
| C-02 deterministic model-assisted update_thread scenario | Deferred from initial scope; not rejected | Operator selects a distinct model-assisted question and RW3.4 PARTIAL qualifications are reviewed for the exact path | RW3.4 acceptance ledger; live-provider authorization remains closed |
| Team Experience retrieval/Context scenario | Blocked / deferred | A scenario explicitly requires retained-experience retrieval and a consumer contract is accepted | RW4-4 consumer contract, its own gate, and accepted Experiment A result or explicit Operator disposition before representation freeze |
| Claim-level knowledge-use/outcome attribution | Not required | Scenario asserts actual use or downstream outcome contribution | RW-D99/D133 mapping, authorization, and proofs |
| SignalDisposition / triage_signal | Not required | Selected scenario cannot be completed through existing authorized paths and demonstrably needs disposition | RW4-1B–F, RW4-2 Stage B, RW-5, RW4-3 and issue #199 |
| Thread creation/reactivation | Not required | Selected scenario requires a real lifecycle transition rather than fixture-seeded active Thread | Accepted Thread lifecycle owner and RW-5/RW4-5 gates |
| Production host and application DML identity | Not required for current in-process scenarios | A selected scenario needs an actual deployed API/CLI/worker or external authentication boundary | Separate host composition, transaction ownership, operational writer audit, exact grant design, and explicit implementation authorization |
| Scored newsroom value test | Blocked | Foundation exit, frozen corpus/brief/answer key/outcome reference/reviewer/configuration and explicit authorization | RW-0 and R8 delivery plan |

## 6. Stop conditions

Stop the affected scenario and return with evidence if:
- a required operation lacks an existing governed entrypoint;
- authority, Task ownership, Team/domain provenance, or allowed writes are unclear;
- a test relies on SQLite/in-memory behavior for a PostgreSQL guarantee;
- replay, rollback, or concurrency is not established for the exercised behavior;
- a proposed workaround introduces a second Task creator/lifecycle, caller/Event-only triage, hidden retained-experience input, or unaccepted write path;
- a result would require live network/provider access, production credentials, persistent database access, scoring, or a gated capability;
- a test asserts retrieval, retained-experience use, causal value, or treatment superiority without the required consumer/attribution contract and evidence.

A stop is a design/requirements finding, not permission to weaken the expected behavior.

## 7. Next steps and authorization boundary

This document freezes the selected scenario/proof contract and records the original CG-01/C-01 executions plus both CG-01 remediation attempts. The result-recording protocol is accepted and merged by PR #224; C-01 evidence was reconciled by PR #234; the corrected-baseline CG-01 remediation record was reconciled by PR #240. Protocol acceptance and documentation merges do not authorize further execution.

### 7.1 Evidence sufficiency decision — bounded exploratory use

**Decision: accept the existing observations as sufficient for bounded exploratory engineering use; do not authorize new CG-01 or C-01 executions at this stage.**

This acceptance is deliberately limited:
- The behavioral PASS observations may inform architecture investigation, implementation planning, debugging, and narrowly scoped engineering decisions about the paths actually exercised.
- All original and remediation execution records retain their existing overall **INCONCLUSIVE** protocol dispositions. No record is promoted to formal PASS, and the two CG-01 remediation attempts do not replace or upgrade the original CG-01 record.
- The combined CG-01 + C-01 initial technical scope remains **not fully passed**. This decision is not scenario closeout, R8-ready entry, formal R8 acceptance, production confidence, a treatment/value conclusion, or authorization for a broader campaign.
- Missing evidence must not be reconstructed from conversation output or silently waived. Existing raw artifacts remain immutable.
- A new execution is warranted only if a future milestone or acceptance decision specifically requires protocol-level scenario PASS, or if a demonstrated behavioral defect or changed executable contract makes a fresh test necessary. In that case, prepare a new run packet, assign a new formal Run ID, pin the exact source and command, demonstrate raw transcript capture of the manifest and both DB observations, retain the sanitized excerpt and checksums, and obtain separate explicit authorization before each scenario execution.

The rationale is that the current observations are useful and sufficiently grounded for exploratory decisions, while their evidence gaps prevent the stronger formal acceptance claim. Re-running solely to repair historical records would not change those historical records and is not justified now.

### 7.2 Remaining sequence and authorization boundary

1. **Completed:** reconcile this scope freeze with `docs/testing.md`, `PLAN.md`, and the CG-01 remediation specification so all CG-01 attempts and their distinct evidence dispositions are represented without changing the frozen scenario contract.
2. **Decision recorded above:** existing observations accepted for bounded exploratory use; no new evidence attempts authorized now.
3. If a future formal acceptance gate requires new evidence, prepare separate CG-01 and C-01 run packets with new formal Run IDs, exact source SHAs and commands, verified raw transcript capture, manifest and DB observations, sanitized excerpts, expected/observed matrices, checksums, and cleanup proof. Obtain separate explicit authorization before execution. Never rerun or rewrite a historical attempt.
4. Keep C-02, retrieval/Context, triage/disposition, production host/runtime, scoring, treatment comparison, and formal R8 behind their existing independent gates.
5. Review R8-ready entry criteria and authorize the state transition separately; passing CI or recording bounded test output is not the transition.

**Current disposition:** original CG-01 run INCONCLUSIVE; both CG-01 remediation attempts are behaviorally PASS but overall INCONCLUSIVE for their distinct evidence/provenance gaps; C-01 behavioral test PASS but overall evidence protocol INCONCLUSIVE. The combined initial scope is not fully passed. Project state remains Pre-R8-ready.


## Current execution-evidence reconciliation — 2026-12-01

This is the current status update and supersedes earlier statements in this document that the combined CG-01 + C-01 technical scope is still unpassed. It does not alter the frozen scenario contracts, historical execution table, or historical dispositions.

- **CG-01 Revision 9:** bounded behavioral and evidence-protocol PASS. Run `R8IT-CG01-20261201T105246Z-d3815a88`; source `56f2c7972631fb8d996322691ac329874932c4c9`; transcript SHA-256 `FB9808A4B238D1B8A47550EB086A8BA70F3EC5F6B86065DC24B0B78BAD245652`; excerpt SHA-256 `7D03FBC0584FDC6F59F918C5DB9711FF802C3F0A0C0FCC7286104B1CB6FCB92A`.
- **C-01:** bounded behavioral and evidence-protocol PASS. Run `R8IT-C01-20261201T144350Z-51e212b6`; invocation baseline `de2c46e3334c761251c35a0366b1809db45bc7d2`; executable source `8a48d090d823336e53e3f9d2aacdeb5036622ccd`; transcript SHA-256 `8AED79E5F49D711079FBDA1708EE07A1ABCF87CEB53B1487B150D9E0499CB8AA`; excerpt SHA-256 `730D038BEC043B7D0356913CFF846248BCDDA095ECACB2C828A60510AA6498B6`.
- Both attempts are distinct from earlier runs. Earlier FAIL/INCONCLUSIVE results remain unchanged.
- The combined selected technical scope is PASS only for the two frozen paths and stated limitations. Neither run proves retrieval/Context, claim-level knowledge-use attribution, SignalDisposition/triage, cross-origin canonicalization, production host identity/deployment, treatment comparison, scored RWN-01, or full RW-0–RW-5 foundation closure.
- Development state remains **Pre-R8-ready** pending a separate entry assessment and explicit state-transition authorization.
- **Interpreter qualification:** both 2026-12-01 runs preflight-observed Python 3.12.12 but used CPython 3.14.7 through uv. No Python 3.12.12 parity claim is made.
- C-01's transcript contains the APP_TEST role probe (`watch_test_app`) but no `APPLICATION_SESSION_ROLE_OBSERVATION` marker. No actual-session role observation is claimed for C-01.


## C-01 application-session identity preparation update — 2026-12-01

PR [#268](https://github.com/abtn/Watch-Architecture-Rev2/pull/268) was squash-merged at `f5fdc90369c97d586a8ff453c77c28636b1f87a3` after exact-head CI [#46679034740](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/46679034740) passed (1,379 passed, 1 skipped, 137 warnings). The merge adds an opt-in C-01 application-session identity path while preserving bootstrap behavior by default. The C-01 scenario is skipped during ordinary CI and is enabled only through its on-demand wrapper. The wrapper fails closed before Run ID allocation if the pinned executable source lacks the C-01 application-session wiring.

This preparation does **not** change the historical 2026-12-01 C-01 execution disposition or identity observation: that run used bootstrap `watch_test`; the runner-level `APP_TEST_DATABASE_ROLE_OBSERVATION` is not proof of actual application-session identity. The new `watch_test_app` path has not been exercised by the C-01 scenario. The C1–C4 implementation and dependency/grant audit are preparation evidence only, not a scenario PASS.

Before a future C-01 app-identity run, prepare and review a revised packet pinning the merged source `f5fdc90369c97d586a8ff453c77c28636b1f87a3`, wrapper blob `859a2c70619733125a3352acd3dd7f081527f97b`, test blob `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612`, preparation blob `587d7cb5ba1219cafbf6a8e4c433b39f962ebab7`, runner, image, command, fixture, identity, evidence outputs, and cleanup requirements. The wrapper's explicit app-identity mode also performs a pre-Run-ID source compatibility check. Ordinary CI's skip is not execution evidence. A separate explicit authorization naming the exact packet and one invocation remains mandatory; no Run ID may be allocated and no evidence may be created before that authorization.

**Current disposition:** the original frozen CG-01 + C-01 bounded technical scope remains PASS for the exact paths actually executed, with the recorded limitations. C-01 application-session identity remains **not yet demonstrated**. Project state remains **Pre-R8-ready**; this preparation does not satisfy R8-ready entry or authorize any gated capability.


## 9. Current-source execution reconciliation (2026-12-02)

This section supersedes the initial all-INCONCLUSIVE status in the document header and the earlier execution table only as to the current bounded result. Historical records and their original dispositions remain unchanged.

- **CG-01:** Revision 9 bounded application-identity execution passed on 2026-12-01; actual application Session was `watch_test_app`. See `docs/testing.md`, “CG-01 Revision 9 application-identity execution — PASS”.
- **C-01 failed application-identity attempt:** Run ID `R8IT-C01-20261202T092815Z-9bb7524c`; actual application Session was `watch_test_app`; the Plan INSERT failed because the disposable role's column-level grant omitted `stopped_reason` and `successor_plan_id`. This remains **FAIL** and its Run ID/evidence are immutable.
- **C-01 successful application-identity attempt:** Run ID `R8IT-C01-20261202T105559Z-906e9237`; frozen scenario source `f5fdc90369c97d586a8ff453c77c28636b1f87a3`; mainline baseline/provisioner source `a092b8c035db30343c11eddf8cc724a0d8f828f0`; packet blob `2bc80fcc2de255d6f247330acea0db799b6a832b`; wrapper blob `9c8ab8c15607d2c8305d560efeab005715241378`; provisioner blob `1e555057c36f0698091667d88c731bdd572ffb32`; test blob `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612`; runner blob `041494253fca55a6d11207d04d55d9959a5fc0b3`. Actual application `session_user` and `current_user` were both `watch_test_app`; disposable PostgreSQL 16.16 and Alembic head/current `0020_rw4_task_identity`; targeted test **1 passed**; static checks and cleanup passed.
- The successful run's metadata/raw-transcript/sanitized-excerpt SHA-256 values are recorded in `docs/testing.md` and were independently recomputed by the Operator. Evidence remains local and unchanged; no raw evidence files are committed.
- **Interpreter qualification:** preflight observed Python 3.12.12, while `uv` ignored the mismatched active environment and used CPython 3.14.7. No Python 3.12.12 runtime-parity claim is made.

The combined CG-01 + C-01 bounded technical scope is now **PASS for the exact frozen paths and stated limitations**. This updates technical evidence disposition only. It does not widen the two-scenario scope, close every integrated failure/concurrency cross-product, establish production host/deployment, or authorize R8-ready entry, formal/scored R8, or another execution. C-02 and retained-experience/retrieval remain deferred. The exact C-01 execution packet is a frozen, hash-pinned pre-execution artifact and is intentionally not edited to rewrite its historical authorization wording.


## 10. D6 criterion-4 proof reconciliation and acceptance — 2026-12-02

**Decision:** the Operator accepted the compositional proof-acceptance rule for the frozen CG-01 + C-01 scope. Criterion 4 is therefore **SATISFIED for these bounded paths**, with the limitations below. This is a scope-bounded proof disposition, not a claim that every negative/failure/concurrency combination has been integrated into one scenario.

### 10.1 Five-obligation claim-to-proof map

| Proof obligation | Integrated scenario evidence | Supporting component/regression evidence | Accepted assessment and boundary |
|---|---|---|---|
| Team/domain isolation | CG-01 and C-01 assert same-Team ownership for their exercised Thread, Task, Hypothesis, Signal and EvidenceLink relationships. C-01 asserts the exact source/Snapshot provenance chain. | `test_cross_team_hypothesis_signal_and_snapshot_references_fail_closed`; `test_cross_team_thread_reference_is_rejected_at_task_admission`; exact Team/action grant tests. | **Satisfied for exercised operations.** Foreign references and authorization mismatches fail closed at their owning service/admission boundaries. No claim about unexercised production host boundaries. |
| Provenance | CG-01 verifies fixture-seeded Signal/Snapshot evidence; C-01 verifies PlanAction-backed configured source identity, pinned policy, fake fetch, Signal/Snapshot bytes/hash, Task attribution, and exact quote/offset/hash EvidenceLink. | Plan/PlanAction provenance and policy tests; dispatcher source-identity tests; ingestion hash, attribution and rejection tests; WorldMemory quote/hash/offset tests. | **Satisfied for frozen paths.** CG-01's source is a fixture prerequisite; C-01 proves the configured-source intake composition. Neither establishes source truth or relevance. |
| Safe rejection / abstention | The frozen paths verify their accepted successful operation and do not claim general model-driven abstention. | Cross-Team/wrong-domain, wrong grant/action, unconfigured source, invalid hash, invalid quote/offset, and conflicting idempotency-key rejection tests. | **Satisfied for the rejection contracts relied upon by this scope.** No model uncertainty, retrieval abstention, or autonomous triage claim is made. |
| Atomicity | Integrated tests verify terminal state, Outcome/Event cardinality and successful commit behavior at the selected boundaries. | `test_database_failure_rolls_back_the_entire_valid_proposal_set`; `test_database_failure_rolls_back_signal_and_success_event`; TaskRuntime rollback/recovery tests. | **Satisfied compositionally at the relied-upon transaction boundaries.** Source intake and Operator update are distinct commits; a later Operator failure must not roll back an already committed intake. |
| Replay / concurrency | CG-01 and C-01 assert exact replay identity and no duplicate writes; C-01 rechecks request/commit/completion cardinality after replay. | Same-Task ingestion replay; Operator idempotency/conflicting-key tests; identical-request and competing-transition concurrency tests in the service suites. | **Satisfied compositionally for the exercised contracts.** A concurrent end-to-end C-01 journey and every possible interleaving are not claimed. |

### 10.2 Evidence layers and acceptance rule

Criterion 4 is evaluated using four complementary evidence layers:

1. **Integrated scenario assertions** establish the intended successful journey, persisted end state, provenance, and exact replay behavior for each frozen path.
2. **Component/regression tests** establish rejection, isolation, rollback, recovery, idempotency and concurrency contracts at the service or transaction boundary that owns each invariant.
3. **Disposable PostgreSQL execution** establishes the database behavior relied upon by the selected paths, including the exercised constraints, transactions, role boundary and locking behavior.
4. **Execution/evidence records** bind the accepted observations to exact source/test pins, Run IDs, transcript integrity and cleanup. The C-01 wrapper manifest is not a complete database-state export; detailed persisted assertions belong to the pinned scenario test.

A proof is sufficient when every invariant actually relied upon by CG-01/C-01 maps to an assertion or existing component proof at its owning boundary, and the combined evidence does not depend on an unproven behavior. An exhaustive cross-product is not a default requirement. Add integrated failure injection only when a concrete, scope-relevant invariant is not established by the existing boundary proofs or when a future change moves/combines transaction boundaries.

### 10.3 Explicit residual limitations

- No complete integrated negative/failure/concurrency cross-product is claimed.
- No concurrent full C-01 intake-to-Operator journey is claimed.
- The source-intake commit and Operator-update commit are separate transaction boundaries; they must not be represented as one atomic transaction.
- No model-driven abstention, retrieval/Context, Team Experience use, SignalDisposition/triage, Thread creation/reactivation, live provider, cross-origin canonicalization, production host/runtime, treatment effect or scored RWN-01 capability is established.
- The C-01 wrapper manifest does not independently reconstruct every persisted database assertion; the frozen test owns the detailed database assertions.
- Historical FAIL/INCONCLUSIVE execution records remain immutable.

**Criterion-4 disposition:** **SATISFIED for the exact frozen CG-01 + C-01 technical scope, under the accepted compositional proof model and stated limitations.** This does not satisfy criterion 1, establish all six R8-ready entry criteria, authorize additional execution, or authorize an R8-ready transition. Project state remains **Pre-R8-ready**.
