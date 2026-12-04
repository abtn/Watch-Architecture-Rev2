# RW4-1B — Independent physical-design reconciliation

**Review date:** 2026-12-03 (post-PR #282 baseline reconciliation)  
**Disposition:** **NOT READY for physical-contract acceptance.** The proposal is directionally sound, but material F1/F2 deployment gates and F3/F4 lock/ORM inconsistencies remain. This is a documentation-only independent review; it accepts no physical DDL and authorizes no implementation.

## 1. Review baseline and method

### 1.1 Repository and source baseline

- Current `main` for this reconciliation: `123a942dbfe6ead5481b0b87f0fc0c5cc1a35129` (PR #282 squash merge).
- Refreshed F1 audit merge: PR [#279](https://github.com/abtn/Watch-Architecture-Rev2/pull/279), `f185da0b6c1e1b86ae1a893986e386c3e00d0c46`.
- Work-plan reconciliation: PR [#280](https://github.com/abtn/Watch-Architecture-Rev2/pull/280), `cfec28691166392793b46e9ddde3645b45fd90d5`.
- Physical-DDL transfer and baseline correction: PR [#282](https://github.com/abtn/Watch-Architecture-Rev2/pull/282), squash merge `123a942dbfe6ead5481b0b87f0fc0c5cc1a35129`, merged from exact head `ba60375f46e5ad5c167a328a96f811c180d7874f`.
- Open physical-DDL draft: PR [#222](https://github.com/abtn/Watch-Architecture-Rev2/pull/222), head `681b68bdf0e34a1cf3b01bcabb826c475917cb09`, based on `c648892e4896113700c8103397be01c11c0d22ed`.
- Comparing PR #222's branch with current `main` reports **42 commits ahead / 59 behind**, with merge base `c648892e4896113700c8103397be01c11c0d22ed`. The branch is diverged and its PR metadata reports `mergeable=false`. Do not merge it as-is or treat its embedded F1 ledger as current.
- The F1 source audit was performed against code baseline `b7fc26a6814b17b77adb0820bf682baef92c1b5a`. The subsequent PR #279 and #280 changes are documentation-only; no intervening application-source change was found in those merges. PR #279 corrected the two ingestion lock-ledger line references and refreshed the audit pointer. The code-derived inventory therefore remains applicable, but its source baseline must be stated rather than relabelled as a new code audit at `cfec286`.

### 1.2 Reviewed artifacts

- `docs/development/rw4-1b-f1-lock-and-dml-grant-matrix.md` — current-main blob `17a1050b26ff1199c380b7f384aeabb88016569c`.
- `docs/development/rw4-1b-f1-dml-writer-audit.md` — current-main blob `a003bf1c61c07bb0fdcff995bd436042b970d52a`.
- `docs/development/rw4-1b-f1-deployment-host-composition-audit.md` — current-main blob `d37866182d226975027c434b81ad778ad3ae0928`.
- `docs/development/rw4-1b-physical-schema-and-integrity-design.md` — post-PR #282 `main` blob `ffcb6c3de4c18df20d61e9585c9efcb21fe127d0`.
- PR #222's `rw4-1b-exact-physical-ddl-freeze-draft.md` — branch blob `81a5d9b5a5b40ff9c330fba0123b1a910794e28a`.
- `docs/development/rw-5-shared-contract-proposal.md`, `docs/tasks.md`, `core/database_locking.py`, `core/operator_application.py`, `core/world_memory.py`, and `core/models.py`.

No local workstation process list, persistent database catalog, production deployment, or out-of-repository writer was inspected. No tests, migrations, SQL, database operations, or application execution were performed.

### 1.3 Post-PR #282 reconciliation

PR #282 is now squash-merged. Its exact reviewed head was `ba60375f46e5ad5c167a328a96f811c180d7874f`; merge commit and current `main` head for this reconciliation are `123a942dbfe6ead5481b0b87f0fc0c5cc1a35129`. The merged design is blob `ffcb6c3de4c18df20d61e9585c9efcb21fe127d0`.

The merged design's §13.6 explicitly carries forward PR #281's R1–R9 corrections. This updates the design baseline and prevents the review findings from being lost, but it does not convert proposed controls into accepted executable DDL or close their proof obligations. The post-merge disposition is:

| Finding | Post-#282 status | What remains |
|---|---|---|
| R1 — refresh PR #222 material and baselines | **Addressed in documentation** | The unique proposal is transferred to §13; historical and PR #282 reconciliation baselines are distinguished. |
| R2 — external/untracked Thread writers | **Open / blocking** | Deployment owner must inventory and classify actual writers and credentials before matched writes. |
| R3 — sorted Thread/Hypothesis locking | **Contract correction recorded** | Canonical helper integration and real PostgreSQL interleaving proof remain unimplemented/unproven. |
| R4 — D4.2 Signal-lock placement | **Open; proposal/status ambiguity identified** | Earlier D4.2 text proposes trailing sorted Signal `FOR SHARE` after the RW-5 Task/Team/Thread/Hypothesis locks and describes the KnowledgeIndexService `FOR UPDATE` interleaving, while §13.6 still calls placement unresolved. The trailing Signal step is therefore provisional, not an accepted owner contract. D4.2 owner must explicitly accept or revise its mode/order/timing and prove both competing orders. |
| R5 — F3 domain trigger | **Open** | Complete PL/pgSQL, owner/security/search_path/grants, SQLSTATE and target-version two-session proofs remain absent. |
| R6 — F4 ORM freshness | **Requirement recorded; proof open** | Refresh after lock acquisition and prove stale preloaded identity-map state cannot authorize a disposition. |
| R7 — F1 lock/DML privileges | **Open** | Complete per-operation mapping and deployed-identity/effective-privilege evidence remain unavailable; no host is invented. |
| R8 — exact migration/security/cutover proof | **Open** | Executable DDL, role manifest, rollback, topology, TRUNCATE/CASCADE and NOWAIT proofs remain outstanding. |
| R9 — proof ownership | **Boundary reaffirmed** | D2, D3/D5, D4.1a, D4.2, RW-5 and D6 retain separate owners and gates. |

**Specific cross-section reconciliation:** the earlier D4.2 finalization proposal describes a trailing sorted Signal `FOR SHARE` lock after the canonical RW-5 lock sequence, with a corresponding interleaving against KnowledgeIndexService Signal `FOR UPDATE`. §13.6 does not accept that proposal; it leaves the D4.2 placement unresolved. The only safe reading is that the trailing Signal lock remains a provisional D4.2 design candidate, not part of the RW-5 helper and not an accepted cross-writer lock contract. The D4.2 owner must explicitly confirm or replace it before the physical design can be accepted.

PR #281's original branch is not a suitable merge base for this record: it is four commits behind current `main` and diverged. This report is being carried forward on a fresh branch based directly on the PR #282 merge commit. The original PR #281 remains an audit trail; it is not being merged as-is.


## 2. F1 — refreshed source evidence and remaining boundary

The F1 evidence is internally consistent on the key distinction between lock capability and DML authority:

- **114** row-lock call sites across **19** production modules: **89** unconditional `FOR UPDATE`, **24** unconditional `FOR SHARE`, and **1** conditional Event lock.
- **19** call sites use the fixed `scalar_for_update` / `scalars_for_update` wrappers; those wrappers use test-only database functions only for Sessions explicitly marked by the disposable test fixture. They are not production lock helpers. The other **95** sites retain native SQLAlchemy locking.
- The model inventory contains **24 mapped tables**; **21** have application DML writers.
- No production application INSERT/UPDATE/DELETE writer for `threads` was found. Thread has four `FOR UPDATE` lock sites, classified as lock/read/validation rather than Thread mutation.
- Application DELETE is limited to replacement of the two derived projection relations, `knowledge_chunks` and `team_experience_chunks`.
- Team, TeamPolicy, Thread, Event, Signal, EvidenceLink, and immutable assessment relations must not receive blanket UPDATE merely because code locks them.

**F1 remains PARTIALLY DELIVERED / OPEN.** `watch_owner`, `watch_migrator`, and read-only `watch_runtime` provisioning and CI checks exist, but no production host or runtime DSN consumer exists. `watch_runtime` remains SELECT-only. The source-derived writer inventory is not an emitted-SQL or deployed-login grant manifest. External/maintenance writers, actual credentials, exact lock-helper mapping, positive/negative workflows, and post-cutover session identity remain unproven.

**Required correction:** keep the 114-site lock ledger separate from the 21-table DML ledger. Do not copy the old PR #222 branch's stale source line references. Any future lock-helper or column-grant design must identify the exact call site, caller-owned transaction, required lock mode, affected relation/columns, and proof under the intended runtime identity. The disposable `watch_test_app` helper path is test evidence only.

## 3. F2 — Thread writer ownership

### 3.1 Accepted target versus implemented source

The accepted target remains the trusted Watch application/Kernel boundary:

- `activate_team` is the intended canonical creator for Operator-approved starter Threads.
- Resolution is a mutually exclusive `resolve_thread` operation mode of the existing `operator_update` Task, with a typed request, exact Team grant, reason, immutable Task-attributed Event, Team revision, and TaskRuntime-owned lifecycle/recovery boundary.
- `update_thread` and ordinary `operator_update` are existing-Thread knowledge writers, not Thread creation/status/domain writers.
- RW-5 first-release `apply_decay` is confidence-only; it does not create Thread dormancy.

The current repository does not implement `activate_team` Thread creation or the `ResolveThreadRequest` resolution path. `OperatorApplication.create_update_thread_task()` and `operator_update()` lock/read existing Thread rows. `WorldMemoryCommitService` writes Hypothesis, EvidenceLink, and ConfidenceChange records, not Thread rows/status/domain. The four Thread lock sites are not evidence of lifecycle write ownership.

### 3.2 Inventory boundary and disposition

The Operator-confirmed absence of a production deployment means there is no production host/credential inventory to attest today. It does **not** prove the absence of local untracked scripts, manually provisioned roles, ad-hoc SQL, seed/import/maintenance tools, or out-of-repository processes. The host-composition audit explicitly leaves these outside repository inspection.

F2 therefore remains **OPEN / BLOCKING**. Before matched disposition writes can be enabled, the deployment owner must identify and attest each actual Thread writer and credential, including host/Control Room callers, application services, workers/schedulers, seed/bootstrap, import/export, repair/admin/maintenance, migration/break-glass, direct SQL, and external processes. Each must be classified as a canonical Watch writer, trusted delegating caller, restricted bootstrap/migration-only path, or unsupported writer to deny/retire.

PostgreSQL grants alone cannot distinguish approved application code from arbitrary SQL using the same runtime credential. Unsupported writers must be operationally excluded from that credential or isolated behind a separately reviewed credential/process/capability. Do not grant generic Thread INSERT/DELETE or broad status/domain UPDATE as a substitute for the missing writer boundary.

## 4. F3 — matched-only Thread-domain guard

The accepted behavioral rule is appropriately narrow:

- A row-level `BEFORE UPDATE OF domain` guard on `threads`.
- Equal-value/no-op domain assignments succeed.
- An actual domain change is rejected only after a `matched` SignalDisposition references that Thread.
- Duplicate/deferred dispositions do not freeze the domain.
- Thread status/title changes are not frozen; later legal dormant/resolved transitions remain possible.
- The matched finalizer and domain writer serialize on the same Thread row. The trigger's post-wait lookup must observe a concurrently committed matched row under READ COMMITTED; the function must be explicitly VOLATILE if relying on a fresh SPI snapshot.

The required two-session proofs are correctly identified: match-first then waiting domain update rejects; domain-update-first then waiting finalizer refreshes and rejects a stale domain mismatch. No-op, pre-reference domain change, duplicate/deferred predicate, and later legal status transition also need coverage.

**F3 is not physically closed.** The draft contains a behavioral contract, not the complete reviewed PL/pgSQL body, trigger DDL, ownership/security grants, or observed PostgreSQL proof. The post-wait visibility claim must be measured on the target PostgreSQL version and role topology; it must not be accepted from prose alone.

## 5. F4 — ORM freshness and lock-order reconciliation

### 5.1 Required triage finalizer behavior

The finalizer must not validate scalar attributes from a Thread object loaded before it waited for the row lock. After the lock is granted, it must refresh the identity-map instance (for example, a locking SELECT with `populate_existing=True`, or a correctly scoped `Session.refresh`) and validate Team ownership, domain, status, and every matcher-relevant field from the refreshed row. The lock must remain held through the disposition/Outcome/Task/Event business commit.

The required F4 proof must use two real PostgreSQL sessions and SQLAlchemy identity maps: preload the Thread in Session A; change status/domain and commit in Session B; let A wait for and acquire the lock; assert A sees the committed values and refuses stale eligibility without writing disposition, Outcome, or terminal success evidence.

### 5.2 Conflict with the frozen RW-5 lock contract

PR #222's draft currently describes a set-based candidate lock query with `ORDER BY id FOR NO KEY UPDATE`. The accepted RW-5 shared contract explicitly says not to use set-based `ORDER BY ... FOR UPDATE` as proof of lock acquisition order: the canonical helper acquires individual Thread rows in sorted ID order, then individual Hypothesis rows in sorted ID order.

**Required correction:** express the finalizer's candidate-lock operation through that canonical helper/session lock registry, with individually acquired sorted locks and under-lock candidate revalidation. A set-based ordered SELECT may retrieve candidates, but it must not be presented as the lock-order guarantee.

### 5.3 Existing ORM helper observation

Current `core/database_locking.scalar_for_update()` returns `session.scalar(statement.with_for_update(...))` without `populate_existing=True`. The ordinary `operator_update()` path loads the target Thread with `session.get()` before taking the Team and Thread locks, then reads `thread.status` after the lock query. `create_update_thread_task()` also preloads the candidate Thread before locking it. SQLAlchemy may return the already-present identity-map object without refreshing its scalar state.

These are not Thread lifecycle writers, and this review does not authorize changing them. They are, however, concrete stale-state risks that the separately authorized RW-5 existing-writer compatibility retrofit must address. The RW4-1 triage finalizer must independently meet F4. The proof plan must cover both the new finalizer and any existing eligibility path that relies on post-wait Thread state.

## 6. Signal-lock placement — unresolved cross-contract detail

The PR #222 draft appends `sorted Signal` to its stated finalizer lock order (`Task → Team → sorted Thread → sorted Hypothesis → sorted Signal`). The frozen RW-5 helper contract specifies `Task → Team → sorted Thread → sorted Hypothesis`; it does not define Signal as another helper-ordered relation. Separately, accepted Decision 7 names the D4.2 `KnowledgeIndexService` Signal-lock and related projection guard as prerequisites.

These facts must not be collapsed into an unreviewed extension of the RW-5 helper. The D4.2 owner must specify whether/where the finalizer needs a Signal lock, its lock mode, acquisition timing, and how it composes with the RW-5 helper and KnowledgeIndexService writer. Then prove both competing orders with PostgreSQL. Until that is specified, remove the extra Signal step from the claimed canonical RW-5 order and list it as a separate D4.2 dependency. Do not assume that a Signal lock is unnecessary; its placement is unresolved.

## 7. Physical DDL, trigger security, and migration assessment

The proposal's relational shape is directionally consistent with the accepted decisions: one immutable Team/Signal disposition, row-local D5 checks, Team/Signal references, composite Thread/Team ownership, and a later D2-dependent four-column Task identity FK. The following boundaries must remain explicit:

1. The D2 Task identity schema is already merged. Do not re-add or alter it in RW4-1.
2. The SignalDisposition-to-Task composite FK is a separate later constraint migration after the disposition table exists. Preserve its locked empty-table preflight and no transitional Task-ID-only FK.
3. The intake witness is forward-only. New marked Events must be validated; all pre-cutover Events remain NULL/untrusted and are not backfilled or retroactively attested.
4. The intake-attestation trigger's row-locking reads need a reviewed owner-controlled execution context. PostgreSQL row-locking SELECT privilege requirements must not be met by broad, arbitrary UPDATE grants. Fix the function owner, SECURITY DEFINER boundary where required, `pg_catalog` search_path, schema-qualified references, PUBLIC EXECUTE revocation, and effective role checks.
5. The F1 lock-only operations require a complete hybrid design: exact direct DML for actual writers, narrowly scoped owner-controlled lock helpers for lock-only relations, and no blanket UPDATE grant. The 19 test wrappers are not production helpers.
6. Protected Event/Signal/Task/Team/Thread/Disposition mutations, TRUNCATE/CASCADE, partition/inheritance assumptions, table ownership, and migration rollback need exact SQL and real disposable-PostgreSQL proof.
7. The proposed initial cutover's single ordered `ACCESS EXCLUSIVE NOWAIT` lock on `tasks, teams, signals, events, threads` is a design proposal, not proof. Verify lock order, fail-fast rollback/release, no historical Event scan, unchanged legacy rows, protected table topology, and post-cutover effective privileges.
8. The trigger/function table is not a substitute for complete function bodies. The current draft does not yet freeze every executable PL/pgSQL definition, exact role/column/function grants, or a verified migration. It is not an exact accepted DDL contract.

F1's external host/credential gate cannot be closed by repository-only DDL documentation. The physical proposal may state conditional deployment prerequisites, but it must not label the complete runtime grant manifest as accepted or production-ready while the host and writer inventory remain absent.

## 8. Proof ownership and dependency boundaries

| Area | RW4-1 responsibility | Separate owner / gate |
|---|---|---|
| SignalDisposition row shape, row checks, FKs, indexes, immutable history, intake-witness marker/guards, Thread-domain guard | Specify exact physical contract and its database proof requirements | RW4-1 implementation requires separate authorization |
| D2 Task identity columns/keys and triage Task identity | Consume the already-merged D2 schema; do not duplicate it | D2 already merged; dependent SignalDisposition Task FK is a separate RW4-1 constraint migration |
| D3/D5 disposition/Outcome/Task/Event atomicity and exact terminal replay | Preserve one TaskRuntime-owned transaction and strict read-only replay contract | TaskRuntime integration/proof is a separately gated RW4-2 Stage B / triage implementation boundary |
| D4.1a Team/hash canonical arbitration | Do not implement or substitute for it with SignalDisposition uniqueness | Separate D4.1a persistence and two-session first-commit/stability proof |
| D4.2 matcher, candidate/evidence bounds, durable receipt, fingerprint, candidate-profile fence, KnowledgeIndex Signal-lock, KnowledgeChunk guard/no-TRUNCATE, finalizer revalidation | Consume its accepted interfaces; specify the exact handoff and failure boundary | Separate D4.2/RW4-3 closure and proof |
| RW-5 canonical locks, Team revision, existing writer retrofit | Require compatibility before matched writes; do not create a second lock/revision mechanism | Separate RW-5 implementation authorization and PostgreSQL interleaving proof |
| D6 dormant reactivation | Preserve the accepted atomic reactivation contract without enabling it | Separate RW4-5 authorization/proof |
| All-three-outcomes write gate | Keep matched, duplicate, and deferred disabled together until all Decision 7 prerequisites pass | No partial rollout |

## 9. Required corrections before independent physical-contract acceptance

| ID | Required correction | Acceptance evidence |
|---|---|---|
| R1 | Refresh PR #222's physical draft and embedded F1 references against current `main`; do not merge its diverged branch as-is. | New current-main branch/PR, exact source baselines, corrected lock ledger references, no stale copied inventory. |
| R2 | Preserve F2 as open and make the untracked/external writer inventory a named deployment-owner gate. | Complete writer/credential inventory and explicit classification; no unsupported writer shares the runtime credential. |
| R3 | Align F4 candidate locks with RW-5's individually acquired sorted Thread/Hypothesis locks and lock registry. | Exact helper call sequence and two-session proof; no set-based ordered query claimed as lock-order proof. |
| R4 | Resolve Signal-lock placement with the D4.2 owner rather than appending it to the RW-5 helper implicitly. | Written lock mode/order, cross-writer deadlock analysis, and PostgreSQL interleaving proof. |
| R5 | Specify the exact F3 PL/pgSQL body, security mode, owner, safe search path, grants, SQLSTATE, and predicate. | Independent SQL review and both F3 race orders plus no-op/status/non-matched tests on disposable PostgreSQL. |
| R6 | Specify F4 refresh behavior and cover the current preloaded-Thread paths in the RW-5 compatibility proof. | `populate_existing`/refresh semantics demonstrated after lock wait; no stale eligibility accepted. |
| R7 | Complete the F1 direct-DML/lock-helper/function grant mapping without promoting `watch_runtime` or inventing a host. | Per-operation/column manifest, emitted-SQL proof, effective privilege tests, and explicit external deployment residual. |
| R8 | Complete exact trigger/migration definitions and cutover/rollback/topology proof requirements. | Complete executable DDL, privilege review, NOWAIT rollback proof, legacy-row preservation, TRUNCATE/CASCADE/partition tests. |
| R9 | Keep D2, D4.1a, D4.2, RW-5, D3/D5, and D6 proof ownership separated as in §8. | Cross-document proof map with no duplicated authority or premature scope expansion. |

## 10. Final disposition

**Physical design acceptance: NOT RECOMMENDED at this review point.** PR #282 has now recorded the corrected RW-5 rule (individual sorted Thread then Hypothesis locks through the canonical helper) and F4's post-lock ORM refresh requirement in §13.6. Those are design corrections, not implementation or PostgreSQL proof. The exact executable trigger/function bodies, effective privilege manifest, migration/rollback proof, and target-version race evidence remain incomplete. The earlier D4.2 section proposes a trailing sorted Signal `FOR SHARE` lock, but §13.6 leaves its placement unresolved; it remains provisional pending explicit D4.2 owner acceptance or revision. F1 is not a deployment-ready privilege contract, and F2 remains an explicit blocker.

**Implementation authorization: NOT GRANTED.** PR #282's merge records the design reconciliation only; it does not authorize implementation or disposition writes. No ORM/model, SQL/function, migration, role/grant, TaskRuntime, ingestion, test, database, or runtime change is authorized by this review. SignalDisposition writes remain disabled. The accepted Decision 7 all-three-outcomes gate remains binding.

**Next bounded action:** obtain the D4.2 owner's explicit Signal-lock decision and complete the reviewable F3 trigger/security/SQLSTATE/proof specification. Preserve F1's deployed-identity/privilege residual and F2's external Thread-writer inventory as open gates; do not fabricate host or credential evidence. Then request a fresh independent physical-contract review. Only after design acceptance may separate RW4-1 implementation authorization be requested.
