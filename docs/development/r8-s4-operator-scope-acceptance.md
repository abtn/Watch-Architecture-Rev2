# R8-S4 — Operator scope acceptance and entry-criteria reassessment

**Decision date:** 2026-12-02  
**Assessment baseline:** `main` at `f0616faf2fccaeff49d6b26281b331c6ba4de457` (PR #276 squash merge).  
**Operator scope decision:** **ACCEPTED** — exact bounded CG-01 + C-01 scope and documented residual limitations.  
**State-transition authorization:** **NOT GRANTED / NOT REQUESTED** by this decision.  
**Current project state:** **Pre-R8-ready**.

## 1. Operator decision recorded

The Operator explicitly accepted the proposed bounded R8-ready internal-testing scope:

> I accept the bounded R8-ready internal-testing scope consisting exclusively of CG-01 and C-01, Path A, for technical operability in a disposable isolated environment. I accept the D6 compositional proof model and its stated qualifications, and acknowledge all exclusions and residual limitations documented in the R8-S3 reconciliation and R8-S2 decision. This acceptance does not claim Full Design completion, production readiness, or formal R8 acceptance.

The Operator supplied no additional conditions or comments.

This decision accepts the scope and its residual limitations only. It does **not** authorize the Pre-R8-ready → R8-ready state transition, scenario execution, Run ID allocation, evidence creation, environment provisioning/mutation, implementation, production/persistent database operation, scope expansion, or formal/scored R8. No transition authorization is inferred.

## 2. Frozen accepted scope

The accepted scope remains exactly:

1. **CG-01** — experience-free authenticated Operator-update baseline.
2. **C-01** — one configured synthetic-source intake followed by authenticated Operator update.

Purpose is technical operability only. Environment is disposable and isolated. Path A remains selected. The D6 compositional proof model is accepted for these bounded paths: integrated successful-journey assertions plus component/regression proofs at owning service/transaction boundaries, disposable PostgreSQL evidence, and exact execution/evidence records.

The accepted scope does not expand or waive any independent Full Design, consumer, implementation, or authorization gate. The exclusions and residual limitations in the R8-S2 and R8-S3 records remain binding, including production host/runtime, retrieval/Context and attribution, SignalDisposition/triage, Thread creation/reactivation, cross-origin canonicalization, live providers, treatment/scoring, RWN-01, and full RW-0–RW-5 foundation closure.

## 3. Six-criterion reassessment

The assessment is against the actual bounded evidence and the accepted scope, not a claim of general architecture completion.

| # | Entry criterion | Status | Basis and qualification |
|---|---|---|---|
| 1 | Frozen, bounded R8-ready scope and explicit authorization for the implementation/test slice | **PARTIAL — remaining authorization gate** | Scope, Path A, D6 proof model and residual limitations are now explicitly accepted. The separate state-transition authorization has not been granted. Do not infer it from scope acceptance. |
| 2 | Runnable end-to-end path through the shared authority boundary | **SATISFIED for selected in-process paths** | CG-01 Revision 9 and C-01 successful application-identity run have bounded technical PASS evidence. No production host/deployment claim. |
| 3 | Focused tests and real-PostgreSQL proofs for relied-upon invariants | **SATISFIED for bounded paths** | Both selected paths passed focused tests against disposable PostgreSQL; C-01 verified actual `watch_test_app` application identity and the exact 13-column Plan INSERT allow-list. |
| 4 | Team/domain isolation, provenance, safe rejection/abstention, atomicity and replay for exercised operations | **SATISFIED for bounded paths** | D6 compositional proof model; integrated success-path assertions plus component/regression proofs at owning boundaries. No exhaustive integrated failure/concurrency cross-product claim. |
| 5 | Reproducible fixtures, baseline, logs/results, exact tested SHA and disposable cleanup | **SATISFIED for bounded runs, with qualifications** | Exact pins, Run IDs, transcript/excerpt/metadata hashes and cleanup are recorded. C-01 used CPython 3.14.7 through uv, not the 3.12.12 preflight observation. R8-S3 did not reopen local evidence bytes or independently recheck all host/tool metadata. |
| 6 | Documented unimplemented Full Design requirements and known limitations | **SATISFIED for selected scope** | R8-S2 and R8-S3 preserve exclusions, independent gates, residual limitations and reopen triggers. |

**Overall entry disposition remains NOT SATISFIED.** Criterion 1 remains PARTIAL solely because the required separate state-transition authorization is outstanding. Criteria 2–6 remain satisfied only within their recorded bounded qualifications.

## 4. Remaining gate and sequence

1. Obtain a separate, explicit Operator authorization naming the Pre-R8-ready → R8-ready state transition and the exact accepted baseline/scope.
2. Only after that authorization, reconcile the transition into `PLAN.md` and the governing status documents.
3. Perform independent documentation review and required CI; verify that no code, executable artifacts, Run IDs, evidence, or environment state changed.
4. Stop at the authorized boundary. Do not infer authorization for additional scenario runs, implementation, production operations, scope expansion, or formal/scored R8.

Until the separate authorization is explicitly granted and the authorized documentation transition is completed, the project remains **Pre-R8-ready**.
