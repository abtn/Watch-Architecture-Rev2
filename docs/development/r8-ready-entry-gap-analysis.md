# R8-ready entry review and gap analysis

**Review date:** 2026-11-29  
**Repository review baseline:** `main` at `343e717b228e26e4f70451bcf4253def958b4df9`  
**Executable/test baseline relevant to the bounded CG-01/C-01 work:** PR #236 merge `66e88ce09f6851af9bf04e9eeca9843c7c19ea60`; subsequent PRs #239–#241 changed documentation only.  
**Disposition:** R8-ready entry criteria are **not yet satisfied**. Project remains **Pre-R8-ready**. This document is an assessment and sequenced proposal, not implementation, test-run, or state-transition authorization.

## 1. Executive decision

The selected CG-01 and C-01 paths demonstrate a useful, governed, in-process technical slice. Their behavioral observations are accepted for bounded exploratory engineering use under the decision recorded in `PLAN.md` and the [scope/proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md).

That acceptance is not R8-ready entry. The current evidence does not establish that the application-under-test runs with a non-superuser database identity, and the historical scenario evidence packages remain overall INCONCLUSIVE. In addition, the frozen CG-01/C-01 technical scope explicitly does not freeze the complete R8-ready testing scope or authorize the R8-ready state transition.

**No new CG-01/C-01 execution, implementation, role/grant change, production host, or R8-ready transition is authorized by this review.**

## 2. Authority and scope reviewed

The controlling entry criteria are in [R8 development states §2.5](r8-development-states.md). The delivery sequence and Path A exclusions are in [R8 delivery plan](r8-delivery-plan.md). The selected technical scenarios and their proof qualifications are in [the internal-test scope and proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md).

The six R8-ready entry requirements are:

1. Frozen, bounded R8-ready scope and explicit authorization for the implementation/test slice.
2. Runnable end-to-end path through the shared authority boundary.
3. Passing focused tests and real-PostgreSQL proofs for invariants relied upon by that path.
4. Verified Team/domain isolation, source provenance, safe rejection/abstention, and atomicity/replay for exercised operations.
5. Reproducible fixtures, baseline, logs/results, exact tested SHA, and verified disposable-database cleanup.
6. Documented unimplemented Full Design requirements and known test limitations.

The selected technical scope is exactly CG-01 and C-01. It is not a treatment/value experiment, and it does not exercise retrieval/Context, claim-level knowledge-use attribution, SignalDisposition/triage, Thread creation, live providers, cross-origin canonicalization, or scored RWN-01.

## 3. Entry-criteria assessment

| # | Requirement | Assessment | Evidence and remaining gap |
|---|---|---|---|
| 1 | Frozen scope and explicit slice authorization | **PARTIAL** | CG-01/C-01 scenario contracts and bounded test-only implementation authorization exist. The authorization was consumed by the merged test-only work and historical technical attempts. The scope freeze expressly says it does not freeze the entire R8-ready feature set or authorize the R8-ready transition. A distinct controlled-testing scope decision and transition authorization remain outstanding. |
| 2 | Runnable end-to-end path through shared authority | **SATISFIED for the selected in-process paths** | CG-01 exercises authenticated Operator update through Control Room Task creation, WorldMemory commit, and TaskRuntime finalization. C-01 composes Strategy/Plan materialization, Control Room, TaskDispatcher, deterministic FakeFetcher, IngestionService, TaskRuntime, and authenticated Operator update. This is not a production host or deployment proof; none is required merely to preserve the current in-process scope. |
| 3 | Focused tests and real-PostgreSQL proofs | **PARTIAL** | Exact-head hosted CI and disposable-PostgreSQL verification cover migrations, static checks, the full suite, and relevant integration/component tests. The recorded scenario attempts have behavioral PASS observations but overall INCONCLUSIVE protocol dispositions. More importantly, the actual application-under-test connection is the bootstrap administrator, not a non-superuser application identity; therefore the exercised path does not yet prove the required runtime privilege boundary. |
| 4 | Isolation, provenance, safe failure, atomicity, replay | **PARTIAL** | The scope/proof matrix maps the selected operations to same-Team/domain validation, immutable source/Snapshot provenance, quote/hash/offset validation, rollback, replay, concurrency, and TaskRuntime proofs. C-01 combines the success path and replay; safe-failure coverage is largely established by existing component tests rather than an exhaustive integrated failure cross-product. The superuser test connection also prevents treating least-privilege enforcement as proven on the application path. |
| 5 | Reproducible fixtures, exact SHA, logs, cleanup | **PARTIAL** | Deterministic fixtures, pinned executable baselines, immutable PostgreSQL image, role observations, and cleanup/environment-restoration evidence are recorded. However, the original CG-01 and C-01 evidence records, and both CG-01 remediation records, remain INCONCLUSIVE for their documented missing raw transcript/manifest/metadata requirements. The Windows capture preflight proves the relay mechanism, not that any historical scenario transcript captured all required markers. Do not reconstruct those artifacts. |
| 6 | Full Design exclusions and known limitations documented | **SATISFIED** | Path A and the deferral register document SignalDisposition/triage, retrieval/Context, attribution, RW-5, production host/runtime, live providers, scored value harness, and other Full Design work as deferred or separately gated. Known limitations are recorded in the scope freeze and scenario preparation documents. |

### 3.1 Critical database-identity finding

The current runner's identity split is not the same as an application/runtime privilege proof:

- `scripts/test-disposable-postgres.ps1` sets `TEST_DATABASE_URL` to the isolated bootstrap account `watch_test`.
- `scripts/provision_database_roles.py` requires `DATABASE_ADMIN_URL` to authenticate as a PostgreSQL superuser for role provisioning; the runner uses the bootstrap account for that setup.
- `core/database_config.py::resolve_test_database_url` returns `TEST_DATABASE_URL`, and the database-backed test fixtures/application sessions resolve their connection through this setting.
- The runner separately sets `DATABASE_URL` to `watch_migrator` for Alembic.
- The runner provisions `watch_runtime` as a non-superuser, but that role is intentionally SELECT-only. The role tests prove isolation/read access, not that the selected application write paths can run under that identity.

Consequently, the C-01/CG-01 application code exercised by the current pytest database session runs using the bootstrap test administrator, not a non-superuser application identity. The emitted `TEST_DATABASE_ROLE_OBSERVATION` is an observation of that test connection; it must not be described as proof of the application runtime identity.

This matters because [R8 development states §2.3](r8-development-states.md) requires test runtime credentials not to be superusers and requires bootstrap/migration/test-maintenance authority to be separate from application runtime where that boundary is relied upon.

The existing `watch_runtime` role cannot simply be substituted: it is SELECT-only, while the selected application paths perform DML and use row-locking reads. The PR #222 review records that PostgreSQL row-locking SELECT modes require UPDATE privilege on the locked relation, and that the 114-call lock inventory and 21-table DML inventory need a per-call-site reconciliation. Blanket UPDATE grants are not an acceptable workaround.

**Required resolution:** separate fixture/bootstrap administration from the application-under-test session, and define a narrowly scoped, non-superuser disposable-test application identity with only the DML and lock capabilities required by the frozen CG-01/C-01 paths. The exact privilege/lock mechanism must be reviewed before implementation. This does not imply creating a production host, promoting `watch_runtime`, granting production privileges, or accepting the entire RW4-1 design.

### 3.2 Preliminary scenario-scoped privilege footprint

This is a source-derived design inventory, **not** a grant manifest. It uses the PR #222 lock/DML audit as a starting point and must be refreshed against the exact implementation SHA before any implementation proposal.

| Path segment | DML surfaces identified by the source audit | Relevant row-lock sites / relations | Important boundary |
|---|---|---|---|
| CG-01 Operator request and commit | Task INSERT through Control Room; Task lifecycle UPDATE through TaskRuntime; Event and Outcome INSERT; Hypothesis and EvidenceLink INSERT. The recorded scenario has zero ConfidenceChange writes. | OperatorApplication locks Team, Thread, and TeamPolicy; WorldMemory locks Task, Team, Thread, and existing Hypothesis rows; TaskRuntime admission serializes Team and reads pinned TeamPolicy. | Team, Thread, and TeamPolicy are lock-only in the current production writer inventory. Do not grant UPDATE merely to enable locks. |
| C-01 Strategy/Plan materialization | In addition to the CG-01 surfaces: Plan and PlanAction creation, Plan lifecycle UPDATE, and any Objective lifecycle writes actually performed by the frozen fixture/path. Task/Event writes remain Control Room/caller-transaction-bound. | Strategy validates/locks Team, TeamPolicy, Objective, and Task; PlanService locks Objective, Plan, Team, TeamPolicy, and a conditional accepted Event. | Determine whether Objective creation/transition is performed by the scenario or supplied as fixture state; do not grant based on an unexercised branch. |
| C-01 source intake | Signal INSERT and intake Event INSERT; Task lifecycle/finalization writes remain owned by TaskRuntime. Snapshot bytes are external immutable storage, not a SQL DML grant. | Ingestion locks Task, Team, and TeamPolicy. | Signal is insert-only in application source; the ingestion locks do not justify Signal UPDATE. |
| C-01 Operator update | Same Operator/WorldMemory/TaskRuntime surface as CG-01, now using the ingested Snapshot as the exact evidence source. | Same Team, Thread, TeamPolicy, Task, and Hypothesis lock paths as CG-01. | Preserve exact source/quote/hash/offset validation and same-Team/domain checks. |

The source audit identifies these relevant relation classes:

- **Actual writer relations:** Task (INSERT plus TaskRuntime lifecycle UPDATE), Event (append-only INSERT), Outcome (INSERT), Hypothesis (INSERT and narrowly defined UPDATE paths), EvidenceLink (INSERT), Signal (INSERT), and Plan/PlanAction (C-01 only; Plan has lifecycle UPDATE). Objective DML is conditional on the actual C-01 setup path and must be verified against the test's real calls.
- **Lock-only or append-only relations in these paths:** Team, TeamPolicy, Thread, Event, Signal, and EvidenceLink. Their row locks do not imply mutation authority. Some relations have writers elsewhere in the application, but not in these selected operations.
- **Mode distinction matters:** TaskRuntime's Team admission lock is exclusive; Team/TeamPolicy validation locks elsewhere are shared. Do not replace them with a weaker common lock or an untyped helper.
- **Transaction identity is shared across composed services:** Control Room is Session-bound; PlanService, OperatorApplication, IngestionService, WorldMemory, and TaskRuntime participate in caller-owned or service-owned transaction boundaries. Per-Python-class logins would split authority without creating a real process boundary. The current accepted identity model is one shared core-application identity, but its grants remain unimplemented and unaccepted.

A viable test design must therefore keep fixture/bootstrap and read-only evidence inspection on a separate administrative connection while the application-under-test uses one non-superuser disposable-test application identity. That identity needs only the operation-specific writer privileges plus a separately accepted way to acquire required locks on lock-only relations. The source audit's hybrid direction (exact DML grants for actual writers and fixed owner-controlled lock helpers for lock-only relations) is a candidate design, not an accepted implementation. Do not use UPDATE on `id`, broad table UPDATE, owner membership, or the bootstrap superuser as shortcuts.

### 3.3 PR #222 status and relevance

PR [#222](https://github.com/abtn/Watch-Architecture-Rev2/pull/222) remains open and unmerged. Its exact-head CI passed, and it contains useful source-level DML/row-lock inventories, deployment identity analysis, and column-privilege test hardening. Its own disposition explicitly leaves F1 open and does not accept the physical DDL, implement grants/helpers, or authorize a host/runtime.

Use PR #222 as review input for the narrowly scoped test-identity design. Do not treat it as merged baseline, merge it as a shortcut, or infer authorization for production grants, lock helpers, SignalDisposition, or RW4-1 implementation.

## 4. Scope and deferment interpretation

The current CG-01/C-01 freeze is a valid technical proof scope. It is not automatically the complete controlled R8-ready test scope. Before transition, the Operator must explicitly decide whether the first R8-ready scope is limited to these same paths or includes another bounded scenario. Any added scenario must have its own capability classification, predecessor-gate review, and authorization.

The following are **not current blockers** if the first scope remains CG-01/C-01 and makes no claims about them:

- SignalDisposition and `triage_signal` (Path A deferral).
- RW4-4 retrieval/Context and retained-experience use.
- RW-D99/D133 claim-level knowledge-use attribution.
- RW-5 decay and dormant Thread reactivation.
- Production host/composition root, scheduler, or deployment hardening.
- Live model providers, RWN-01, treatment comparison, scoring, and formal/scored R8.

They become blockers only if a selected scenario or product claim actually depends on them. Do not implement them speculatively to make the entry checklist look more complete.

## 5. Sequenced path to a valid R8-ready entry decision

| Step | Action | Exit evidence / decision | Authorization boundary |
|---|---|---|---|
| 1 | **Confirm the first controlled-testing scope.** Reconcile the CG-01/C-01 technical freeze with the broader Path A matrix. State explicitly whether the first R8-ready scope is exactly these two paths or a different bounded set. | One current scope baseline; every capability classified Required / Not required / Unknown / Blocked; no Unknown hidden as a deferment; known limitations and reopen triggers named. | Scope selection and any scope expansion require explicit Operator decision. No scenario run is implied. |
| 2 | **Design the disposable-test application identity.** Separate bootstrap fixture setup/read-only evidence access from the application-under-test session. Use the PR #222 inventories as input, but scope the analysis to actual CG-01/C-01 call sites, transaction ownership, row-lock modes/order, and required DML columns. | Reviewed least-privilege matrix for only the selected operations; explicit role topology; positive/negative privilege expectations; proof that migrations remain separate; no blanket UPDATE grant; no production host assumption. | Design review first. No role, grant, lock helper, migration, or database mutation is authorized by this report. |
| 3 | **Submit a narrow implementation proposal.** Change only disposable-test role provisioning and fixture/session composition needed to execute the selected application paths under the reviewed non-superuser identity. Preserve a separate bootstrap path for fixture setup and cleanup. | Exact files, SQL privileges, transaction/session ownership, rollback/cleanup behavior, tests, and source SHA pinned in the proposal. | Requires separate explicit implementation authorization. No production runtime identity or persistent database work. |
| 4 | **Verify the privilege boundary and selected operations.** Prove positive application behavior and negative forbidden DML/DDL/role-escalation behavior under the exact application test login on real PostgreSQL. Re-run affected component/integration tests only under separate scenario authorization. | Exact-head CI; real-PostgreSQL role observations from the application session itself; expected/observed privilege matrix; migrations, focused tests, relevant concurrency/replay/rollback proofs; cleanup. | Each CG-01/C-01 scenario execution requires its own explicit authorization. Do not reuse the historical Run IDs. |
| 5 | **Close evidence and documentation gaps.** For any separately authorized new attempt, use a fresh formal Run ID and the accepted result-recording protocol. Preserve raw transcript, manifest, both connection observations, timestamps, exact source/command, sanitized excerpt, checksums, and cleanup. Reconcile only the new record; leave historical records immutable. | Protocol-complete record or accurately classified INCONCLUSIVE/FAIL/BLOCKED result. | No attempt may be started merely to repair historical records; separate authorization remains mandatory. |
| 6 | **Final R8-ready entry review.** Reassess all six criteria against the exact final source SHA and accepted scope; list deferred Full Design work and residual risks. | Independent review, exact-head CI, complete entry checklist, and an explicit Operator state-transition decision recorded in `PLAN.md`. | R8-ready transition requires separate explicit authorization. No automatic transition from CI or a passing test. |

## 6. Recommended immediate next action

The next useful action is a **design-only, scenario-scoped database identity review** for the selected CG-01/C-01 paths. It should answer one question: what is the smallest non-superuser disposable-test identity that can execute these existing governed paths without granting broad UPDATE privileges or changing production architecture?

Use the PR #222 source inventory as evidence, not as an accepted grant design. Do not merge PR #222, implement role/grant changes, create a production host, or run CG-01/C-01 while answering this question.

Once that design is reviewed, request a separate implementation authorization. The project remains **Pre-R8-ready** until all six criteria are evidenced and the Operator separately authorizes the state transition.
