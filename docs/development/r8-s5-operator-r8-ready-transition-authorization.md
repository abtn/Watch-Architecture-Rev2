# R8-S5 — Operator authorization for Pre-R8-ready → R8-ready transition

**Decision date:** 2026-12-02  
**Authorization:** **GRANTED** by the Operator's explicit instruction: “Please continue to Pre-R8-ready → R8-ready transition, naming the accepted CG-01 + C-01 baseline and scope.”  
**Accepted scope decision:** R8-S4, accepted without additional conditions.  
**Transition:** Pre-R8-ready → R8-ready.  
**Status authority:** `PLAN.md`. This record authorizes the bounded state transition; the status becomes authoritative on `main` when this documentation reconciliation is merged.

## 1. Authorized baseline and scope

The authorization is limited to the previously accepted Path A technical-operability baseline:

1. **CG-01** — experience-free authenticated Operator-update baseline. Successful bounded application-identity run: `R8IT-CG01-20261201T105246Z-d3815a88`; frozen executable source `56f2c7972631fb8d996322691ac329874932c4c9`; main baseline `421a69da39f2a6bd144d616ea25198c9b85af2c6`.
2. **C-01** — one configured synthetic-source intake followed by authenticated Operator update. Successful bounded application-identity run: `R8IT-C01-20261202T105559Z-906e9237`; frozen scenario source `f5fdc90369c97d586a8ff453c77c28636b1f87a3`; provisioner/main baseline `a092b8c035db30343c11eddf8cc724a0d8f828f0`.

Purpose remains **technical operability only**. Environment remains **disposable and isolated**. Path A remains selected. The accepted proof model is D6's compositional model: integrated successful-journey assertions, component/regression proofs at owning service and transaction boundaries, disposable PostgreSQL evidence, and exact execution/evidence records. The qualifications remain binding, including that C-01 source intake and the later Operator update are separate commits and that no exhaustive integrated failure/concurrency cross-product is claimed.

The authorization accepts no scope beyond these two bounded paths and does not reclassify any deferred capability as implemented, proven, or unnecessary for other objectives.

## 2. Entry-criteria disposition

| # | R8-ready entry criterion | Status after authorization |
|---|---|---|
| 1 | Frozen, bounded scope and explicit Operator authorization | **SATISFIED** — exact scope and residual limitations accepted in R8-S4; separate state-transition authorization granted here |
| 2 | Runnable end-to-end path through shared authority boundary | **SATISFIED for selected in-process paths only** |
| 3 | Focused tests and real-PostgreSQL proofs for relied-upon invariants | **SATISFIED for bounded paths only** |
| 4 | Team/domain isolation, provenance, safe rejection, atomicity and replay | **SATISFIED compositionally for bounded paths only** |
| 5 | Reproducible fixtures, baseline, evidence and disposable cleanup | **SATISFIED for recorded bounded runs, with interpreter/evidence-access qualifications** |
| 6 | Documented unimplemented Full Design requirements and limitations | **SATISFIED for selected scope** |

**Overall disposition:** R8-ready entry is **SATISFIED for the bounded CG-01 + C-01 Path A internal-testing scope**. This is not a claim of general architecture completion.

## 3. Preserved exclusions and limitations

The following remain outside this authorization and retain their independent gates: C-02/model-assisted Thread updating; retrieval/Context and retained-experience use; RW-D99/RW-D133 claim-level attribution; SignalDisposition/triage; Thread creation/reactivation and broader RW-5 behavior; cross-origin canonicalization; production host/runtime and live providers; treatment comparison; scored RWN-01; formal/scored R8; and RW4-1 physical DDL (PR #222 remains intentionally open).

The C-01 run used CPython 3.14.7 through uv; CPython 3.12.12 parity is not claimed. The R8-S3 repository audit did not reopen local evidence bytes or independently recheck all host/tool metadata. These qualifications are not waived. Prior failed/inconclusive runs and evidence remain immutable.

## 4. Authorization boundary

This authorization grants only the **Pre-R8-ready → R8-ready state transition** for the exact baseline and scope above. It does **not** authorize:

- another CG-01 or C-01 invocation, any other scenario, or an additional campaign;
- Run ID allocation, evidence creation, regeneration, modification, or upload;
- environment provisioning/mutation, database migration, grants, roles, or persistent database changes;
- implementation of source, tests, schema, migrations, wrappers, runners, or deferred capabilities;
- production host, credentials, services, persistent production database, or live provider access;
- scope expansion, Full Design acceptance, production readiness, treatment/scoring, or formal/scored R8.

Any such activity requires its own separate explicit authorization. No historical Run ID, evidence package, result, or disposition may be reused, rewritten, or upgraded.

## 5. Effective-state rule

This record and the associated status reconciliation are prepared on the R8-S4 documentation branch. The status authority remains `PLAN.md`; the R8-ready state is effective on the project mainline only after the reviewed documentation reconciliation is merged. Until then, `main` continues to report its prior Pre-R8-ready status. No merge is implied by this authorization record.
