# R8-ready entry review and gap analysis

**Review date:** 2026-12-01  
**Repository review baseline:** `main` at `a77b682dc374dc7fb0d678df18e8e60f79772421`  
**Relevant implementation baselines:** CG-01/C-01 bounded technical scope and December 1 execution records in `docs/testing.md`; C-01 application-identity preparation merged by PR #268 at `f5fdc90369c97d586a8ff453c77c28636b1f87a3`; C-01 execution-packet/wrapper reconciliation merged by PR #269 at `a77b682dc374dc7fb0d678df18e8e60f79772421`.  
**Disposition:** R8-ready entry criteria are **not satisfied**. Project remains **Pre-R8-ready**. This document is an evidence-based assessment and sequenced proposal, not implementation, scenario-execution, database-mutation, or state-transition authorization.

## 1. Executive decision

The selected CG-01 and C-01 paths have a bounded technical PASS for the exact frozen paths and recorded limitations. The December 1 runs each passed behavioral and evidence-recording checks, and their raw-transcript and sanitized-excerpt hashes were independently verified against their metadata. Their outcomes do not rewrite any earlier attempt.

A distinct C-01 application-identity path has since been prepared and merged. PR #268 adds opt-in C-01 application-session wiring and wrapper support; PR #269 corrects the wrapper's executable-source and packet pins and adds a proposed execution packet. **That C-01 path has not been executed under `watch_test_app`.** The December 1 C-01 run used bootstrap `watch_test`; its runner-level `APP_TEST_DATABASE_ROLE_OBSERVATION` is not proof of the identity used by C-01 application sessions.

The six R8-ready entry criteria therefore remain a mixed assessment, not a pass. In particular, the first controlled-testing scope and transition authorization remain separate decisions, C-01's application-session privilege boundary is unproven, and historical evidence dispositions remain immutable.

**No C-01 application-identity scenario invocation, Run ID allocation, evidence creation, production change, persistent database operation, or R8-ready transition is authorized by this report.** The merged C-01 execution packet is explicitly **NOT AUTHORIZED**.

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

## 3. Current evidence and entry-criteria assessment

| # | Requirement | Current assessment | Evidence and remaining gap |
|---|---|---|---|
| 1 | Frozen scope and explicit slice authorization | **PARTIAL** | CG-01/C-01 technical contracts and bounded test-only implementation are frozen and the December 1 runs were separately authorized. The technical freeze does not itself freeze the complete controlled R8-ready scope or authorize the R8-ready transition. A distinct scope decision and transition authorization remain outstanding. |
| 2 | Runnable end-to-end path through shared authority | **SATISFIED for the selected in-process technical paths** | The bounded CG-01 and C-01 scenarios passed on their exact authorized paths. This is not a production host/deployment proof and does not claim capabilities outside those scenarios. |
| 3 | Focused tests and real-PostgreSQL proofs | **PARTIAL** | The December 1 CG-01 and C-01 bounded runs passed, including disposable PostgreSQL verification. CG-01's selected Operator path was observed using `watch_test_app`. C-01's December 1 run used bootstrap `watch_test`; the newer C-01 opt-in application-identity wiring is prepared and CI-tested but has not been exercised by the C-01 scenario. Therefore C-01's end-to-end non-superuser application-session boundary is not yet demonstrated. |
| 4 | Isolation, provenance, safe failure, atomicity, replay | **PARTIAL** | The frozen scenario proof matrix and bounded runs cover the exercised same-Team/domain, provenance, evidence, replay, and atomicity behavior within their stated scope. Existing component/regression coverage supports additional negative and failure paths, but no broader integrated failure cross-product is claimed. C-01 under `watch_test_app` remains unproven. |
| 5 | Reproducible fixtures, exact SHA, logs, cleanup | **PARTIAL, with current bounded-run PASS** | The December 1 CG-01 Revision 9 and C-01 runs have raw transcripts, sanitized excerpts, metadata, independently verified hashes, exact pins, and reported cleanup/environment restoration. Earlier CG-01/C-01 attempts retain their original FAIL/INCONCLUSIVE dispositions; they are not repaired or upgraded by later runs. The interpreter qualification remains: preflight observed Python 3.12.12 while uv used CPython 3.14.7; no Python 3.12.12 parity claim is made. |
| 6 | Full Design exclusions and known limitations documented | **SATISFIED for the currently selected scope** | Path A and the deferral records identify SignalDisposition/triage, retrieval/Context, attribution, RW-5, production host/runtime, live providers, scored value-harness work, and other Full Design capabilities as deferred or separately gated. Reassess if the controlled scenario scope expands. |

### 3.1 Database identity: current precise disposition

The former statement that all selected application operations still run under bootstrap identity is no longer accurate as a general statement: CG-01 has a separately authorized successful application-identity run. The C-01 situation is different and must not be conflated with it.

- **CG-01:** the December 1 Revision 9 execution observed the actual application Session as `watch_test_app` and passed its selected bounded checks.
- **C-01, December 1 original run:** used bootstrap `watch_test`. The runner's `APP_TEST_DATABASE_ROLE_OBSERVATION` proves that app-role credentials could connect, not that C-01 application Sessions used them.
- **C-01 preparation:** PR [#268](https://github.com/abtn/Watch-Architecture-Rev2/pull/268) merged opt-in `c01_session_factory` selection, service wiring, regression tests, scenario on-demand gating, and wrapper support. Default behavior remains bootstrap-preserving.
- **C-01 packet/wrapper:** PR [#269](https://github.com/abtn/Watch-Architecture-Rev2/pull/269) merged the corrected source/test pins and proposed execution packet. The packet remains **NOT AUTHORIZED**.
- **Outstanding proof:** a separately authorized C-01 scenario run must emit and validate the actual `APPLICATION_SESSION_ROLE_OBSERVATION` as `watch_test_app`, and satisfy the packet's exact source, command, image, fixture, evidence, and cleanup contract.

Do not state that C-01 application identity is satisfied merely because the selector, wrapper option, or CI contract tests exist. Do not treat the original C-01 behavioral PASS as proof of the later opt-in identity path.

### 3.2 Privilege-footprint analysis and PR #222

PR [#222](https://github.com/abtn/Watch-Architecture-Rev2/pull/222) remains open and unmerged by explicit project direction. Its source-level DML/row-lock inventory is useful review input, not an accepted physical DDL contract or grant manifest.

The earlier scenario-scoped analysis remains relevant as a design constraint:

- Separate bootstrap/fixture setup, migration, application-under-test, evidence inspection, and cleanup authority where their boundaries require it.
- Use one shared application identity for the composed services participating in the same caller-owned transaction; do not create per-Python-class logins that split a transaction without creating a real process boundary.
- Grant only operation-specific DML on relations/columns actually written by the selected path.
- Row-lock requirements on lock-only relations do not justify blanket UPDATE grants. Preserve lock mode and ordering; use only a separately reviewed, fixed, owner-controlled helper where justified.
- Do not use UPDATE on `id`, broad table UPDATE, owner membership, or bootstrap-superuser credentials as shortcuts.
- Refresh the inventory against exact source and actual scenario call sites before proposing any privilege change.

PR #268's preparation implements a disposable-test opt-in path and audited service wiring; it does not convert PR #222 into an accepted RW4-1 DDL contract, nor authorize production grants or persistent role changes.

### 3.3 Historical evidence remains immutable

The following distinctions are mandatory:

- CG-01 Revision 9 on December 1: bounded behavioral and evidence-recording **PASS** for its exact path, including actual `watch_test_app` application-session observation.
- C-01 December 1 original run: bounded behavioral and evidence-recording **PASS** for its exact path under bootstrap `watch_test`; not an application-identity proof.
- Earlier C-01 November 29 run: **INCONCLUSIVE — EVIDENCE / OBSERVABILITY**.
- Earlier CG-01 attempts: retain their recorded FAIL/INCONCLUSIVE dispositions.
- CG-01 and C-01 December 1 PASS records do not rewrite, upgrade, or reconstruct historical attempts.

See [docs/testing.md](../testing.md) for run IDs, source pins, transcript/excerpt hashes, cleanup, and interpreter qualifications.

## 4. Scope and deferment interpretation

The current CG-01/C-01 freeze is a valid bounded technical proof scope. It is not automatically the complete controlled R8-ready testing scope. Before transition, the Operator must explicitly decide whether the first controlled R8-ready scope is exactly these two paths or another bounded set. Any added scenario needs its own capability classification, predecessor-gate review, and authorization.

The following are not current blockers if the first scope remains CG-01/C-01 and makes no claims about them:

- SignalDisposition and `triage_signal` (Path A deferral).
- RW4-4 retrieval/Context and retained-experience use.
- RW-D99/D133 claim-level knowledge-use attribution.
- RW-5 decay and dormant Thread reactivation.
- Production host/composition root, scheduler, and deployment hardening.
- Live model providers, RWN-01, treatment comparison, scoring, and formal/scored R8.

They become blockers if a selected scenario or product claim depends on them. Do not implement them speculatively to make the entry checklist appear complete.

## 5. Updated sequenced path to a valid R8-ready entry decision

| Step | Action | Exit evidence / decision | Authorization boundary |
|---|---|---|---|
| 1 | **Confirm the first controlled-testing scope.** Reconcile the CG-01/C-01 technical freeze with the broader Path A capability matrix. State whether the first R8-ready scope is exactly these two paths or another bounded set. | One current scope baseline; every capability classified Required / Not required / Unknown / Blocked; known limitations and reopen triggers named. | Scope selection or expansion requires explicit Operator decision. No scenario run is implied. |
| 2 | **Review the merged C-01 application-identity packet.** Independently verify PR #268/#269 source, wrapper, test, preparation, image, runner, command, and cleanup pins; confirm packet status and all preflight/stop conditions. | Exact packet and artifact pins verified against main; packet remains explicitly NOT AUTHORIZED until separately approved. | Review only. No Run ID allocation, scenario invocation, or evidence creation. |
| 3 | **Authorize one bounded C-01 application-identity execution, if desired.** Name the exact packet, source, wrapper, test node, command, image, fixture, identity, evidence destination, cleanup, and one-invocation constraints. | A separate explicit authorization that matches the reviewed packet exactly. | No implicit authorization from this analysis, PR merge, or CI. |
| 4 | **Execute and verify C-01 under the application identity.** Allocate a fresh Run ID only after all technical preflight passes and immediately before the single runner invocation. Verify actual application-session observation, positive/negative privilege behavior, scenario invariants, evidence protocol, and cleanup. | Exact-source bounded result; actual `watch_test_app` observation; complete raw transcript, manifest, sanitized excerpt, checksums, timestamps, and cleanup. Classify accurately as PASS/FAIL/INCONCLUSIVE. | Requires the separate authorization in Step 3. No retry with a consumed Run ID. |
| 5 | **Reassess the six entry criteria.** Incorporate only verified evidence from the exact selected scope; preserve historical dispositions and list any remaining gaps. | Six-criterion assessment with explicit status, evidence, and residual risks. | Assessment only; no automatic state transition. |
| 6 | **Make the controlled R8-ready scope and transition decision.** Record scope, deferred Full Design work, residual risks, exact baseline, and acceptance evidence. | Explicit Operator decision recorded in `PLAN.md`; all required entry criteria supported. | R8-ready transition requires separate explicit authorization. |

## 6. Immediate next action

The next technical action is a review of the merged C-01 application-identity execution packet and its exact artifact pins. If that review is satisfactory, request a separate explicit authorization for one on-demand C-01 run under `watch_test_app`.

Do not run the scenario merely to repair historical records. Do not merge PR #222 as a shortcut. Do not implement production grants, persistent role changes, or physical RW4-1 DDL under this report.

The project remains **Pre-R8-ready** until all applicable entry criteria are evidenced and the Operator separately authorizes the state transition.
