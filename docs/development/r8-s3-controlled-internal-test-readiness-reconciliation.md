# R8-S3 — Controlled internal-test readiness reconciliation

**Date:** 2026-12-02  
**Audit baseline:** `main` at `7f0a6122a54b03f1fd9a85b691c5092d25901463` (PR #275 squash merge).  
**Disposition at R8-S3/R8-S4 audit time:** **Pre-R8-ready; R8-ready entry NOT SATISFIED.** R8-S4 later recorded scope acceptance. R8-S5 subsequently granted the separate state-transition authorization; see §8 for the current bounded disposition.  
**Scope reviewed:** exactly CG-01 + C-01, Path A, technical operability only, disposable isolated environment.  
**Audit mode:** read-only repository/evidence-record review. No local evidence bytes were opened or modified during this audit.

## 1. Executive decision

The accepted R8-S1 objective/protocol and R8-S2 no-capability-expansion decision are consistent when read together:

- Retain exactly the frozen CG-01 + C-01 technical scope.
- Add no capability for the accepted technical-operability objective.
- Preserve excluded capabilities behind their independent Full Design, consumer, and authorization gates.
- Retain D6's compositional proof model and its explicit limitations.
- Keep criterion 1 **PARTIAL** and the project **Pre-R8-ready**. No R8-ready transition is inferred from successful scenario executions or documentation merges.

At the time of this R8-S3 assessment, no additional technical capability or scenario execution was identified as necessary, and the separate Operator transition authorization remained outstanding. R8-S4 later recorded scope acceptance and R8-S5 subsequently granted the transition authorization; see §8.

## 2. Reconciled authority and scope

The controlling records are:

- [PLAN.md](../../PLAN.md) — current milestone/status authority.
- [R8 development states](r8-development-states.md) §2.5 — six R8-ready entry requirements and state-transition rules.
- [R8-S1 operating protocol](r8-ready-internal-test-operating-protocol.md) — purpose, environment, scope, evidence requirements, stop conditions, and planning-only authorization.
- [Scope and proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md) — exact CG-01/C-01 contracts and proof obligations.
- [R8-ready gap analysis](r8-ready-entry-gap-analysis.md) §§8–10 — D6 proof disposition and accepted R8-S2 decision.
- [docs/testing.md](../testing.md) — immutable execution records, pins, hashes, and qualifications.

The current controlled scope is:

1. **CG-01:** experience-free authenticated Operator-update baseline.
2. **C-01:** one configured synthetic-source intake followed by authenticated Operator update.

The following remain outside this scope: C-02/model-assisted Thread updating, retrieval/Context and retained-experience use, RW-D99/RW-D133 claim-level attribution, SignalDisposition/triage, Thread creation/reactivation, cross-origin canonicalization, production host/runtime, live providers, treatment comparison, scored RWN-01, and formal/scored R8. RW4-1 physical DDL remains a separate Full Design gate; PR #222 remains intentionally open.

## 3. Evidence-package audit against R8-S1 §7

R8-S1 §7 requires eleven evidence elements. The following assessment uses the committed run records and previously recorded Operator integrity checks. It does not claim a fresh recomputation of local evidence-file hashes in this repository audit.

| Required element | CG-01 Revision 9 | C-01 successful application-identity run | Audit result |
|---|---|---|---|
| 1. Formal Run ID and UTC interval | `R8IT-CG01-20261201T105246Z-d3815a88`; 10:52:46.3536870Z–10:53:25.5371621Z | `R8IT-C01-20261202T105559Z-906e9237`; 10:55:59.2159325Z–10:56:32.6408395Z | Documented for both |
| 2. Exact mainline and frozen scenario source | Main baseline `421a69da39f2a6bd144d616ea25198c9b85af2c6`; executable source `56f2c7972631fb8d996322691ac329874932c4c9` | Main/provisioner baseline `a092b8c035db30343c11eddf8cc724a0d8f828f0`; scenario source `f5fdc90369c97d586a8ff453c77c28636b1f87a3` | Documented for both |
| 3. Test node and packet/wrapper/runner/provisioner pins | CG-01 Revision 9 packet, wrapper, runner, and test node are recorded in `docs/testing.md` | Packet `2bc80fcc2de255d6f247330acea0db799b6a832b`; wrapper `9c8ab8c15607d2c8305d560efeab005715241378`; provisioner `1e555057c36f0698091667d88c731bdd572ffb32`; test `7bedc5ee243f5c12b6e5f8aa26a9b69d23d91612`; runner `041494253fca55a6d11207d04d55d9959a5fc0b3` | Documented; exact pins preserved |
| 4. Immutable DB image and fixture/source identity | PostgreSQL image digest `sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`; fixture-backed Signal/Snapshot | Same image digest; one configured synthetic source and deterministic FakeFetcher | Documented for both |
| 5. Host/tool/interpreter provenance and actual DB role observations | Actual application Session observed as `watch_test_app`; interpreter qualification recorded | Actual `session_user=current_user=watch_test_app`; migration/test/app roles recorded; uv used CPython 3.14.7, not preflight Python 3.12.12 | Role and interpreter observations documented; complete host/tool inventory was not independently rechecked from local metadata |
| 6. Functional result and persisted assertions | Targeted test 1 passed; request/commit/completion Events, EvidenceLink read-back, replay and no-TeamExperience assertions recorded | Targeted test 1 passed; one fake fetch/intake, Task terminal states, Operator Events, EvidenceLink/Outcome, exact replay, no confidence change, no TeamExperience | Documented; C-01 detailed persisted assertions belong to frozen test, not wrapper manifest |
| 7. Raw transcript and SHA-256 | `FB9808A4B238D1B8A47550EB086A8BA70F3EC5F6B86065DC24B0B78BAD245652` | `C594DA6A75D675A024760CD8335AA686369E4AF395AA614C0050AB71A34DFF06` | Hashes recorded; prior independent checks reported |
| 8. Sanitized excerpt and SHA-256 | `7D03FBC0584FDC6F59F918C5DB9711FF802C3F0A0C0FCC7286104B1CB6FCB92A` | `75DB7E67A2770D061592B9592961CFD1D81B8B26356C826CEF152F599AA12757` | Hashes recorded; prior independent checks reported |
| 9. Metadata, validation, paths and hashes | Metadata SHA-256 `854E596D330286DADD65A6FD606DBCC94B3BB9D2E2A459185E349DB1281C3499`; validation true and empty validation error recorded | Metadata SHA-256 `619C2FE6478370CEA0F5361F31DF403B0795B425788FBF11F34F9015C3766E57`; exactly three files recorded | Documented; prior Operator hash recomputation reported |
| 10. Environment restoration and disposable cleanup | Environment restoration, disposable container/volumes and worktree cleanup reported PASS | Tracked environment restoration, container/volumes and detached worktree cleanup reported PASS | Documented for both |
| 11. Limitations, deviations, stop events and disposition | Bounded CG-01 PASS; interpreter qualification and exclusions retained | Bounded C-01 PASS; earlier failed attempt retained; interpreter qualification and exclusions retained | Documented; historical outcomes remain immutable |

### 3.1 Evidence integrity and access qualification

The evidence directories are local and intentionally not committed:

- CG-01: `%LOCALAPPDATA%/Watch-Project/Evidence/CG-01/R8IT-CG01-20261201T105246Z-d3815a88/`
- C-01: `%LOCALAPPDATA%/Watch-Project/Evidence/C-01/R8IT-C01-20261202T105559Z-906e9237/`

The committed records state that the Operator independently recomputed the relevant hashes and that they matched. The C-01 directory contains exactly metadata, raw transcript, and sanitized excerpt. The CG-01 record likewise identifies those three artifacts and their hashes.

**Audit limitation:** this read-only repository review did not have access to the local directories, inspect metadata contents, or recompute file bytes. It therefore verifies the committed record's artifact paths, hashes, prior integrity-check results, and recorded role/interpreter observations; it does not independently validate every metadata field, the complete host/tool version inventory, or binary integrity. The prior bounded protocol PASS dispositions remain the recorded outcomes; this review does not upgrade them. Do not regenerate, edit, upload, or replace the preserved evidence to address this limitation. A read-only offline metadata/hash check may corroborate the existing package without rerunning either scenario.

### 3.2 Overall evidence disposition

Both latest bounded scenario packages are documented as protocol **PASS** for their exact frozen paths and stated limitations. The failed C-01 run `R8IT-C01-20261202T092815Z-9bb7524c` remains an immutable **FAIL**. Earlier CG-01/C-01 attempts retain their original FAIL/INCONCLUSIVE dispositions; they are not upgraded or rewritten.

No evidence gap identified in the committed records requires another CG-01 or C-01 invocation. The absence of a complete integrated failure/concurrency cross-product is accepted under D6's compositional proof rule, not silently waived. C-01 source intake and the later Operator update remain separate commits.

## 4. Current six-criterion readiness assessment

| # | R8-ready entry requirement | Current status | Basis / remaining work |
|---|---|---|---|
| 1 | Frozen, bounded R8-ready scope and explicit authorization for the implementation/test slice | **PARTIAL — sole entry decision gap** | CG-01 + C-01, Path A and D6 proof model are frozen; R8-S1 and R8-S2 decisions are accepted. R8-S4 records explicit Operator acceptance of the bounded scope and residual limitations. The separate state-transition authorization remains outstanding. |
| 2 | Runnable end-to-end path through shared authority boundary | **SATISFIED for selected in-process paths** | Both exact frozen paths have bounded application-identity PASS evidence. No production host/deployment claim. |
| 3 | Focused tests and real-PostgreSQL proofs for relied-upon invariants | **SATISFIED for bounded paths** | Both scenarios passed against disposable PostgreSQL; C-01's exact 13-column Plan INSERT allow-list and actual application role were observed. |
| 4 | Team/domain isolation, provenance, safe rejection/abstention, atomicity and replay | **SATISFIED for bounded paths** | D6 compositional proof model: integrated success-path assertions plus component/regression proofs at owning boundaries. No exhaustive integrated cross-product claim. |
| 5 | Reproducible fixtures, baseline, logs/results, exact tested SHA and disposable cleanup | **SATISFIED for bounded runs, with interpreter qualification** | Exact pins, Run IDs, transcripts, excerpts, metadata, hashes, and cleanup are recorded. Python 3.14.7 was used by uv; Python 3.12.12 parity is not claimed. This audit did not reopen local evidence bytes. |
| 6 | Documented unimplemented Full Design requirements and known limitations | **SATISFIED for selected scope** | R8-S2 and the capability matrix preserve exclusions, owners/gates, limitations, and reopen triggers. |

**Conclusion at the R8-S3 audit time:** no demonstrated missing technical capability blocked the accepted R8-S1 objective. Criterion 1 remained partial because the final Operator entry decision and separate transition authorization were outstanding. R8-S4 and R8-S5 subsequently completed those Operator decisions; the current bounded disposition is recorded in §8.

## 5. Bounded closure plan

No code, schema, migration, grant, role, runtime, test, wrapper, runner, fixture, or evidence changes are required for this closure plan.

1. **Operator scope/entry decision.** Review and explicitly accept or reject the consolidated R8-ready scope: exactly CG-01 + C-01, technical-operability-only, disposable isolated environment, D6 compositional proof model, and all exclusions/limitations in this record.
2. **Separate state-transition authorization.** If and only if the Operator accepts the scope and residual risks, explicitly authorize the project-state transition from Pre-R8-ready to R8-ready. Scope acceptance must not be treated as transition authorization.
3. **Documentation reconciliation.** After those decisions, update `PLAN.md` as the status authority and reconcile this decision into the gap analysis, scope/capability matrix, and operating protocol. Preserve this audit baseline and all historical evidence dispositions.
4. **Exact-head verification and independent review.** Review the documentation-only diff, verify links/status consistency, confirm no executable or evidence artifacts changed, and run the applicable documentation CI.
5. **Stop at the authorized boundary.** Do not invoke CG-01/C-01, allocate Run IDs, create evidence, mutate environments, implement deferred capabilities, or start formal/scored R8. Any such action requires separate explicit authorization.

### Closure acceptance checklist

- [ ] Operator explicitly accepts the exact bounded R8-ready scope and residual limitations.
- [ ] Operator separately authorizes the R8-ready state transition.
- [ ] `PLAN.md` records the exact decision, baseline, scope and authorization.
- [ ] Documentation diff receives independent review and required CI passes.
- [ ] No historical Run ID, evidence file, or prior disposition is changed.

## 6. Authorization boundary and next action

This reconciliation is an assessment and proposal only. It does not authorize an R8-ready transition, further scenario execution, Run ID allocation, evidence creation, environment provisioning/mutation, implementation, production/persistent database operation, live provider, scope expansion, or formal/scored R8.

**Next action at the R8-S4 checkpoint (superseded by R8-S5):** obtain the Operator's separate explicit authorization for the Pre-R8-ready → R8-ready state transition. Scope acceptance was complete at that checkpoint; R8-S5 subsequently granted the authorization, with the current bounded disposition recorded in §8.


## 7. R8-S4 follow-up — Operator scope decision recorded (2026-12-02)

The Operator accepted the exact bounded CG-01 + C-01 Path A scope, the D6 compositional proof model and all documented residual limitations, with no additional conditions. The decision is recorded in [R8-S4 Operator scope acceptance](r8-s4-operator-scope-acceptance.md).

This satisfies the scope-acceptance decision requested in §5, but not the separate state-transition authorization. Criterion 1 remains **PARTIAL** pending that authorization; criteria 2–6 retain their bounded statuses. The project remains **Pre-R8-ready**. No transition, further scenario execution, Run ID allocation, evidence creation, implementation, or environment change is authorized.


## 8. R8-S5 follow-up — separate state-transition authorization granted (2026-12-02)

The Operator separately authorized the **Pre-R8-ready → R8-ready** transition for exactly the accepted CG-01 + C-01 Path A baseline: technical operability only, disposable isolated environment, D6 compositional proof model, and all residual limitations recorded in R8-S2/R8-S3 and accepted in R8-S4. The decision is recorded in [R8-S5](r8-s5-operator-r8-ready-transition-authorization.md).

Criterion 1 is now **SATISFIED** by the combination of R8-S4 scope acceptance and R8-S5 transition authorization. Criteria 2–6 retain the statuses and qualifications in §4. Overall R8-ready entry is **SATISFIED for the bounded CG-01 + C-01 Path A internal-testing scope only**. This does not upgrade any scenario result, alter evidence, claim production readiness, complete Full Design, or authorize formal/scored R8.

The state becomes authoritative on `main` when the documentation reconciliation is merged. No additional scenario invocation, Run ID allocation, evidence creation, environment change, implementation, production/persistent database operation, scope expansion, or formal/scored R8 is authorized.
