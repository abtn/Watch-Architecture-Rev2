# R8-S1 — Controlled internal-test objective and operating protocol

**Status:** R8-ready entry authorized for the frozen CG-01 + C-01 Path A scope; scenario execution remains separately unauthorized.  
**Project state:** R8-ready for bounded internal testing only (transition authorization recorded in R8-S5; status effective on `main` after documentation merge).  
**Selected path:** Path A.  
**Technical scope:** exactly CG-01 + C-01.  
**Purpose:** technical operability only.  
**Environment:** disposable, isolated test environment.  
**Authorization boundary:** planning and documentation only. No scenario execution is authorized.

## 1. Accepted Operator decisions

The Operator selected and confirmed:

| Decision | Accepted value | Consequence |
|---|---|---|
| Internal-test purpose | **Technical operability only** | Evaluate governed workflow behavior, authority boundaries, integrity, reproducibility and evidence. Do not evaluate model quality, retained-knowledge value, usability outcomes or treatment effect. |
| Environment | **Disposable isolated environment** | Use disposable test infrastructure and synthetic data only. No production host, persistent production database, production credentials or live provider. |
| Scope | **Frozen CG-01 + C-01** | Do not add C-02, retrieval/Context, triage, Thread lifecycle expansion or other capabilities. |
| Immediate authorization | **Planning and documentation only** | Prepare/reconcile this plan. No execution packet activation, Run ID allocation, evidence creation, scenario invocation or environment mutation. |

These decisions settle the R8-S1 planning choices. They do not satisfy all R8-ready entry criteria and do not authorize an R8-ready state transition. R8-S5 subsequently granted the separate state-transition authorization for this exact bounded scope; that later authorization does not change this protocol's planning-only execution boundary.

## 2. Objective and test questions

Establish whether the minimum selected Watch workflows operate through their existing governed authority boundaries and produce durable, attributable, replay-safe and independently reviewable technical outcomes in a disposable environment.

The controlled test is intended to answer:

1. Does CG-01 complete the frozen authenticated Operator-update baseline?
2. Does C-01 complete one configured synthetic-source intake followed by the frozen authenticated Operator update?
3. Do the exercised operations preserve the tested application identity, Team/domain isolation, provenance, transaction, terminal-state and replay contracts?
4. Can a reviewer reconcile exact source/test pins, observed results, evidence integrity and disposable-resource cleanup?

This is a technical operability assessment. It is not a model-reasoning benchmark, retained-experience evaluation, product usability study, treatment comparison, scored RWN-01 run, production-readiness assessment or formal R8 acceptance.

## 3. Frozen scope

### Included

- **CG-01:** experience-free authenticated Operator-update baseline.
- **C-01:** one configured synthetic source intake followed by authenticated Operator update.
- Existing accepted application/test identity boundaries and disposable PostgreSQL proofs relied upon by these exact paths.
- Existing compositional proof model accepted in D6: integrated successful-journey assertions plus component/regression proofs at their owning service/transaction boundaries, disposable PostgreSQL evidence, and exact execution/evidence records.

### Explicitly excluded

- C-02 `update_thread` and its remaining RW3.4 qualifications.
- RW4-4 retrieval/Context and retained-experience use.
- RW-D99/RW-D133 claim-level knowledge-use attribution.
- SignalDisposition, `triage_signal`, and partial triage.
- Thread creation/reactivation and broader RW-5 behavior.
- Cross-origin canonicalization.
- Live model providers, production host/composition root, production credentials or deployment.
- Treatment comparison, scoring, RWN-01, and formal/scored R8.
- Any broader scenario, campaign, or integrated failure/concurrency cross-product absent a newly identified proof obligation and separate decision.

A capability in the excluded list is not an implicit prerequisite while the test makes no claim about it. If a selected test or proposed claim depends on an excluded capability, stop and return for a scope decision rather than implementing a workaround.

## 4. Operating protocol — planning baseline

The following describes the required protocol for a future separately authorized attempt. It is not an executable authorization or command packet.

### A. Preflight contract

Before any future Run ID allocation, a separately approved execution packet must identify and verify:

- exact repository, mainline commit, branch/worktree state and clean synchronization;
- frozen scenario source, test node, wrapper, runner, provisioner and execution-packet pins;
- exact disposable database image by immutable digest;
- synthetic fixture and configured source identity;
- explicit application/test identity and expected effective privileges;
- required tools and versions, without conflating host Python with the interpreter actually selected by `uv`;
- evidence root writability and evidence initialization prerequisites;
- disposable resource isolation and cleanup procedure;
- environment-variable capture/restoration contract;
- exact command, invocation count, stop conditions and expected outputs.

Any pin mismatch, dirty/diverged checkout, unexpected identity/privilege, unavailable pinned image, evidence initialization failure, or failed cleanup precondition is a preflight refusal. No Run ID is allocated on preflight refusal.

### B. Logical test sequence

1. Verify the approved source and disposable-environment preflight.
2. Exercise the frozen CG-01 authenticated Operator-update baseline.
3. Exercise the frozen C-01 one-source configured synthetic intake path.
4. Verify the intended downstream authenticated Operator update and durable outcomes.
5. Reconcile persisted assertions, identity/provenance, replay behavior and evidence.
6. Verify environment restoration and removal of disposable containers, volumes and worktrees.

This sequence does not assert workflow-wide atomicity: C-01 source intake and the later Operator update are separate commits. A later Operator failure must not be represented as rolling back an already committed intake.

### C. Run ID and invocation discipline

- Allocate a unique formal Run ID only after every technical preflight gate passes and immediately before the authorized runner invocation.
- Once the runner invocation boundary is crossed, the Run ID is consumed regardless of outcome.
- Never reuse or retry a consumed Run ID.
- If evidence initialization fails before runner invocation after allocation, reserve the ID permanently and record that no scenario attempt occurred.
- No retry, second invocation, alternate identity, image substitution, scope expansion or evidence regeneration without separate explicit authorization.

The historical C-01 Run IDs remain immutable and are not reusable:
- Failed: `R8IT-C01-20261202T092815Z-9bb7524c`.
- Successful: `R8IT-C01-20261202T105559Z-906e9237`.

No new Run ID is allocated by this R8-S1 planning record.

## 5. Acceptance and disposition model

Assess four independent dimensions:

| Dimension | Required evidence |
|---|---|
| Functional behavior | Frozen scenario assertions and expected durable terminal state |
| Authority and integrity | Actual application identity, effective privileges, Team/domain ownership, source provenance and allowed-write boundary |
| Transaction and replay | Required commit/rollback/recovery/idempotency/replay assertions at the owning service or transaction boundary |
| Reproducibility and cleanup | Exact source/artifact pins, fixture, environment observations, evidence hashes, restoration and disposable-resource cleanup |

Use one overall disposition:
- **PASS** — all required behavior, authority/integrity, evidence and cleanup gates pass.
- **FAIL** — a required behavior or integrity contract fails.
- **INCONCLUSIVE — EXECUTION** — execution provenance or protocol is insufficient.
- **INCONCLUSIVE — EVIDENCE** — behavior may pass, but required evidence or its integrity is incomplete.
- **BLOCKED — PREFLIGHT** — a preflight gate refuses before runner invocation.

A focused behavioral PASS alone is not an overall protocol PASS. Preserve every attempt and its evidence as immutable history; a later correction does not rewrite an earlier result.

## 6. Stop conditions

Stop the affected attempt and preserve its result if:

- source, packet, wrapper, runner, test, provisioner, fixture or image pins differ from the approved manifest;
- actual application identity or effective privilege differs from the approved contract;
- persistent/production database or host access is detected;
- Team/domain isolation, provenance, allowed-write scope or replay/atomicity invariant fails;
- unexpected durable side effects occur;
- evidence initialization/capture/validation fails;
- environment restoration or disposable resource cleanup cannot be verified;
- the scenario requires an excluded capability or a new unaccepted authority/write path.

Do not improvise a workaround, broaden the test, switch identities, substitute an image, or retry after a consumed invocation.

## 7. Evidence package for a future separately authorized run

The future execution packet must require, at minimum:

1. Formal Run ID and UTC start/end timestamps.
2. Exact mainline and frozen scenario source commits.
3. Exact test node and all wrapper/runner/provisioner/packet pins.
4. Immutable database image digest and fixture/source identity.
5. Host/tool/interpreter provenance and actual database role observations.
6. Functional results and required persisted-state assertions.
7. Raw transcript and SHA-256.
8. Sanitized excerpt and SHA-256.
9. Metadata with validation outcome and exact artifact paths/hashes.
10. Environment restoration and disposable-container/volume/worktree cleanup results.
11. Explicit limitations, deviations, stop events and final disposition.

Evidence files are preserved unchanged. Raw transcripts and sensitive local evidence are not committed to the repository unless a separate reviewed policy explicitly requires a safe artifact.

## 8. Authorization boundary and current status

**This document remains a planning/operating protocol, not an execution packet.** The earlier `authorization=planning` decision governed preparation of this protocol. R8-S5 separately authorizes only the bounded project-state transition; it does not authorize:

- scenario invocation, including CG-01 or C-01;
- formal Run ID allocation or evidence creation;
- test environment provisioning or mutation;
- database migration, grant, role or persistent database changes;
- production host, credentials, services or live provider access;
- implementation changes to tests, source, schema, migrations, wrappers or runners;
- scope expansion, additional campaign, or formal/scored R8 activity.

Any future execution or implementation requires a separate explicit authorization identifying the exact source, packet, wrapper, test node, command, identity, image, fixture, evidence root, invocation count, cleanup contract and stop conditions. A planning decision is not that authorization.

**Current authorized project state:** R8-ready for exactly the bounded CG-01 + C-01 Path A internal-testing scope, once the R8-S5 documentation reconciliation is merged to `main`. Criterion 1 is SATISFIED by the R8-S4 scope acceptance plus the separate R8-S5 state-transition authorization. Criteria 2–6 retain their bounded qualifications in [R8-S3](r8-s3-controlled-internal-test-readiness-reconciliation.md) and the [R8-ready gap analysis](r8-ready-entry-gap-analysis.md). R8-S2 remains accepted: no additional capability is required for this objective; preserve excluded capabilities behind independent gates. Scenario execution, Run ID allocation, evidence creation, environment provisioning/mutation, implementation, production/persistent database operation, scope expansion, and formal/scored R8 remain unauthorized.

## 9. Decision record

- Operator decisions reconciled: 2026-12-02.
- Purpose: technical operability only.
- Environment: disposable isolated environment.
- Scope: frozen CG-01 + C-01.
- State-transition authorization: granted separately in R8-S5 for the bounded CG-01 + C-01 scope.
- Scenario execution authorized by this record: **NO**.
