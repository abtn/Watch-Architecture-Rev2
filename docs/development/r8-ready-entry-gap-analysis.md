# R8-ready entry review and gap analysis

**Latest reconciliation:** 2026-12-02 — R8-S5 separately authorizes the Pre-R8-ready → R8-ready transition for the accepted CG-01 + C-01 Path A scope; see §13 and [the R8-S5 decision record](r8-s5-operator-r8-ready-transition-authorization.md). R8-S4 scope acceptance is in [the R8-S4 record](r8-s4-operator-scope-acceptance.md); R8-S3 evidence reconciliation is in [the R8-S3 record](r8-s3-controlled-internal-test-readiness-reconciliation.md); R8-S2 no-capability-expansion decision is in §10; R8-S1 planning decisions and operating protocol are in §9 and [the controlled internal-test operating protocol](r8-ready-internal-test-operating-protocol.md). Sections 3, 6–8 and 9–12 retain their dated historical assessments and decisions.  
**Review date (historical baseline):** 2026-12-01  
**Repository review baseline:** `main` at `a77b682dc374dc7fb0d678df18e8e60f79772421`  
**Relevant implementation baselines:** CG-01/C-01 bounded technical scope and December 1 execution records in `docs/testing.md`; C-01 application-identity preparation merged by PR #268 at `f5fdc90369c97d586a8ff453c77c28636b1f87a3`; C-01 execution-packet/wrapper reconciliation merged by PR #269 at `a77b682dc374dc7fb0d678df18e8e60f79772421`.  
**Current disposition (R8-S5, 2026-12-02):** R8-ready entry is **SATISFIED for the bounded CG-01 + C-01 Path A internal-testing scope only**. This authorization does not imply production readiness, Full Design completion, or formal/scored R8.

## 1. Executive decision

**Current disposition (R8-S5, 2026-12-02): R8-ready for the bounded CG-01 + C-01 Path A internal-testing scope only.** The final six-criterion assessment and authorization boundary are in §13. Sections 7–12 preserve the preceding evidence, scope, and decision history.

The selected technical scope remains exactly CG-01 and C-01. Both frozen in-process paths have bounded application-identity technical PASS evidence: CG-01 Revision 9 on 2026-12-01 and C-01 on 2026-12-02. The successful C-01 run is `R8IT-C01-20261202T105559Z-906e9237`; actual application `session_user` and `current_user` were both `watch_test_app`. The exact disposable `plans` INSERT allow-list preflight passed. The earlier C-01 failure, `R8IT-C01-20261202T092815Z-9bb7524c`, remains an immutable historical FAIL and is not upgraded by the later success. Detailed pins, hashes, interpreter qualification, and cleanup are recorded in `docs/testing.md` and summarized in §7.2.

At the time of the D6 assessment, criterion 4 was **SATISFIED for the bounded CG-01 + C-01 paths**, while criterion 1 remained **PARTIAL** pending the separate transition authorization. R8-S5 subsequently supplied that authorization; the current disposition is in §13. Criteria 2–6 retain their bounded qualifications.

The December 1 assessment in §3 and its related pre-execution identity statements are historical and superseded by the 2026-12-02 post-execution reassessment in §7 and D6 decision in §8. They are retained as history, not current status.

**This report authorizes no further scenario invocation, Run ID allocation, evidence creation, production/persistent database operation, migration/grant/role change, live provider, retrieval/Context, SignalDisposition/triage, treatment/scoring, or R8-ready transition.** The successful C-01 packet/run is historical evidence, not continuing execution authorization.

## 2. Authority and scope reviewed

The controlling entry criteria are in [R8 development states §2.5](r8-development-states.md). The delivery sequence and Path A exclusions are in [R8 delivery plan](r8-delivery-plan.md). The selected technical scenarios and their capability/proof matrix are in [the internal-test scope and proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md). Current milestone state is owned by [PLAN.md](../../PLAN.md), and detailed run records are in [docs/testing.md](../testing.md).

The six R8-ready entry requirements are:

1. Frozen, bounded R8-ready scope and explicit authorization for the implementation/test slice.
2. Runnable end-to-end path through the shared authority boundary.
3. Passing focused tests and real-PostgreSQL proofs for invariants relied upon by that path.
4. Verified Team/domain isolation, source provenance, safe rejection/abstention, and atomicity/replay for exercised operations.
5. Reproducible fixtures, baseline, logs/results, exact tested SHA, and verified disposable-database cleanup.
6. Documented unimplemented Full Design requirements and known test limitations.

The selected initial technical scope remains CG-01 plus C-01. It is not a treatment/value experiment and does not establish retrieval/Context, claim-level knowledge-use attribution, SignalDisposition/triage, cross-origin canonicalization, production host identity/deployment, or scored RWN-01.

## 3. Historical pre-execution evidence and entry-criteria assessment — 2026-12-01 (superseded)

**Historical record only.** The criterion scores and C-01 application-identity status in this section describe the pre-execution review on 2026-12-01. They are not the current assessment. The 2026-12-02 successful C-01 application-identity run and updated six-criterion assessment are recorded in §7; D6's accepted criterion-4 disposition and controlled-scope decision are recorded in §8. Do not use this historical table to determine current readiness.

| # | Requirement | 2026-12-01 assessment at that time | Evidence and remaining gap |
|---|---|---|---|
| 1 | Frozen scope and explicit slice authorization | **PARTIAL** | CG-01/C-01 technical contracts and bounded test-only implementation are frozen and the December 1 runs were separately authorized. The technical freeze does not itself freeze the complete controlled R8-ready scope or authorize the R8-ready transition. A distinct scope decision and transition authorization remain outstanding. |
| 2 | Runnable end-to-end path through shared authority | **SATISFIED for the selected in-process technical paths** | The bounded CG-01 and C-01 scenarios passed on their exact authorized paths. This is not a production host/deployment proof and does not claim capabilities outside those scenarios. |
| 3 | Focused tests and real-PostgreSQL proofs | **PARTIAL** | The December 1 CG-01 and C-01 bounded runs passed, including disposable PostgreSQL verification. CG-01's selected Operator path was observed using `watch_test_app`. C-01's December 1 run used bootstrap `watch_test`; the newer C-01 opt-in application-identity wiring is prepared and CI-tested but has not been exercised by the C-01 scenario. Therefore C-01's end-to-end non-superuser application-session boundary is not yet demonstrated. |
| 4 | Isolation, provenance, safe failure, atomicity, replay | **PARTIAL** | The frozen scenario proof matrix and bounded runs cover the exercised same-Team/domain, provenance, evidence, replay, and atomicity behavior within their stated scope. Existing component/regression coverage supports additional negative and failure paths, but no broader integrated failure cross-product is claimed. C-01 under `watch_test_app` remains unproven. |
| 5 | Reproducible fixtures, exact SHA, logs, cleanup | **PARTIAL, with current bounded-run PASS** | The December 1 CG-01 Revision 9 and C-01 runs have raw transcripts, sanitized excerpts, metadata, independently verified hashes, exact pins, and reported cleanup/environment restoration. Earlier CG-01/C-01 attempts retain their original FAIL/INCONCLUSIVE dispositions; they are not repaired or upgraded by later runs. The interpreter qualification remains: preflight observed Python 3.12.12 while uv used CPython 3.14.7; no Python 3.12.12 parity claim is made. |
| 6 | Full Design exclusions and known limitations documented | **SATISFIED for the currently selected scope** | Path A and the deferral records identify SignalDisposition/triage, retrieval/Context, attribution, RW-5, production host/runtime, live providers, scored value-harness work, and other Full Design capabilities as deferred or separately gated. Reassess if the controlled scenario scope expands. |

### 3.1 Database identity: historical 2026-12-01 disposition (superseded)

The former statement that all selected application operations still run under bootstrap identity is no longer accurate as a general statement: CG-01 has a separately authorized successful application-identity run. The C-01 situation is different and must not be conflated with it.

- **CG-01:** the December 1 Revision 9 execution observed the actual application Session as `watch_test_app` and passed its selected bounded checks.
- **C-01, December 1 original run:** used bootstrap `watch_test`. The runner's `APP_TEST_DATABASE_ROLE_OBSERVATION` proves that app-role credentials could connect, not that C-01 application Sessions used them.
- **C-01 preparation:** PR [#268](https://github.com/abtn/Watch-Architecture-Rev2/pull/268) merged opt-in `c01_session_factory` selection, service wiring, regression tests, scenario on-demand gating, and wrapper support. Default behavior remains bootstrap-preserving.
- **C-01 packet/wrapper:** PR [#269](https://github.com/abtn/Watch-Architecture-Rev2/pull/269) merged the corrected source/test pins and proposed execution packet. The packet remains **NOT AUTHORIZED**.
- **Outstanding proof:** a separately authorized C-01 scenario run must emit and validate the actual `APPLICATION_SESSION_ROLE_OBSERVATION` as `watch_test_app`, and satisfy the packet's exact source, command, image, fixture, evidence, and cleanup contract.

Do not state that C-01 application identity is satisfied merely because the selector, wrapper option, or CI contract tests exist. Do not treat the original C-01 behavioral PASS as proof of the later opt-in identity path.

### 3.2 Historical privilege-footprint analysis and PR #222 context

PR [#222](https://github.com/abtn/Watch-Architecture-Rev2/pull/222) remains open and unmerged by explicit project direction. Its source-level DML/row-lock inventory is useful review input, not an accepted physical DDL contract or grant manifest.

The earlier scenario-scoped analysis remains relevant as a design constraint:

- Separate bootstrap/fixture setup, migration, application-under-test, evidence inspection, and cleanup authority where their boundaries require it.
- Use one shared application identity for the composed services participating in the same caller-owned transaction; do not create per-Python-class logins that split a transaction without creating a real process boundary.
- Grant only operation-specific DML on relations/columns actually written by the selected path.
- Row-lock requirements on lock-only relations do not justify blanket UPDATE grants. Preserve lock mode and ordering; use only a separately reviewed, fixed, owner-controlled helper where justified.
- Do not use UPDATE on `id`, broad table UPDATE, owner membership, or bootstrap-superuser credentials as shortcuts.
- Refresh the inventory against exact source and actual scenario call sites before proposing any privilege change.

PR #268's preparation implements a disposable-test opt-in path and audited service wiring; it does not convert PR #222 into an accepted RW4-1 DDL contract, nor authorize production grants or persistent role changes.

### 3.3 Historical evidence distinctions as recorded on 2026-12-01

The following distinctions are mandatory:

- CG-01 Revision 9 on December 1: bounded behavioral and evidence-recording **PASS** for its exact path, including actual `watch_test_app` application-session observation.
- C-01 December 1 original run: bounded behavioral and evidence-recording **PASS** for its exact path under bootstrap `watch_test`; not an application-identity proof.
- Earlier C-01 November 29 run: **INCONCLUSIVE — EVIDENCE / OBSERVABILITY**.
- Earlier CG-01 attempts: retain their recorded FAIL/INCONCLUSIVE dispositions.
- CG-01 and C-01 December 1 PASS records do not rewrite, upgrade, or reconstruct historical attempts.

See [docs/testing.md](../testing.md) for run IDs, source pins, transcript/excerpt hashes, cleanup, and interpreter qualifications.

## 4. Current scope and deferment interpretation

The accepted controlled technical scope remains exactly **CG-01 + C-01**, under Path A. Both bounded in-process paths have successful application-identity evidence. The D6 compositional proof model is accepted for criterion 4; it does not expand the scenario set or imply that the complete R8-ready entry decision has been made.

The following capabilities remain deliberately outside the current technical scope and are not blockers while no test or product claim depends on them:

- C-02 `update_thread` and its remaining RW3.4 qualifications.
- RW4-4 retrieval/Context and retained-experience use.
- RW-D99/D133 claim-level knowledge-use attribution.
- SignalDisposition and `triage_signal` (Path A deferral).
- RW-5 decay and dormant Thread reactivation.
- Cross-origin canonicalization.
- Production host/composition root, scheduler, deployment, and production identity.
- Live model providers, RWN-01, treatment comparison, scoring, and formal/scored R8.

These become blockers only if a selected internal test or product claim relies on them. Do not implement them speculatively to make the entry checklist appear complete. If the test objective changes from governed-path technical verification to retained-experience retrieval, reasoning quality, or claim-level attribution, stop and define the missing consumer/capability contracts, proof obligations, and authorization before execution.

PR #222 remains intentionally open and unmerged as the draft RW4-1 physical DDL contract. Its design work is separate from the bounded CG-01 + C-01 technical acceptance and is not a prerequisite for silently expanding this test scope.

## 5. Current sequenced path to a controlled internal-test decision

| Step | Action | Exit evidence / decision | Authorization boundary |
|---|---|---|---|
| 1 | **Confirm the controlled internal-test objective and scope.** Keep CG-01 + C-01 as the bounded technical baseline unless the Operator explicitly selects a different objective. | One current scope statement; each capability classified Required / Not required / Unknown / Blocked; limitations and reopen triggers named. | Scope selection/expansion is an explicit decision. No scenario run is implied. |
| 2 | **Define the internal-test operating protocol.** Specify intended questions, users/participants, environment boundaries, accepted observations, evidence handling, stop conditions, and claims that the test cannot support. | Reviewed protocol tied to the exact CG-01 + C-01 frozen contracts and current evidence. | Planning/review only; no new Run ID, evidence creation, or scenario invocation. |
| 3 | **Decide whether any additional capability slice is genuinely required.** For retained-experience/reasoning claims, assess retrieval/Context and RW-D99/D133 attribution as separate design and proof work. | A narrow gap-to-capability map, or an explicit finding that no added slice is needed for the technical test objective. | No implementation or scope expansion is implied; each slice needs separate approval. |
| 4 | **Reassess all six R8-ready entry criteria against the selected controlled scope.** Use the current assessment in §8.3 and preserve the bounded qualifications and historical dispositions. | Current six-criterion assessment with evidence, residual risks, and explicit criterion-1 decision. | Assessment only; no automatic state transition. |
| 5 | **Make a separate R8-ready entry decision only if justified.** Record the exact baseline, controlled scope, deferred Full Design work, residual risks, and acceptance evidence. | Explicit Operator decision recorded in `PLAN.md`, supported by all applicable entry criteria. | R8-ready transition requires separate explicit authorization. |

## 6. Immediate next action — historical checkpoint, superseded 2026-12-02

At the time of the pre-execution review, the next proposed action was to review the C-01 application-identity packet and, if satisfactory, request separate authorization for one on-demand `watch_test_app` run. That review and the separately authorized execution are now recorded in the 2026-12-02 D1–D5 reconciliation and `docs/testing.md`. The successful bounded run does not authorize another invocation.

The historical prohibitions in this checkpoint remain binding: do not run a scenario to repair historical records; do not merge PR #222 as a shortcut; and do not implement production grants, persistent role changes, or physical RW4-1 DDL under this report.

At the time of this pre-execution checkpoint, the project remained **Pre-R8-ready**. R8-S5 later authorized the bounded transition; see §13.


## 7. Post-execution reassessment — 2026-12-02

**Repository baseline:** `main` at `a092b8c035db30343c11eddf8cc724a0d8f828f0`.  
**Evidence source:** the immutable C-01 execution records in `docs/testing.md`, the current-source scope/proof reconciliation, and the Path A capability matrix.  
**Historical disposition at the §7 post-execution reassessment:** **Pre-R8-ready; R8-ready entry criteria were not all satisfied at that point.** This section supersedes stale C-01 application-identity statements and the 2026-12-01 criterion scores; it does not rewrite that historical review. R8-S5 later authorized the transition; see §13.

### 7.1 Updated six-criterion assessment

| # | R8-ready entry requirement | D6-time assessment | Evidence and remaining gap at that time |
|---|---|---|---|
| 1 | Frozen, bounded R8-ready scope and explicit authorization for the implementation/test slice | **PARTIAL** | CG-01 + C-01 technical scope and exact bounded test paths remain frozen; their individual executions were separately authorized. This does not itself establish the complete controlled R8-ready scope decision or authorize the R8-ready state transition. |
| 2 | Runnable end-to-end path through the shared authority boundary | **SATISFIED for the selected in-process technical paths** | CG-01 Revision 9 and C-01 application-identity paths both passed for their exact frozen in-process paths. No production host/deployment claim is made. |
| 3 | Focused tests and real-PostgreSQL proofs for relied-upon invariants | **SATISFIED for the bounded paths** | Both selected paths passed focused tests against disposable PostgreSQL. C-01 used actual `watch_test_app` application sessions; the effective `plans` INSERT privilege set was exactly the 13-column allow-list with no table-level INSERT. Alembic head/current were `0020_rw4_task_identity`. This is a disposable test identity proof, not production grants or deployment. |
| 4 | Team/domain isolation, provenance, safe rejection/abstention, atomicity, and replay for exercised operations | **SATISFIED for bounded CG-01 + C-01 paths** | Integrated successful-journey assertions plus component/regression proofs at owning service/transaction boundaries, disposable PostgreSQL evidence and immutable execution records, under the accepted compositional model in §8. Limitations remain explicit; no exhaustive integrated cross-product claim. |
| 5 | Reproducible fixtures/baseline/logs/results, exact tested SHA, verified disposable DB cleanup | **SATISFIED for the bounded runs, with interpreter qualification** | C-01 Run ID `R8IT-C01-20261202T105559Z-906e9237` records exact packet/wrapper/provisioner/test/runner/scenario pins, metadata, raw transcript and sanitized excerpt; the Operator independently recomputed all three artifact hashes and they match metadata. Disposable container/anonymous-volume cleanup, environment restoration, and worktree cleanup passed. Preflight observed Python 3.12.12, while `uv` actually used CPython 3.14.7; no 3.12.12 runtime-parity claim is made. |
| 6 | Unimplemented Full Design requirements and known limitations documented | **SATISFIED for the selected scope** | Path A deferrals, retrieval/Context and attribution boundaries, SignalDisposition/triage, RW-5, production host/runtime, live providers, RWN-01, treatment/scoring, and known proof limitations remain documented and gated. |

### 7.2 C-01 identity and privilege disposition

The C-01 application-identity gap is closed for the frozen one-source path. The successful Run ID is `R8IT-C01-20261202T105559Z-906e9237`; actual application `session_user` and `current_user` were both `watch_test_app`. The exact disposable Plan INSERT privilege preflight passed. The earlier Run ID `R8IT-C01-20261202T092815Z-9bb7524c` remains **FAIL** due to the missing `stopped_reason` and `successor_plan_id` column grants. PR #271 corrected the disposable grant and exact schema-derived test; PR #272 corrected and pinned the provisioner staging/preflight path. Neither correction rewrites the failed run.

The successful C-01 result uses frozen scenario source `f5fdc90369c97d586a8ff453c77c28636b1f87a3`, packet blob `2bc80fcc2de255d6f247330acea0db799b6a832b`, wrapper blob `9c8ab8c15607d2c8305d560efeab005715241378`, provisioner blob `1e555057c36f0698091667d88c731bdd572ffb32`, test blob `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612`, and runner blob `041494253fca55a6d11207d04d55d9959a5fc0b3`. The provisioner was sourced from mainline baseline `a092b8c035db30343c11eddf8cc724a0d8f828f0`. The full execution and SHA-256 record is in `docs/testing.md`.

### 7.3 Remaining proof and decision gaps

- At the time of this §7 assessment, the frozen CG-01 + C-01 scope was a bounded technical scope and criterion 1 remained partial. R8-S4 and R8-S5 subsequently recorded scope acceptance and separate transition authorization; see §13.
- **Historical pre-D6 assessment:** criterion 4 was partial because the scenarios did not integrate every negative/failure/concurrency interleaving. D6 accepted the compositional proof model and superseded that score for the exact frozen scope; see §8. The absence of an exhaustive integrated cross-product is retained as a limitation, not treated as a missing proof by itself.
- The C-01 wrapper records selected observations and provenance but is not a complete database-state export. Detailed persisted Signal/Snapshot/EvidenceLink assertions are owned by the frozen, pinned scenario test.
- CPython 3.14.7 is the interpreter used by `uv`; Python 3.12.12 was only the preflight/host observation. If 3.12.12 parity becomes a requirement, it needs a separately reviewed environment correction and new authorization before another scenario run.
- Historical C-01 and CG-01 FAIL/INCONCLUSIVE records remain immutable. No attempt is authorized to reconstruct or rerun them.

### 7.4 Sequenced path from this review

1. **Completed by the D1–D5 documentation reconciliation in PR #273:** the current evidence baseline is recorded across `docs/testing.md`, the scope/proof freeze, capability matrix, this gap analysis, and `PLAN.md`, preserving exact Run IDs, pins, evidence hashes, cleanup, and interpreter qualification. Reconfirm this baseline if any of those artifacts changes.
2. **Completed by D6:** map criterion-4 obligations to integrated scenario assertions and component/regression proofs, record the compositional acceptance rule, and obtain the Operator's separate acceptance of that proof model.
3. **Completed by D6:** retain the controlled technical scope at exactly CG-01 + C-01 and record required/not-required/deferred capabilities and residual risks.
4. **At the §7 assessment date:** criterion 4 was SATISFIED for the bounded paths; criterion 1 remained PARTIAL. R8-S4 and R8-S5 subsequently completed the required Operator decisions. Reassess all six criteria if the controlled scope or evidence changes.
5. **Future separate gate:** request an R8-ready transition authorization only if every applicable entry criterion is supported. Record the exact baseline and explicit decision in `PLAN.md` before any transition.

At the time of the §7 assessment, no R8-ready transition had been authorized. R8-S5 subsequently authorized only the bounded state transition; the prohibitions on scenario execution, Run ID allocation, evidence creation, production/persistent DB operation, migration/grant/role change, live provider, retrieval/Context, SignalDisposition/triage, and treatment/scoring remain in force.


## 8. D6 criterion-4 proof disposition and controlled-scope decision — 2026-12-02

**Operator decision:** accepted the proposed compositional proof-acceptance rule for the existing frozen CG-01 + C-01 technical scope. No scope expansion was accepted.

### 8.1 Criterion-4 reassessment

Criterion 4 — Team/domain isolation, provenance, safe rejection/abstention, atomicity and replay for exercised operations — is **SATISFIED for the bounded CG-01 + C-01 paths**.

This replaces the §7.1 criterion-4 **PARTIAL** score as the current assessment. The earlier score remains a historical pre-D6 assessment; its statement that a full integrated failure cross-product is absent remains factually true, but is no longer treated as an unsatisfied proof obligation by itself.

The accepted basis is the five-obligation map in [the internal-test scope and proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md) §10 and [the Path A capability matrix](r8-ready-scope-and-capability-matrix.md) §9:
- integrated CG-01/C-01 assertions prove the selected successful journeys, persisted provenance, terminal state and exact replay;
- existing component/regression tests prove Team/domain and grant rejection, source/quote validation, rollback/recovery, idempotency and concurrency at their owning boundaries;
- disposable PostgreSQL execution supports the database guarantees relied upon by the selected paths; and
- immutable execution records bind results to exact pins, Run IDs, transcript hashes and cleanup.

A full integrated negative/failure/concurrency cross-product is not required by default. It becomes necessary only when a concrete relied-upon invariant is not established at its owning boundary, or a future design change invalidates the existing compositional proof.

The acceptance does **not** claim a concurrent full C-01 journey, all possible interleavings, model-driven abstention, workflow-wide atomicity, or a complete wrapper database-state export. Source intake and Operator update remain distinct commits; the later operation must not be represented as rolling back the earlier committed intake.

### 8.2 Separate controlled-scope decision

The controlled technical scope remains exactly:
1. **CG-01** — experience-free authenticated Operator-update baseline.
2. **C-01** — one configured synthetic source intake followed by authenticated Operator update.

Path A remains selected. C-02, retrieval/Context, retained-experience use, SignalDisposition/triage, Thread creation/reactivation, cross-origin canonicalization, live providers, production host/runtime, treatment comparison and scored RWN-01 remain deferred, blocked or outside this scope under their existing gates.

The proof model is integrated success-path evidence plus component/regression evidence at owning service/transaction boundaries, supported by disposable PostgreSQL and exact execution/evidence records. No new test harness or scenario is justified by the current map.

### 8.3 D6-time six-criterion assessment (historical; superseded by R8-S5)

| # | R8-ready entry requirement | Current assessment | Evidence and remaining gap |
|---|---|---|---|
| 1 | Frozen, bounded R8-ready scope and explicit authorization for the implementation/test slice | **PARTIAL at D6 time** | The Operator had not yet recorded the R8-S4 scope acceptance or R8-S5 transition authorization. Those later decisions satisfy criterion 1; see §13. |
| 2 | Runnable end-to-end path through the shared authority boundary | **SATISFIED for the selected in-process technical paths** | CG-01 Revision 9 and C-01 application-identity paths passed for their exact frozen in-process paths. No production host/deployment claim. |
| 3 | Focused tests and real-PostgreSQL proofs for relied-upon invariants | **SATISFIED for the bounded paths** | Both selected paths passed focused tests against disposable PostgreSQL; C-01 used actual `watch_test_app` application sessions and the exact 13-column Plan INSERT allow-list, without table-level INSERT. |
| 4 | Team/domain isolation, provenance, safe rejection/abstention, atomicity and replay for exercised operations | **SATISFIED for bounded CG-01 + C-01 paths** | Integrated success-path assertions plus component/regression proofs at owning boundaries, disposable PostgreSQL evidence and immutable execution records, under the accepted compositional model in §8.1. Limitations are explicit; no exhaustive integrated cross-product claim. |
| 5 | Reproducible fixtures/baseline/logs/results, exact tested SHA, verified disposable DB cleanup | **SATISFIED for the bounded runs, with interpreter qualification** | Exact pins, Run IDs, metadata/raw/sanitized hashes, cleanup and environment restoration are recorded. C-01 used CPython 3.14.7 through `uv`; no Python 3.12.12 parity claim. |
| 6 | Unimplemented Full Design requirements and known limitations documented | **SATISFIED for the selected scope** | Path A deferrals, retrieval/Context, attribution, triage, RW-5, production host/runtime, live providers, RWN-01, treatment/scoring and proof limitations remain documented and gated. |

**Historical §8 disposition:** overall entry was NOT SATISFIED because criterion 1 remained PARTIAL at the time of the D6 decision. R8-S5 later supplied the separate authorization; the current final disposition is in §13.

### 8.4 Authorization and stop boundary

At the time of D6, this was a documentation/evidence-assessment decision only and did not authorize the R8-ready transition. R8-S5 subsequently authorized only that bounded state transition. No scenario invocation, Run ID allocation, evidence creation, production/persistent database operation, migration/grant/role change, live provider, retrieval/Context, SignalDisposition/triage, or treatment/scoring is authorized. Historical FAIL/INCONCLUSIVE records and the frozen C-01 execution packet remain unchanged.


## 9. R8-S1 controlled internal-test planning decision (2026-12-02)

The Operator accepted the following planning choices:

| Decision | Accepted value | Boundary |
|---|---|---|
| Purpose | Technical operability only | No model-quality, retained-knowledge, usability, treatment-effect or scored-value claim |
| Environment | Disposable isolated environment | Synthetic data; no production host, credentials, persistent production database or live provider |
| Scope | Frozen CG-01 + C-01 | No C-02, retrieval/Context, triage, Thread lifecycle expansion or other capability added |
| Authorization | Planning/documentation only | No scenario invocation, Run ID allocation, evidence creation, environment provisioning/mutation, implementation or state transition |

The detailed objective, preflight contract, logical sequence, acceptance/disposition model, stop conditions and future evidence requirements are specified in [the R8-S1 controlled internal-test operating protocol](r8-ready-internal-test-operating-protocol.md).

**R8-S1 planning disposition (historical):** decisions reconciled. This settled the purpose/environment/scope/authorization choices for planning; it did not authorize execution or implementation and did not satisfy R8-ready criterion 1 at that time. R8-S5 later authorized the bounded state transition.

**R8-S2 disposition (accepted 2026-12-02):** no demonstrated missing capability blocks the accepted technical-operability objective. Retain exactly CG-01 + C-01; add no capability. The detailed dependency assessment and limitations are recorded in §10. Any future change to the objective or any claim that depends on an excluded capability requires a new, specific scope decision.

**R8-S1 authorization boundary (historical):** no CG-01/C-01 invocation, Run ID allocation, evidence creation, disposable environment provisioning or mutation, source/test/schema/migration/grant/role/runtime implementation, production/persistent database operation, live provider, campaign expansion or R8-ready transition was authorized by the planning decision. R8-S5 later authorized only the bounded state transition; all other exclusions remain.


## 10. R8-S2 missing-capability decision (2026-12-02)

**Operator disposition: ACCEPTED — NO CAPABILITY EXPANSION.** This assessment is limited to the R8-S1 objective: technical operability of the frozen CG-01 + C-01 paths in a disposable isolated environment. It is not a general architecture-completeness assessment.

### 10.1 Dependency result

No demonstrated missing capability blocks any of the four accepted R8-S1 test claims:

1. **CG-01 authenticated Operator-update baseline:** the frozen path and bounded application-identity technical evidence exist.
2. **C-01 configured synthetic-source intake followed by authenticated Operator update:** the frozen one-source path and bounded application-identity technical evidence exist.
3. **Authority, Team/domain isolation, provenance, transaction and replay guarantees for exercised operations:** the integrated assertions, component/regression proofs at owning boundaries, and disposable PostgreSQL evidence are sufficient under the D6 compositional proof model for this bounded scope.
4. **Reproducibility and independent review:** exact source/test/artifact pins, Run IDs, transcript integrity, metadata, and cleanup records are defined and preserved for the existing bounded evidence.

The accepted objective does not require model-assisted Thread updating, retained-experience retrieval, claim-level knowledge-use attribution, SignalDisposition/triage, Thread creation/reactivation, cross-origin canonicalization, a production host/runtime, live model providers, treatment comparison, scored RWN-01, or the full RW-0–RW-5 foundation. These capabilities do not become prerequisites merely because they exist elsewhere in the architecture.

### 10.2 Capability disposition

| Capability / boundary | R8-S1 dependency | R8-S2 disposition | Preserved limitation or gate |
|---|---|---|---|
| CG-01 authenticated Operator update | Directly exercised | **Required — satisfied for bounded path** | In-process technical path only; not production host/deployment proof |
| C-01 configured synthetic-source intake and Operator update | Directly exercised | **Required — satisfied for bounded path** | One configured synthetic source; no cross-origin canonicalization claim |
| Application identity and disposable PostgreSQL role boundary | Relied upon by selected paths | **Required — satisfied for bounded exercised contract** | Does not establish persistent production roles or deployed runtime identity |
| Team/domain isolation, provenance, terminal outcomes and replay | Directly asserted or relied upon | **Required — satisfied compositionally** | D6 proof model; no exhaustive integrated interleaving/cross-product claim |
| Component rejection, rollback, recovery and concurrency proofs | Support selected invariants | **Required — satisfied at owning boundaries** | Integrated failure injection only if a concrete invariant lacks an owning-boundary proof or transaction boundaries change |
| C-02 \`update_thread\` | No selected scenario invokes it | **Not required** | RW3.4 qualifications and provider gate remain independent |
| Retrieval/Context and retained-experience use | No selected scenario makes this claim | **Not required** | RW4-4 consumer contract/proofs remain separate |
| RW-D99/RW-D133 claim-level knowledge-use attribution | No selected claim requires it | **Not required** | Separate mapped slice, authorization and proof obligations remain binding |
| SignalDisposition / \`triage_signal\` | No selected scenario performs disposition/triage | **Not required** | RW4-1/RW4-2/RW-5 design and implementation gates remain binding |
| Thread creation/reactivation and broader RW-5 | Both paths use fixture-seeded active Threads | **Not required** | Thread lifecycle remains a separate capability and gate |
| Cross-origin canonicalization | C-01 uses one configured source | **Not required** | No cross-origin equivalence or arbitration claim |
| Production host/runtime and live provider | Objective is disposable in-process technical operability | **Not required** | No deployment, production identity, network-provider or operational readiness claim |
| Treatment comparison, scoring and RWN-01 | Explicitly outside objective | **Not required** | Full Design foundation exit and frozen value-harness gates remain binding |
| RW4-1 physical DDL contract | Separate Full Design gate | **Separate gate; not an R8-S1 prerequisite** | PR #222 remains intentionally open; no physical DDL acceptance inferred |

No item was classified **Unknown** for the accepted R8-S1 claims: each dependency is either already evidenced within the bounded scope, not required by the objective, or retained as a separate gate. This does not convert excluded capabilities into completed work.

### 10.3 Limitations and reopen triggers

- **Production deployment:** the existing in-process composition does not prove deployed API authentication, worker identity/lifecycle, production transaction ownership, or production database writer privileges. Reopen only if the objective changes to deployment-level operability.
- **Retrieval and attribution:** no retained Team Experience retrieval or claim-level knowledge-use attribution is established. Reopen only if a future claim requires retained-knowledge use or attribution.
- **Thread lifecycle:** the selected scenarios use pre-existing active Threads and do not prove creation, dormant reactivation, decay, or broader RW-5 behavior. Reopen only if a selected scenario requires those operations.
- **Cross-origin intake:** one configured source does not prove cross-origin canonicalization. Reopen only if a scenario requires same-Team cross-origin deduplication/arbitration.
- **SignalDisposition/triage and C-02:** remain separate Full Design/consumer capabilities and are not partially enabled as a workaround.
- **RW4-1 physical DDL:** remains a separate Full Design gate and is not waived by this R8-S2 decision.

### 10.4 Accepted scope and authorization boundary

The selected scope remains exactly **CG-01 + C-01**. The accepted proof model remains D6's integrated successful-journey assertions plus component/regression proofs at owning service/transaction boundaries, disposable PostgreSQL evidence, and exact execution/evidence records. No exhaustive integrated failure/concurrency cross-product is added.

At the time of R8-S2, this was a planning/documentation decision only and criterion 1 remained **PARTIAL**. R8-S2 did not authorize scenario invocation, Run ID allocation, evidence creation, disposable environment provisioning or mutation, implementation, production/persistent database operation, live provider, scope expansion, or the state transition. R8-S5 later granted the separate bounded state-transition authorization; all other exclusions remain.


## 11. R8-S3 controlled internal-test readiness reconciliation (2026-12-02)

The read-only repository/evidence-record audit is recorded in [R8-S3 controlled internal-test readiness reconciliation](r8-s3-controlled-internal-test-readiness-reconciliation.md). It reconciles R8-S1 and R8-S2, maps both latest bounded evidence packages against all eleven R8-S1 §7 evidence elements, and reassesses all six R8-ready entry criteria. No additional capability or scenario invocation is identified as necessary for the accepted technical-operability objective. At the time of that audit, criterion 1 remained PARTIAL; R8-S4 and R8-S5 subsequently completed scope acceptance and separate transition authorization. The audit did not access or recompute local evidence-file bytes; it relies on the previously recorded Operator integrity checks and does not authorize evidence regeneration or another run.


## 12. R8-S4 Operator scope acceptance and reassessment — 2026-12-02

The Operator explicitly **ACCEPTED** the exact bounded CG-01 + C-01 Path A technical-operability scope in a disposable isolated environment, the D6 compositional proof model and all documented residual limitations. No additional conditions or comments were supplied. The decision is recorded in [R8-S4 Operator scope acceptance](r8-s4-operator-scope-acceptance.md).

At the time of R8-S4, this closed the scope-acceptance portion of criterion 1 but did **not** grant the separate state-transition authorization. R8-S5 subsequently records that separate authorization and the resulting bounded R8-ready entry disposition; see §13.

No scenario execution, Run ID allocation, evidence creation, environment provisioning/mutation, implementation, production/persistent database operation, scope expansion, or formal/scored R8 is authorized by the R8-S4 scope decision.


## 13. R8-S5 Operator authorization and bounded R8-ready transition (2026-12-02)

The Operator separately authorized the **Pre-R8-ready → R8-ready** transition, explicitly naming the accepted CG-01 + C-01 Path A baseline and scope: technical operability only, disposable isolated environment, D6 compositional proof model, and all exclusions and residual limitations accepted in R8-S4. The authorization record is [R8-S5 — Operator authorization for the R8-ready transition](r8-s5-operator-r8-ready-transition-authorization.md).

### 13.1 Final six-criterion disposition

| # | R8-ready entry requirement | Final status | Basis / qualification |
|---|---|---|---|
| 1 | Frozen, bounded scope and explicit Operator authorization | **SATISFIED** | Scope and residual limitations accepted in R8-S4; separate Pre-R8-ready → R8-ready authorization granted in R8-S5. |
| 2 | Runnable end-to-end path through shared authority boundary | **SATISFIED for selected in-process paths only** | Existing bounded CG-01 and C-01 application-identity PASS evidence; no production host/deployment claim. |
| 3 | Focused tests and real-PostgreSQL proofs for relied-upon invariants | **SATISFIED for bounded paths only** | Existing focused tests and disposable PostgreSQL evidence; no broader database or production claim. |
| 4 | Team/domain isolation, provenance, safe rejection/abstention, atomicity and replay | **SATISFIED compositionally for bounded paths only** | D6 proof model at integrated success-path and owning component/transaction boundaries; no exhaustive integrated failure/concurrency cross-product claim. |
| 5 | Reproducible fixtures, baseline, logs/results, exact tested SHA and disposable cleanup | **SATISFIED for recorded bounded runs, with qualifications** | Exact pins, Run IDs, hashes and cleanup are recorded; CPython 3.14.7 was used for C-01 through uv, not 3.12.12; R8-S3 did not reopen local evidence bytes or independently recheck all host/tool metadata. |
| 6 | Documented unimplemented Full Design requirements and known limitations | **SATISFIED for selected scope** | Exclusions, independent gates, limitations and reopen triggers remain documented and binding. |

**Final entry disposition:** **SATISFIED — R8-ready for the bounded CG-01 + C-01 Path A internal-testing scope only.** This is not Full Design completion, production readiness, or formal/scored R8 acceptance.

### 13.2 State and authorization boundary

The status became authoritative on `main` when the R8-S5 documentation reconciliation was squash-merged in PR #277 (merge commit `a60b8c39f8a4a061b3121f789902e13ffb3613d4`). The transition does not authorize another CG-01/C-01 invocation, any other scenario, Run ID allocation, evidence creation or regeneration, environment provisioning/mutation, implementation, production/persistent database operations, live providers, scope expansion, Full Design acceptance, treatment/scoring, or formal/scored R8. The existing Run IDs, evidence packages, and historical FAIL/INCONCLUSIVE dispositions remain immutable.
