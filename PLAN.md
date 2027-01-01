# PLAN.md — Milestones and Current Gate

This file is the **single source of current milestone status**. Other documents link here rather than copying status tables. A phase is complete only when its exit criteria and formal gate are satisfied; implementation presence alone is not completion.

## Current recorded state

- **Completed foundations:** K0–K1 and R0–R6 are complete; R6 formally closed on 2026-11-04.
- **R7-0 / R7-A:** complete.
- **R7-B B0–B3:** complete; B3 formally closed on 2026-11-10. B2's three accepted residual verification gaps remain recorded in `docs/testing.md`.
- **R7-B B4:** B4.4 formally closed on 2026-11-13 after G1–G6, exact-head verification, documentation reconciliation, and explicit Operator acceptance.
- **R7-B B5:** B5.0–B5.3 complete. **B5.4 is complete and closed** by squash-merged PR [#122](https://github.com/abtn/Watch-Architecture-Rev2/pull/122) at `29c954fe8685e0a5ddb9b205277a28b1a158c57e`. Final code/test verification and hosted CI evidence are recorded in `docs/testing.md`. Do not reopen B5.4 without a demonstrated defect.
- **R7-B B6:** complete and formally closed on 2026-11-16 after explicit Operator acceptance. Test-only PR [#124](https://github.com/abtn/Watch-Architecture-Rev2/pull/124) merged at `419312bc678901e2d22179313e6285086bee42da`. It adds three legacy-history regression proofs in `tests/test_learning_history.py` and `tests/test_experience_distiller.py`; no production code, schema, or migration changed. Exact-head local and hosted verification are recorded in `docs/testing.md` and the [B6 delivery/closeout record](docs/development/r7-b-b6-legacy-lifecycle-hardening-plan.md).
- **R7-C:** remains separately gated and is not combined with B6. RW-D99 freezes only the minimum `TaskKnowledgeReference` and typed `KnowledgeUseAssessment` needed for claim-level attribution in the newsroom harness. RW-D133 requires mapping those capabilities to named RW slices and proof obligations before authorizing any such slice. No R7-C milestone or implementation is authorized by the decision freeze.

- **R8-S1 controlled internal-test plan (2026-12-02):** the Operator accepted technical-operability-only purpose, a disposable isolated environment, frozen CG-01 + C-01 scope, and planning/documentation-only authorization. The reconciled operating protocol is [R8-ready internal-test operating protocol](docs/development/r8-ready-internal-test-operating-protocol.md). This decision authorizes no scenario invocation, Run ID allocation, evidence creation, environment provisioning/mutation, implementation, production/persistent database operation, scope expansion, or R8-ready transition. Criterion 1 remains PARTIAL and project state remains Pre-R8-ready. R8-S2 missing-capability decision is complete: no additional capability is required for the accepted technical-operability objective. Retain CG-01 + C-01 and preserve all deferred capabilities behind their independent gates; see the R8-ready gap analysis §10 and scope/capability matrix §10.
- **R8-S4 Operator scope acceptance (2026-12-02):** the Operator explicitly accepted the exact bounded CG-01 + C-01 Path A technical-operability scope in a disposable isolated environment, including the D6 compositional proof model and all documented residual limitations; no additional conditions were supplied. The decision is recorded in [R8-S4 Operator scope acceptance](docs/development/r8-s4-operator-scope-acceptance.md). This is scope acceptance only: the separate Pre-R8-ready → R8-ready state-transition authorization was not granted or inferred. Criterion 1 remains **PARTIAL** pending that authorization; criteria 2–6 remain satisfied only within their recorded bounded qualifications. The project remains **Pre-R8-ready**. No scenario execution, Run ID allocation, evidence creation, environment change, implementation, production/persistent database operation, scope expansion, or formal/scored R8 is authorized by this decision.
- **R8-S5 Pre-R8-ready → R8-ready transition authorization (2026-12-02):** the Operator separately authorized the state transition, naming the accepted CG-01 + C-01 Path A baseline, technical-operability-only purpose, disposable isolated environment, D6 compositional proof model, and all residual limitations accepted in R8-S4. The authorization is recorded in [R8-S5](docs/development/r8-s5-operator-r8-ready-transition-authorization.md). Criterion 1 is **SATISFIED**; criteria 2–6 retain their bounded qualifications. Overall R8-ready entry is **SATISFIED for this bounded internal-testing scope only**. The transition became effective on `main` when PR #277 was squash-merged at commit `a60b8c39f8a4a061b3121f789902e13ffb3613d4`. No additional scenario execution, Run ID allocation, evidence creation, environment change, implementation, production/persistent database operation, scope expansion, Full Design completion, or formal/scored R8 is authorized.


- **CG-01 evidence-remediation attempt (2026-11-29):** the Operator supplied output for the selected `test_operator_update_creates_low_hypothesis_and_verified_evidence` run. The actual clean checkout SHA was `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd`, not the remediation proposal's required `66e88ce09f6851af9bf04e9eeca9843c7c19ea60`. The observed SHA predates PR #236's native-output relay correction, so this is not a valid execution of the corrected-runner proposal. Behavioral test: **PASS (1 passed in 1.63s)**; overall disposition: **INCONCLUSIVE — EXECUTION PROVENANCE / EVIDENCE**. The manifest and database-role observations are preserved from conversation-supplied console output; no raw transcript, checksum, sanitized excerpt, formal Run ID, or execution timestamps were supplied, and Start-Transcript use remains unconfirmed. The clean worktree, PowerShell 7.6.6, uv 0.9.9, Docker 29.9.3, PostgreSQL 16.16, both observed database identities, successful static checks, and runner cleanup are recorded in [the CG-01 remediation-attempt record](docs/testing.md#cg-01-evidence-remediation-attempt--conversation-preserved-record-2026-11-29). This attempt does not replace the historical CG-01 INCONCLUSIVE record or satisfy the corrected-baseline remediation specification. The separate corrected-baseline attempt is recorded in the following bullet. No further CG-01 or C-01 execution is authorized; any additional attempt requires a new formal Run ID and separate explicit authorization.

- **CG-01 corrected-runner remediation attempt (2026-11-29):** the Operator supplied output for the selected CG-01 test on the exact corrected PR #236 source SHA `66e88ce09f6851af9bf04e9eeca9843c7c19ea60`, in a clean detached checkout. The targeted test passed (**1 passed in 0.85s**); Alembic head/current both reported `0020_rw4_task_identity`; the migration and test DB identities were observed as `watch_migrator` and `watch_test`; Ruff and Mypy passed; native command exit markers were zero; the runner reported environment restoration and disposable-container/volume cleanup. The console-captured manifest records one request/commit/completion Event each, one EvidenceLink, zero ConfidenceChanges, exact replay identity, and zero TeamExperienceChunk at all three checkpoints. **Behavioral test: PASS; overall protocol disposition: INCONCLUSIVE — EVIDENCE**, because no formal Run ID, UTC timestamps, raw transcript/checksum, or sanitized excerpt/checksum were supplied. This is separate from the prior baseline-mismatched attempt and the historical 2026-11-28 run; none is rewritten or upgraded. See [the corrected-runner attempt record](docs/testing.md#cg-01-corrected-runner-remediation-attempt--conversation-preserved-record-2026-11-29). No further CG-01 execution is authorized by this record; C-01 remains separately gated.

- **RW — world-memory reasoning loop:** the full RW-0 through RW-5 foundation exit gate remains required for Full Design and formal/scored R8 acceptance. It is not a blanket prerequisite for a separately scoped, explicitly authorized R8-ready internal test. Each R8-ready scenario must prove the integrity and authority boundaries of the capabilities it actually exercises.
- **RW-3/RW-4 Task-creator boundary:** RW-3 `update_thread` Tasks are created only by the host-authorized Operator operation specified in the RW-3 design. RW-4 `triage_signal` does not create or enqueue them. Any future application-authored follow-up creator, including a triage-triggered operation, requires a separate actor/authorization/attribution/request-Event/idempotency/replay design and explicit approval.
- **RW-3 implementation authorization:** granted on 2026-11-19 for the RW-3 implementation sequence beginning with RW3.1. This does not authorize live Cloudflare calls; provider authorization remains a separate gate.
- **RW-0 / first newsroom value-harness domain:** newsroom (Operator-confirmed 2026-11-15). Decision groups 1–8 were approved on 2026-11-16, freezing methodology, rubric, thresholds, run design, and reporting. The post-B6 static code/spec audit is complete against exact `main` SHA `91169b4931e48cb7b2803ed2066ec365f563a0ea`; it was source inspection only, not runtime or test verification. RWN-01 (the LEAP perovskite-additive study) was selected on 2026-11-16. The current RW-0 closeout branch now records an explicit D135 pre-execution deliverables register with accountable project-role owners and acceptance gates. The experiment corpus/package intentionally remains unfrozen and no scored runs are authorized. SHA-256 hashes were computed over exact bytes for 18 identified public data-release files at pinned author-repository commit `f25fbe8238422439db10877ea79295ec233c4867`, including all six model-response CSVs; the package records paths, byte lengths, Git blob SHA-1 values, and SHA-256 values. The publisher Article in Press PDF binary, visual inspection, and SHA-256 remain pending; capture is assigned to Programmer with an explicit acceptance gate. The publisher-listed Supplementary Material is assigned for capture/review and an Operator inclusion decision; Transparent Peer Review remains optional with an explicit include/exclude gate. Raw device-level data are not in the public release and the Operator must decide whether article aggregates plus Supplementary Information suffice or an author request is needed. The public repository is a data release, not a complete reproduction package. RW-0 documentation closeout was squash-merged by PR [#126](https://github.com/abtn/Watch-Architecture-Rev2/pull/126) at `cac63a01380624bbaf0c9965a363a352e46960d7`; this establishes the approved path into RW-1. PR [#127](https://github.com/abtn/Watch-Architecture-Rev2/pull/127) merged to `main` at `9ac259bb5fd5986a89955dc06cb8a185e2599993`. The source/schema audit and migration design are documented in the RW-1 proposal; its disposable-database audit reached `0018_r7b_lifecycle_review_date` and did not inspect persistent database rows. On 2026-11-16, the Operator explicitly accepted all six D132 recommendations in proposal §9: typed EvidenceLink subject FKs; fail-closed, non-null legacy Task attribution; Task-attributed supersession Event only; initial `low` confidence; preservation of `Signal.domain == Team.domain`; and deferral of projections to the retrieval slice. RW-1 implementation was separately authorized on branch `rw-1-implementation-20261116` and delivered by PR [#128](https://github.com/abtn/Watch-Architecture-Rev2/pull/128), merged to `main` at `7213a17e5ae96c3cae22ec1082af05d47b9c0d1d`. Operator-local verification and its exact tested-tree qualification are recorded in `docs/testing.md`; hosted GitHub Actions run [#1247](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/43901592622) passed on the exact final PR code/test commit `aa947983fc72f771946ebf5b0d9a781aba80d7f3`. Test-only schema-proof follow-up PR [#132](https://github.com/abtn/Watch-Architecture-Rev2/pull/132) has historical hosted CI run [#1269](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44087840152) and Operator-local verification on its then-exact head `61fa0a214e05993637695e75d8aa019449fc540d` (**1,029 passed**). The branch was subsequently updated with `main` after PR #133 merged and is now at `3c77a52af6b4fc619b6274fadabb97f3738248c5`. Fresh hosted CI run [#1309](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44265244934) passed on updated head `3c77a52af6b4fc619b6274fadabb97f3738248c5`. Operator-local verification on updated exact head `3c77a52af6b4fc619b6274fadabb97f3738248c5` now passed: fresh disposable PostgreSQL migration to `0019_rw1_world_memory`, single-head/current verification, 31 focused Evaluation tests, Ruff, Mypy (38 source files), full suite (**1,082 passed, 130 Alembic `path_separator` deprecation warnings**), and `git diff --check`. The disposable container and anonymous volume were removed; follow-up confirmed both database URL environment variables are empty, the exact branch and HEAD are intact, and the worktree is clean. The script's final environment-equality assertion reported a mismatch after cleanup, so exact restoration of the pre-run variable state is not claimed. RW-1 was formally accepted by explicit Operator disposition on 2026-11-18, within the documented physical schema/ORM/migration boundary. The schema-negative test follow-up PR #132 was squash-merged on 2026-11-18 at `a16a931ea79e915323447a1379cd0d9fe7063fb8`; documentation reconciliation PR #131 was squash-merged the same day at `db5f19928f0a853df244da465e50b26fa848309d`. Application-level obligations remain binding in their assigned later slices. RW-2 was formally accepted by the Operator on 2026-11-18 after both P1 review findings were corrected and regression-proven. PR [#134](https://github.com/abtn/Watch-Architecture-Rev2/pull/134) on `rw-2-operator-reasoning-commit-20261118` was squash-merged to `main` on 2026-11-18 at merge commit `601f7816eaa51495d7d40d4b9d32d846122b4a59` (tested documentation-inclusive PR head `61071de2e0c2cce3e33313b2bae73d3e7296a002`). Hosted CI run [#1359](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44322369751) passed on that exact SHA: fresh disposable PostgreSQL migration and Alembic checks, Ruff, Mypy, patch-whitespace check, and full suite (**1,105 passed, 130 existing Alembic deprecation warnings**). Programmer-local Windows verification also passed on that exact SHA: 23 focused RW-2 tests, Ruff, Mypy (39 source files), full suite (**1,105 passed in 356.18s**), disposable PostgreSQL migration/current-head verification, `git diff --check`, container cleanup, environment restoration, exact HEAD, and clean worktree. The two regression proofs cover cross-Thread successor rejection without state/Event mutation and confidence increase between creation and terminal finalization. RW-3–RW-5, R7-C implementation, persistent-database access, and scored newsroom execution remain separately gated. D133 continues to map both D99 capabilities to planned RW-4-KU. See the [decision record](docs/development/rw-0-decision-record.md), [implementation plan/proof matrix](docs/development/rw-implementation-plan.md), [value harness](docs/development/rw-value-harness.md), and [RWN-01 package/owner register](docs/development/rw-newsroom-scenario-package-draft.md), [implementation plan/proof matrix](docs/development/rw-implementation-plan.md), [value harness](docs/development/rw-value-harness.md), and [RWN-01 package/owner register](docs/development/rw-newsroom-scenario-package-draft.md).
- **R8 Multi-Domain Evaluation & Triage Calibration — CLOSED — Conditional GO (2026-12-25):** formally closed after the verified native triage calibration and Biology, Computer Science, and History evaluations; the optional fourth Economics domain was not added. This is a conditional research-value disposition, not production readiness or a universal generalization claim. See the [verified closeout](#r8-closeout-2026-12-25) for results, limitations, and the authorized next engineering sequence.

Detailed historical implementation and verification evidence remains in the relevant milestone records and `docs/testing.md`. This summary is not a substitute for those records.

## RW4-1B accepted architecture refinements (2026-11-26)

The Operator accepted the second architecture investigation recommendations and the resolution design. The RW4-1B design now specifies resolution as an exclusive resolve_thread operation mode within the existing operator_update Task; the existing Operator update business-commit marker/recovery path is reused, with Thread status + Team revision + one immutable thread_resolved Event committed together and TaskRuntime terminalization remaining a separate sole-authority transaction. The canonical RW-5 Team revision helper must include Thread creation, actual status transitions, and permitted pre-match domain changes, exactly once per accepted transaction. D1/F2 is corrected to the trusted application-code boundary: PostgreSQL cannot distinguish Control Room code from arbitrary SQL using the same runtime credential. Unsupported writers must be operationally excluded from that credential or separately isolated. F2 remains OPEN/BLOCKING: the Operator confirmed no production deployment, and the checked-in development credential/process/Thread-writer inventory is recorded in RW4-1B §10.4, but the actual local untracked processes and external/direct-SQL writers remain unknown; no supported Thread lifecycle writer or host runtime boundary is implemented. The database role split is now partially delivered: fresh disposable-database provisioning creates `watch_owner` (NOLOGIN), `watch_migrator` (LOGIN/NOINHERIT), and read-only `watch_runtime` (LOGIN); the Alembic CLI requires the migrator identity and assumes the owner role; CI effective-privilege tests cover the current restricted runtime. Post-merge CI #2368 passed that bootstrap/migration/test path. This does not close F1: `watch_runtime` remains SELECT-only, no host consumes it, and RW4-1-specific trigger/runtime DML grants and proofs are absent. F3/F4 and Thread-writer/privilege race proofs remain open. This is documentation/design reconciliation only; no ORM, SQL, migration, TaskRuntime, test, or runtime implementation is authorized.

## Current gate and next actionable step

**Foundation Exit three-domain smoke (PR #311 merged):** PR [#311](https://github.com/abtn/Watch-Architecture-Rev2/pull/311), adding `tests/test_foundation_exit_three_domain_smoke.py`, was squash-merged to `main` at `e056ccf35c5929edb2aef2e456d1974783a15170`. Post-merge CI run [#50771288466](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/50771288466) passed.

**Merged baseline — PRs #291–#301:** PRs #291–#296 delivered the physical/RW-5 foundation, Task identity FK, KnowledgeChunk parent-Signal guard, Team revision protocol, supported Operator `resolve_thread` writer, triage Task creation, canonical Team/hash arbitration, receipt index, deterministic matcher, immutable triage assessment receipt, stable candidate/projection fingerprints, and PostgreSQL lock proofs. PR #297 completed RW4-3 PR 3 TaskRuntime triage finalization and exact replay (merge `d82d754b1636b501064c9bf121d7efd08d752ae4`). PRs #298–#300 completed the RW-5 Decay Cycle: schema, policy and World Memory writer retrofit; decay epochs and `apply_decay` Task creation; deterministic decay execution and TaskRuntime finalization. PR #300 merged at `bde0e0d30df8ae8962144f780742294872e2ad52`; PR #301 completed RW4-4 and merged at `0d1590cb02f5eb33526e26112012078d80bd6abc`; the Alembic single head at that baseline was `0026_rw5_decay_schema`.

**RW4-4 — Bounded World-Memory Context Retrieval (PR #301 merged):** Deterministic `decision_structured_v1` World Memory is included in newly assembled Task Contexts with bounded Team-scoped Thread, Hypothesis, EvidenceLink and source-Snapshot retrieval, provenance/quote integrity validation, canonical ordering, and manifest hash/count/ID pins. Historical Context replay remains immutable and independent of later Team world-memory revision changes. PR #301 merged at `0d1590cb02f5eb33526e26112012078d80bd6abc`; no migration or TaskRuntime/triage/decay lifecycle changes were part of RW4-4.

**Host and product boundaries:** RW-D14 continues to defer `TeamDraft`. F1 is now complete on the verified baseline: PR [#317](https://github.com/abtn/Watch-Architecture-Rev2/pull/317) supplies fixed watch_owner-owned SECURITY DEFINER lock helpers, the watch_runtime lock session hook, and explicit opt-in least-privilege DML provisioning with real-login positive/negative proofs; the real watch_runtime live-stack proof is recorded below. This evidence uses disposable PostgreSQL and does not assert a production deployment. F2 remains an external deployment-writer reconciliation boundary; see RW4-1B §10.4.

**RW4-3 PR 3 — TaskRuntime finalization merged:** PR #297 delivered the triage-only `SignalTriageObservation`, two-transaction receipt/business finalization, exact replay, `assessment_receipt_stale` and `matching_pins_superseded` terminal-failure mappings, and Decision 7 disposable-test write-enable. Matched, duplicate, and deferred remain one all-outcomes gate.

**RW4-5 — D6 dormant-Thread reactivation and integrated proof (PR #302 merged):** This slice adds `0027_rw4_5_thread_reactivated_event`, matched-only `dormant → active` reactivation under the canonical Task → Team → sorted Thread → sorted Hypothesis → Signal locks, one immutable Task-attributed `thread_reactivated` Event, Team revision allocation, exact replay/corrupt-history validation, and PostgreSQL proofs for rollback, stale status races, both RW-5 decay/triage interleavings, and RW4-4 Context retrieval after decay. PR #302 was squash-merged to `main` at `b84356531aa548628700bd738b5a831bf108855a`; the Alembic single head is `0027_rw4_5_thread_reactivated_event`. It adds no Thread dormancy writer and does not change the v1 receipt schema.

**Pre-R8 stopped-Plan / paused-Objective admission hardening (+ RW-5 capacity timer split):** This focused slice makes `TaskRuntime.admit()` revalidate linked Objective and Plan ownership/status under Team → TeamPolicy → Objective → Plan locks before quota consumption or Task start side effects. Non-active Objectives and non-active Plans fail closed; only `transition_objective` and `transition_plan` are exempt from the Objective-active requirement, while a linked Plan must still be active. The capacity regression timer measures `execute_apply_decay` separately from Task setup. This change requires no migration and does not alter triage/decay Task lock paths, which carry no Objective or Plan IDs.

**RW-4-KU / D4b production matching pins:** PR [#309](https://github.com/abtn/Watch-Architecture-Rev2/pull/309) (RW-4-KU) was squash-merged at `878009aa3304bc5a16d09dcb2898e724ca488ec3`; post-merge CI run [#50637487982](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/50637487982) passed (**1,948 passed, 1 skipped, 188 warnings**). D4b freezes the LM Studio `text-embedding-bge-m3` embedding-space pin as `sha256:085c228afad8207e4c1693c161901d33266ad6835de78e13001a2db8aa19ed1b`. The `base_url` (`http://192.168.1.51:1234/v1`) is hashed into `configuration`; host/provider changes require an intentional pin update. The live four-sentence probe (0.371s) scored 0.793996 for same-story paraphrase, 0.48009 for broad-topic, and 0.34146 for unrelated text. The live 18-pair, three-domain `text-embedding-bge-m3` calibration (27 chunks, 1.455s; newsroom/devteam/generalist) measured `min_pos=0.664911`, `max_neg=0.528650`, separation `+0.136261`. At `0.820000`, results were 2/9 TP and 7/9 FN; at `0.650000`, 9/9 TP and 0/9 FP. This pilot-calibrated change sets `MINIMUM_SCORE_THRESHOLD` to `0.650000`; `WINNER_MARGIN` remains `0.050000`. Larger-corpus calibration remains carried forward to R8.

**Remaining gates stay separate:** PR #306 (RW5-P) was squash-merged to `main` at `90a7b92564cf77b1103d7e7f76aa2440b57570eb`; post-merge hosted CI run #50602043569 passed. PR #307 added `TaskDispatcher` dispatch for `triage_signal` and `apply_decay` while keeping `TaskRuntime` the sole lifecycle authority and preserving the `ingest_source` path; it was squash-merged to `main` at `628cfa9710545e4314c64f52980369fe18e6bd5b`, and post-merge hosted CI run #50611616649 passed (**1,917 passed, 1 skipped, 185 warnings**). PR #308 (`activate_team`) was squash-merged to `main` at `cd71ecf6ef950d994612cef8a1c14eac51aa724c`; post-merge hosted CI run #50623855625 passed (**1,927 passed, 1 skipped**). RW-4-KU implements the minimum RW-D99/RW-D133 claim-attribution slice in `0028_rw4_ku_claim_attribution`: immutable application-written `TaskKnowledgeReference` and typed `KnowledgeUseAssessment`, providing auditable attribution only—not mutation, approval, causal inference, or autonomous-learning authority, and not a broader R7-C expansion. `TeamDraft` (RW-D14) remains deferred, and F2 deployment-writer reconciliation remains external. F1 and the Foundation Exit live-stack proof are now evidenced on the verified baseline; the bounded R8 Multi-Domain Evaluation & Triage Calibration phase is authorized, with its execution order and constraints recorded below. No Watch-owned loop, cron, or retry loop is introduced.

**Experiment A checkpoint:** PR #304 was squash-merged to `main` at `8f1c7038b4075cbdbf3a1534f4dd62a0615196ec`; EA-3–EA-5 were executed on 2026-12-19 and classified **Inconclusive** with the limitations recorded in [the Experiment A execution report](docs/development/experiment-a-execution-plan.md#12-ea-3ea-5-execution-report-and-operator-disposition-2026-12-19). PR #305, recording the accepted Operator Option 1 EA-5 disposition, was squash-merged to `main` at `962a38068b79526264dba8ab053fe322193bd1fa`; the Experiment A pre-R8 research gate is CLOSED. RW3.4's seven PARTIAL proof rows remain deferred. This does not change production code or authorize formal/scored R8.

**RW5-P — single-tick periodic `apply_decay` schedule trigger (this PR):** a stateless trusted-host trigger reads the PostgreSQL UTC clock, coalesces missed slots to one deterministic slot, performs read-only Team/policy/epoch eligibility preflight, and invokes only the existing typed Task creator. It creates or replays pending Tasks; it never executes them. External cron/host invocation remains deployment configuration. No Watch-owned loop/daemon, `TaskDispatcher` expansion, or second runtime is added.

**Operator representation disposition (2026-12-19; Option 1):** Retain RW4-4's `decision_structured_v1` World-Memory representation (`PR #301`). Experiment A is **Inconclusive**, not evidence of general structured superiority: the `RW3-03` floor effect and vacuous empty `evidence_assessment` prevent that conclusion. Carry forward the empirical limitations and the engineering finding that production prompts must explicitly instruct evaluation of `unlinked_sources` and completion of `evidence_assessment`; explicit temporal pending-state grouping improved `hold` versus `no_update` salience on `RW3-13` in this pilot.

**Current RW-3 status (2026-11-24; main after PR #182: `183c0307c04dad0aa31dfbfb1e268d5595521e81`):** RW3.1–RW3.3 are formally accepted and merged. RW3.4 implementation, recovery corrections, and bounded proof follow-ups are merged through PRs #152, #163, #165, #167, #169, and #178; documentation reconciliation PRs #168, #170, and #180 are also merged. PR #180 reconciled the six current project documents after the PR #178 proof follow-up. PR #169's 35-row ledger is **28 PASS / 7 PARTIAL / 0 OPEN**. PR #178 adds three rejected-marker Context-tuple corruption tests, four duplicate/future terminal-marker refusal tests, and a bounded in-session attempt caller-contract audit. Its exact head `f9e75301aa9e4368d65068c0cb215851f71bfd3b` passed hosted CI #1775 with 1,303 tests, fresh PostgreSQL migration/head checks, Ruff, Mypy, and patch-whitespace validation. No Programmer-local verification was performed on #178. The broader Context tuple/state cross-product, duplicate write outcomes across every replay state, and full locked Session/Task/attempt matrix remain PARTIAL. The duplicate/future terminal-marker tests prove fail-closed refusal: an inconsistency marker is persisted, `TaskNotFinalizable` propagates, the Task remains running, and no terminal Outcome/Event is written. The caller-contract audit found only the supported locked/revalidated production callers; no synthetic unsupported-call test was added. Formal RW3.4 Operator acceptance remains deferred; the seven PARTIAL rows remain outstanding and RW3.4 is not formally accepted or closed. Production host authentication and TeamPolicy publisher/lock serialization remain external integration boundaries. The PR #169 local environment-restoration assertion failed and exact restoration is not claimed. Live provider authorization remains closed; deterministic fakes only.

**RW3.4 test-only proof follow-up is also merged** by [PR #155](https://github.com/abtn/Watch-Architecture-Rev2/pull/155), squash merge `bf65ff372ba15ae3be05d7be285b2cdd5c01779e`. Hosted CI run [#45027937954](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/45027937954) passed on exact tested PR head `fe757872774191af0f171656acceb945fafc0ee9`: 1,246 tests, Ruff, Mypy, and fresh disposable PostgreSQL migration/head checks. The follow-up adds direct proof for proposal limits and fingerprint canonicalization, forged authority-field rejection, Task-creator negative cases, Context-identity tampering during recovery, accepted-evidence Hypothesis touch behavior, same-Thread model-worker concurrent commits, and unsupported Task rejection before provider invocation.

**RW3.4 evidence-ledger reconciliation (2026-11-23):** PR #169 is merged at `2190c6362b4884286d55d1d24d94c3e176969d72`. Its bounded follow-up closes `RW-WK-01` by source audit and adds six empty-result Context-integrity cases plus four duplicate/future receipt/proposal evidence cases. PR #178 then adds three rejected-marker Context-tuple corruption cases, four duplicate/future terminal-marker refusal cases, and the bounded in-session attempt caller-contract audit. The 35-row ledger remains **28 PASS / 7 PARTIAL / 0 OPEN**. These tests strengthen `RW-CTX-06`, `RW-REPLAY-01`, `RW-RT-02`, `RW-REC-01`, and `RW-RP-01` without closing their broader qualifications. The terminal-marker tests confirm the safe refusal boundary: invalid marker cardinality/attempt identity persists an inconsistency marker but leaves the Task running with no terminal Outcome/Event. `RW-REQ-01` and `RW-POL-01` remain external integration boundaries. PR #178 exact-head hosted CI passed 1,303 tests; no local verification was performed on that PR. The #169 environment-restoration caveat remains unchanged. Zero OPEN means every obligation is mapped; it does not mean every obligation is fully proven.

**RW3.4 formal Operator disposition (2026-11-23): DEFER ACCEPTANCE.** RW3.4 remains implementation-complete and merged, but is not formally accepted or closed. Preserve the seven PARTIAL proof rows as outstanding qualifications; do not relabel them PASS or treat zero OPEN as full proof. The bounded Phase 2 follow-up in PR #178 is complete: it adds rejected-marker Context tuple coverage, duplicate/future terminal-marker refusal tests, and a supported-caller source audit for mismatched in-session attempts. It does not close the broader Context tuple/state cross-product, duplicate write outcomes across every replay state, or full locked Session/Task/attempt matrix. The terminal-marker tests deliberately preserve fail-closed behavior: ambiguous duplicate/future markers leave the Task running and do not write a terminal Outcome/Event. The seven remaining rows are `RW-REQ-01` (production host authentication/composition), `RW-POL-01` (production TeamPolicy publisher/lock serialization), `RW-CTX-06` (broader Context tuple/state coverage), `RW-REPLAY-01` (duplicate write outcomes across replay states), `RW-RT-02` (45s deadline versus >60s recovery boundary and related residuals), `RW-REC-01` (full locked Session/Task/attempt matrix), and `RW-RP-01` (repeated recovery across all duplicate Event/write outcomes). The first two remain external integration boundaries and must not be fabricated. `RW-WK-01` is PASS only for the bounded inspected-tree source audit. The #169 local environment-restoration assertion failed and exact restoration is not claimed. Live provider authorization remains closed; deterministic fakes only. RW-4–RW-5, R7-C implementation, persistent-database access, and scored newsroom execution remain separately gated.

**RW3.4 sequencing exception (2026-11-24; operational order superseded by PR #181):** The Operator explicitly permits RW-4/RW-5 work to advance while RW3.4 formal acceptance remains deferred. The ledger remains 28 PASS / 7 PARTIAL / 0 OPEN; none of the seven PARTIAL rows is reclassified. Relevant RW3.4 corrections may be carried into RW-4/RW-5 PRs when the same code path or contract is changed; unrelated residuals remain separately tracked. Production host authentication and TeamPolicy publisher/lock serialization remain external boundaries. The current production implementation order is strictly serial and splits RW4-2 into two stages: **RW4-2 Stage A (design/decision) → RW4-1 (SignalDisposition persistence) → RW-5 canonical lock helper/Team revision/writer retrofit → RW4-2 Stage B (creator implementation) → RW4-3 (matching and commit) → RW-5 decay implementation → RW4-4 (Context retrieval) → D6/RW4-5 (dormant reactivation and integrated proof)**. Stage A does not include creator code. Stage B cannot begin until RW4-1 and the RW-5 helper/retrofit have landed with real PostgreSQL lock proof. The earlier staged-parallel wording in this dated exception is superseded; only one production implementation stream may be active. Preparation/design work that does not start another production implementation stream may continue independently. RW4-3 excludes dormant-Thread reactivation; D6 decisions are accepted, and the separate RW4-5 implementation/recovery path is required before reactivation. This exception is not blanket implementation authorization: every slice still requires its own reviewed proof subset and explicit Operator authorization. Live provider authorization remains closed.

RW-3 implementation status: PR [#135](https://github.com/abtn/Watch-Architecture-Rev2/pull/135) was squash-merged to `main` at `850bf0413a24ff97b863c8107de26b974d9119cb`; hosted CI run [#1444](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44330587455) passed on its final documentation-only head. RW-3 implementation was authorized on 2026-11-19. **RW3.1 is formally accepted and merged** by PR [#136](https://github.com/abtn/Watch-Architecture-Rev2/pull/136): tested PR head `b59ecca786bf418456e0e687c3e77d632d1e4118`, squash merge `6260921b451f99ab07756890045175ba9983c3ad`, hosted CI run [#1492](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44705109042) passed, and Programmer-local Windows verification passed on the exact tested head (R6-B focused tests: 60 passed; Ruff; Mypy, 41 source files; full suite: 1,129 passed, 130 existing Alembic `path_separator` deprecation warnings; disposable PostgreSQL migration/current/single-head checks; cleanup, environment restoration, exact HEAD, and clean worktree). The RW3.1 scope is the host-authorized Task creator, immutable request validation/replay, exact Task shape and TeamPolicy pin, and deterministic bounded Thread Context with immutable Snapshot/Event provenance. No migration or schema change was included. The repository still has no production host composition root, so Watch-side grant tests do not prove end-to-end host authentication. **RW3.2 implementation is authorized on 2026-11-20** to validate the exact attempt-bound Context before any provider request, using only deterministic fake providers and recording the Context identity tuple `context_event_id`, `context_snapshot_ref`, and `context_content_hash` in the generation receipt and proposal fingerprint. The separate live-provider authorization gate remains closed; no Cloudflare call is authorized. RW3.3 was subsequently accepted and merged by PR #138; RW3.4 integrated closeout, RW-4–RW-5, R7-C implementation, persistent-database access, and scored newsroom execution remain separately gated. See `docs/testing.md` for exact RW3.1–RW3.3 evidence.

## Separate research-artifact checkpoint — Experiment A canonical fixtures

PR [#133](https://github.com/abtn/Watch-Architecture-Rev2/pull/133) was merged on 2026-11-18 at `77337f8a68454078ab154596228946acdd148fb8`. Its final PR head was `82d5d618174c54d7f9946ebeda3b279b89f851b1`; hosted CI run [#1307](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/44263407392) passed on that exact head. The merged artifact adds the offline canonical-fixture contract: JSON schemas, flat and decision-structured renderers, Representation Invariant #7 multiset-equivalence checks, and fixtures RW3-03, RW3-13, and SP-01. The earlier `51c24c0...` local-verification record is an earlier commit and is not presented as verification of the final PR head.

This is a standalone offline research-artifact contract, not an RW implementation or an experiment run. PR #133's merge does not mean Experiment A has been executed. Keep Experiment A visible as a distinct planned research/evaluation work item; do not treat the fixture contract as execution, silently drop the experiment to preserve the former R8 date, or infer that its exact dependency relationship to RW-4/RW-5 has already been settled. Before assigning execution dates, record its scope, prerequisites, acceptance evidence, and authorization explicitly. No provider/model calls, persistent-database access, or scored RWN-01 runs are authorized by the fixture merge. RW-1 has since been formally accepted within its documented physical schema/ORM/migration boundary.

**R8 sequencing rule (closed 2026-12-25):** R8 is **CLOSED — Conditional GO** without the optional fourth Economics domain. Keep MINIMUM_SCORE_THRESHOLD = 0.650000 frozen pending the gated calibration evidence review. The authorized next sequence is evidence-backed core hardening → full calibration evidence review → Minimal Deployable Host / CLI composition root with grounded Snapshot retrieval and a repeatable ordinary-model Dev / Regression / Hidden-Holdout improvement loop. This does not close RW3.4's PARTIAL rows or F2's external deployment-writer boundary. See the [verified R8 closeout](#r8-closeout-2026-12-25).

## Milestone overview

| Phase | Recorded status | Purpose |
|---|---|---|
| K0 | Complete | Python/uv, PostgreSQL + pgvector, Alembic, tests, Ruff, mypy. |
| K1 | Complete | Smallest proposal → validation → atomic Kernel commit → Event path (`ingest_source`). |
| R0 | Complete | Freeze Revision 2 architecture semantics and boundaries. |
| R1 | Complete | Verify compatibility with the existing Kernel and Task/write-scope model. |
| R2 | Complete | Durable Objective model and lifecycle. |
| R3 | Complete | Deterministic, read-only StateAssessment with provenance. |
| R4 | **Complete** (closed 2026-10-20) | StrategyProposal boundary, multi-Vision/Workstream/Action semantics, deterministic validation and reconstruction. |
| R5 | **Complete — closed 2026-10-24 by explicit operator decision** | Materialize one accepted Strategy as one durable Plan and ordinary Tasks; retain the Task-execution dependency for R6. |
| R6 | **COMPLETE — G0 through R6-G; formally closed 2026-11-04.** | The integrated three-case source→Evaluation→distillation→Operator→Team Experience path passed the ten-proof technical review and received explicit Operator exit approval. PR #35 merged to `main` at `56745b613b5b77a21a514b4e261d3450f90c0df1`; final PR-head CI passed, and exact implementation-head hosted/local verification is recorded below. D10 remains create-only; R7 implementation remains separately gated. |
| R7 | **R7-B B4.4, B5.0–B5.4, and B6 complete; R7-C remains separately gated.** B6 closed on 2026-11-16 after explicit Operator acceptance and merge of PR #124. Its test-only scope and exact-head verification are recorded in `docs/testing.md` and the [B6 closeout record](docs/development/r7-b-b6-legacy-lifecycle-hardening-plan.md). The minimum R7-C capabilities identified by RW-D99 are limited to claim-level TaskKnowledgeReference and KnowledgeUseAssessment; RW-D133 requires their mapping to named RW slices/proofs before any related slice authorization. No R7-C implementation is authorized here. |
| R8 | **CLOSED — Conditional GO (2026-12-25).** The three evaluated domains and native triage calibration are closed; optional Economics was not added. This is not production readiness or conclusive cross-domain generalization. MINIMUM_SCORE_THRESHOLD remains frozen at 0.650000; next: PR #1a core hardening, then gated calibration evidence review, then the Minimal Deployable Host / CLI with grounded Snapshot retrieval and a repeatable ordinary-model improvement loop. See the [verified closeout](#r8-closeout-2026-12-25). |
| R9 | Future | Codified agent-assisted production workflow. |

## K0 — Tooling baseline (complete)

Expected baseline: Python 3.12+, `uv`, PostgreSQL + pgvector, Alembic, pytest, Ruff, and mypy. The executable versions/configuration are in `pyproject.toml`, `uv.lock`, `compose.yaml`, and the migrations.

## K1 — Smallest Kernel commit path (complete)

Proves proposal → deterministic application validation → atomic persistence → Task-attributed Event. The bounded initial path is `ingest_source`; it must preserve immutable content-addressed Snapshots, hash validation, idempotency, and write-scope enforcement. Do not expand the K1 task types while doing later Control work unless an authorized milestone explicitly requires it.

## R0–R3 — Control foundations (recorded complete)

- **R0:** Revision 2 semantics and non-goals established.
- **R1:** preserve existing Task, Kernel, policy, and commit boundaries.
- **R2:** Objective is durable, team-owned, and follows its explicit lifecycle.
- **R3:** StateAssessment is deterministic derived state. Its basis/hash/timestamp and any required immutable payload are preserved when a historical assessment informs a decision. It never mutates world/team memory and is not authoritative.

See the relevant code/tests and the source-control history for the evidence of each completed phase.

## R4 — StrategyProposal boundary (complete — closed 2026-10-20)

### Semantic contract

One accepted StrategyProposal is one coordinated strategic decision for one Objective and one historical StateAssessment basis. It may contain multiple concurrent **Visions → Workstreams → Actions**, with explicit Action-to-Action prerequisites. Prerequisites may cross Vision/Workstream boundaries; reject invalid targets, self-dependencies, and cycles.

- A Vision is a bounded strategic perspective.
- A Workstream groups related Actions for human comprehension; it is not a dependency or execution boundary.
- An Action is intended work, not a Task.
- Acceptance establishes deterministic legality and authorization for later Plan materialization; it does not prove wisdom or effectiveness.
- The exact accepted structure and provenance must be reconstructable from durable Task-attributed Event data without the model transcript.
- Strategy/Vision/Workstream/Action are not thereby required to be separate durable entities.
- Model output cannot mutate TeamPolicy/Team structure, create arbitrary rows, self-authorize tools, bypass Task scope, raise its budget, or commit durable state.

### Recorded implementation and verification evidence

The source PLAN records the redesigned implementation at commit `50e288a` on the R5 worktree, `44` Strategy tests passing, targeted Ruff, `mypy core`, and `git diff --check` passing, and disposable PostgreSQL migrations reaching `0006_immutable_plan_actions`. It also records that the full suite and R5-specific tests were not run. These are **source-recorded results**; the fresh closure verification below supersedes them where it repeats them.

### Closure record — 2026-10-20

- **Live Git state (verified by preflight):** branch `docs/refactor` at `cee2bbf`; the redesigned implementation commit `50e288a` is an ancestor of HEAD; `main` is an ancestor of `docs/refactor` (no divergence).
- **Fresh verification — commands actually run on this state**, against a disposable PostgreSQL database (`watch_r4_gate`; the persistent `watch` database was never used):
  - `uv run pytest tests/test_strategy.py` → `44 passed`.
  - `uv run pytest` (full suite) → `185 passed`. The full suite had not been run for R4 previously; this closes that evidence gap.
  - `uv run ruff check .` → passed.
  - `uv run mypy core` → passed (10 source files).
  - `uv run alembic upgrade head` (disposable DB) → reached `0006_immutable_plan_actions`.
  - `git diff --check` → clean.
- **Operator-reported evidence (recorded distinctly):** on 2026-10-20 the operator stated that all code is correct and the tests passed and that they had checked them personally. This is operator-reported, not agent-rerun.
- **Authority resolution:** ADR-0023 (Control layer) and ADR-0024 (Strategy is not TeamPolicy) moved from `Proposed` to `Accepted` by explicit operator decision dated 2026-10-20, recorded in the ADRs. ADR-0025, ADR-0026, and ADR-0027 remain `Proposed` (R5 scope; not required for R4 closure).
- **Phase boundary:** `docs/refactor` merged into `main` with a merge commit per operator decision, following the repository's `Merge branch '...'` convention. No push was performed.

## R5 — Plan materialization and lifecycle (**complete — closed 2026-10-24**)

R5 was deliberately divided into two required implementation slices. This split changed the delivery sequence, not the overall R5 contract or exit criteria. Both R5-A and R5-B are recorded READY, their correction is integrated into `main`, and the operator's formal R5 closure decision is recorded below.

### Entry gate — recorded 2026-10-20: READY

- R4 formally closed with fresh, agent-run verification evidence. ✓
- Explicit operator R5 authorization recorded 2026-10-20. ✓
- ADR-0027 remains `Proposed`. The operator's R5-A instructions on 2026-10-21 authorize verification and correction of the existing daily Task-start quota behavior against the semantics stated below and in `docs/tasks.md`; this implementation scope does not silently change ADR-0027's formal status.

### Overall R5 contract

- One accepted Strategy for one Objective produces one Plan.
- Preserve the complete accepted Vision/Workstream/Action structure, stable identities, prerequisites, proposal/assessment provenance, budget envelope, and completion/stop conditions as immutable intent.
- Plan creation, its initial ordinary Tasks, and the creation Event commit atomically; partial materialization is not a valid durable state.
- Every intended Action maps to exactly one initial ordinary Task after materialization. A Task may otherwise remain reactive and need no Plan.
- Plan-linked Task prerequisites are enforced in the existing Task admission path; no second runtime or separate scheduler is introduced.
- Plan lifecycle is `active → completed | stopped`; terminal states do not reopen. Stop reasons are `abandoned`, `invalidated`, and `superseded`.
- Progress is derived from durable Task state. Completion requires every intended Action to have exactly one linked Task in `done` status and the declared completion condition to be satisfied by durable records.
- Replanning creates a new Plan rather than silently mutating historical intent. The separate replanning capability remains outside R5-A and R5-B.
- Budget hierarchy: TeamPolicy ceiling → Plan envelope → individual Task budget.
- The creating `create_plan` Task's `policy_version` records the version used to validate creation; do not add a separate Plan policy pin without explicit authority.

### Existing implementation artifacts are not proof of completion

The repository contains `core/plans.py`, Task runtime prerequisite checks, tests, and migrations `0004_plans.py` through `0006_immutable_plan_actions.py`. Their presence alone does not prove every R5 acceptance criterion is satisfied. Derive any schema change from the actual model and current migration head; do not assume an old proposal for a `0007_plans.py` migration still applies.

### R5-A — Reliable Plan Materialization and Recovery (**current slice**)

R5-A validates and makes reliable the accepted-Strategy → Plan → initial ordinary Tasks transition. It does not implement the remaining Plan lifecycle transitions.

Acceptance criteria:

- Materialization preserves the complete accepted Strategy structure, canonical Action definitions and identities, prerequisites, accepted proposal Event/hash, Objective/Team ownership, historical assessment basis/timestamp, budget, and completion condition.
- The Plan, Action mappings, initial Tasks, and required attributable creation Event commit atomically.
- Every accepted Action has exactly one Plan Action mapping and exactly one initial ordinary Task; invalid, missing, duplicate, or contradictory mappings are rejected.
- Same-operation replay is idempotent; conflicting reuse is rejected; concurrent operations cannot produce duplicate or partial materialization.
- Reconstruction after restart reproduces the accepted intent from durable records. Missing, corrupt, incomplete, or inconsistent required records fail clearly; reconstruction must not fabricate, silently repair, or accept invalid authoritative state.
- Plan/Action immutability, provenance, action identity/uniqueness, and rollback behavior are tested.
- Prerequisites are validated against the accepted Strategy and enforced at the existing Task admission boundary without a second scheduler or runtime.
- Daily Team quota accounting, when configured, uses durable `task_started` Events for the Team and UTC calendar-day boundaries. Test retries, the final available unit under concurrency, rejection without partial changes, absent quota, zero quota, invalid configuration, and validation consistency between PlanService and TaskRuntime. A pending Task created during materialization is not a Task start.
- A Task-count quota is not monetary/token-spend accounting; do not claim that daily cost limits are enforced.

Failure-path behavior is a first-class acceptance criterion. In addition to successful cases, tests must check rollback and durable-state integrity when validation, reconstruction, admission, persistence, or a concurrent operation fails.

### R5-A implementation and gate record — 2026-10-21

The agent reported and committed the following fixes on `R5-rebased`. The commit is local and was not pushed as part of the commit task.

- Shared quota parsing was added in `core/policy.py` and adopted by PlanService and TaskRuntime, resolving disagreement for zero and non-integer values and handling malformed policy structure.
- Plan materialization now serializes use of an accepted Strategy Event, rejects already-materialized proposals with a stable category, and handles corrupt prior creation Events through a categorized failure path.
- Regression coverage was added for incomplete/corrupt Plan state, accepted-provenance tampering, conflicting and concurrent materialization, policy rejection reasons, pending Tasks not counting as starts, zero/invalid quota values, UTC-day boundaries, and Team scoping.
- Post-commit focused Strategy/Plan/TaskRuntime tests: **147 passed**. Post-commit full test suite: **222 passed**. Ruff passed, mypy passed across 11 source files, and `git diff --check` was clean.
- Local implementation commit: `71c7b1d7488c7de5e5e40f939283ff35f8abe5d0` (`R5-A: harden Plan materialization and quota policy`). The agent confirmed the intended five code/test paths only, a clean worktree after commit, and no schema migration was required.
- The agent also reported a fresh disposable PostgreSQL migration run reaching `0006_immutable_plan_actions`, with both immutability triggers present. The report does not state that this migration command was rerun after the implementation commit; the full suite and static checks were explicitly rerun after commit.
- The implementation includes failure-oriented regression coverage for incomplete/corrupt state and daily quota edge cases.

**R5-A gate: READY (2026-10-21).** This historical record marks the completed R5-A slice only. At that point, overall R5 remained in progress pending R5-B and the overall exit criteria. ADR-0027 remains `Proposed`; this slice gate does not change its formal status and does not claim any daily monetary/token-cost enforcement.

### R5-B — Plan Lifecycle Behavior (**required after R5-A**)

R5-B implements and verifies the lifecycle contract already required by the overall R5 milestone and the relevant Plan specification/ADR.

Acceptance criteria:

- Legal application-controlled transitions from `active` to `completed` or `stopped` are persisted with the required attributable Events; illegal transitions reject without partial state changes.
- Terminal Plans cannot reopen.
- `stopped_reason` is constrained to `abandoned`, `invalidated`, or `superseded`.
- Completion is allowed only when every intended Action has exactly one linked Task in `done` status and the declared completion condition is satisfied by durable records.
- Plan progress and completion decisions derive from durable Task/Event state rather than model assertions or transient in-memory state.
- Lifecycle state and transition provenance remain consistent and reconstructable after restart; concurrent/conflicting transitions are rejected safely.
- Supersession can stop the old Plan without rewriting its immutable intent. Choosing and materializing a replacement Plan through replanning remains in the later dedicated milestone.

Define tests for each legal transition, illegal transition, terminal-state protection, completion preconditions, stop reasons, stale/concurrent transition, rollback, and restart reconstruction. Do not mark lifecycle behavior complete from model-only or service-only tests that bypass persistence contracts.

### R5-B implementation and gate record — 2026-10-21

The following records the initial R5-B implementation and pre-fix verification report. The original report described the code as uncommitted; that state was superseded by implementation commit `1012aaa`, the lifecycle Event-validation correction, and the 2026-10-24 database-constraint correction recorded below.

- **Implementation.** `PlanService.transition` in `core/plans.py` implements the `transition_plan` Task operation and lifecycle reconstruction validation; `core/models.py` adds the Plan lifecycle columns and constraints; migration `migrations/versions/0007_plan_lifecycle.py` (revision `0007_plan_lifecycle`, revising `0006_immutable_plan_actions`) adds `plans.stopped_reason` and `plans.successor_plan_id`, the check constraints `ck_plans_status`, `ck_plans_stopped_reason`, and `ck_plans_lifecycle_state`, the `fk_plans_successor` self-reference, and replaces the `preserve_plan_intent` trigger with a scoped version that permits only lifecycle-column changes. Action immutability and the R5-A constraints are unchanged, and no historical migration was edited.
- **Operation contract.** A running same-Team `transition_plan` Task with `allowed_writes=["Plan"]`, active Team, matching policy version, and a zero-usage budget; `active → completed` and `active → stopped` only; terminal Plans cannot reopen; stop reasons `abandoned`, `invalidated`, `superseded`; `superseded` requires an already-existing active successor Plan for the same Objective, distinct from itself. Success Events are `plan_completed` and `plan_stopped`; a rejection emits a categorized `plan_transition_rejected` Event. A matching same-Task retry replays the recorded transition; conflicting reuse, stale expected status, and concurrent transitions reject.
- **Completion preconditions.** Every Action has exactly one linked Task, every linked Task is `done`, and each linked Task carries a durable successful ingestion outcome (`signal_ingested` or `fetch_no_change`), so the declared `configured_source_ingested` condition is proven by durable records rather than model assertion.
- **Reconstruction.** `PlanService.reconstruct` validates persisted lifecycle state against its required attributable Event; missing, tampered, or contradictory lifecycle records fail clearly and are never fabricated or silently repaired.
- **Freshly run verification on this checkout.** Focused R5-B tests **32 passed**; focused Strategy/Plan/TaskRuntime tests **147 passed**; full test suite **254 passed** on two disposable PostgreSQL databases (an existing disposable database upgraded `0006 → 0007`, and a freshly installed disposable database); Ruff passed; `mypy core` passed across 11 source files; `git diff --check` was clean.
- **Migration evidence on disposable databases.** Fresh installation reached `0007_plan_lifecycle`; upgrade from the previous head succeeded; a `0007 → 0006 → 0007` round trip restored an identical schema; and a downgrade attempt was refused with a clear error while a non-active Plan existed.

**R5-B gate: READY (2026-10-21).** This records the R5-B slice only.

#### R5-B commit and post-fix verification follow-up — 2026-10-24

- **Commit.** The R5-B implementation, migration, tests, documentation, and `.gitignore` update were committed locally on `R5-rebased` as `1012aaa` (`R5-B: implement and verify Plan lifecycle`). The worktree was clean after the commit; the branch was eight commits ahead of `origin/main` and had not been pushed at the time of verification.
- **Lifecycle Event-validation correction.** The transition path now validates the recorded lifecycle Event before same-Task replay, and reconstruction requires the full expected payload (`operation`, Plan ID, expected/target statuses, stop reason, successor reference, Objective/Team identity, and from/to statuses). Four parameterized tampering cases and one same-Task retry-after-tampering case were added.
- **Post-fix verification.** On the disposable `watch_r5b_fresh` database, `uv run pytest tests/test_plan_lifecycle.py -q` passed (**36 passed**); `uv run pytest tests/test_plans.py tests/test_task_runtime.py tests/test_strategy.py -q` passed (**147 passed**); and `uv run pytest -q` passed (**258 passed**). `uv run ruff check core/plans.py tests/test_plan_lifecycle.py`, `uv run mypy core` (11 source files), and `git diff --check` all passed.
- **Migration qualification.** The post-fix patch changed only `core/plans.py` and `tests/test_plan_lifecycle.py`; migrations were not rerun in this post-fix pass. Fresh-install, previous-head upgrade, downgrade/upgrade round-trip, and downgrade refusal evidence remains the earlier recorded R5-B migration verification above. The persistent `watch` database was not targeted.

#### R5-B database-constraint correction — verified on disposable PostgreSQL (2026-10-24)

A follow-up review found that migration `0007_plan_lifecycle` did not require `successor_plan_id IS NULL` when a stopped Plan's reason was `abandoned` or `invalidated`. Correction commit `95a1e8e` adds migration `0008_plan_lifecycle_state`, mirrors the stricter constraint in `core/models.py`, and adds two parameterized regression cases for those invalid database states.

Programmer-reported verification on the checkout at `c99858f` in `r5b-lifecycle-constraint-fix`:

- `uv run alembic current` before the upgrade reported `0007_plan_lifecycle`.
- `uv run alembic upgrade head` succeeded; `uv run alembic current` then reported `0008_plan_lifecycle_state (head)`.
- `uv run pytest tests/test_plan_lifecycle.py -q` — **38 passed**.
- `uv run pytest tests/test_plans.py tests/test_task_runtime.py tests/test_strategy.py -q` — **147 passed**.
- `uv run pytest -q` — **260 passed**.
- `uv run ruff check .` — passed.
- `uv run mypy core` — passed, 11 source files.
- `git diff --check` — clean.

Both `DATABASE_URL` and `TEST_DATABASE_URL` were set to the disposable `watch_r5b_fresh` database; the persistent `watch` database was not targeted. This pass verifies the existing-database upgrade from `0007` to `0008`. A fresh full-chain migration through `0008` was not rerun for this correction. After synchronizing the documentation commits, the programmer successfully downgraded to `0007_plan_lifecycle` and upgraded back to `0008_plan_lifecycle_state` on the same disposable database; schema equivalence was not separately compared. At the time this verification record was written, review/integration and the operator's formal overall R5 gate were pending. The correction was subsequently integrated into `main` by PR #2, merge commit `435e88f`; the operator later formally closed R5 on 2026-10-24, as recorded below.


#### Task-completion dependency — recorded, not resolved in R5

No component in the current codebase moves a Task to `done`. `docs/architecture.md` §4 assigns the `running → done` transition to the worker/execution path, and the current repository contains no worker runtime, so no Plan-linked Task can reach `done` through the system as it stands. The R5-B completion precondition is therefore verified against durable Task/Event state prepared for the test; that preparation is not itself a delivered capability.

This does not change the R5 exit criteria. `PLAN.md` "Overall R5 exit criteria" require that the R5-B "completion/stopping/supersession rules" pass, and the R5-B acceptance criteria require that completion be **allowed only when** the durable preconditions hold; neither requires R5 to deliver the Task execution path that produces `done`. The end-to-end loop that exercises it is R6 ("ordinary Tasks → existing Task execution/Kernel commit"). The dependency is recorded here and carried forward to the milestone that delivers Task execution. No existing criterion is weakened, and no new requirement is invented in this record.

#### R5 status after R5-B

The R5-A implementation and the R5-B lifecycle implementation, including the `0008_plan_lifecycle_state` database-constraint correction, have passed the recorded focused/full tests and static checks on the corrective branch. The migration upgrade from `0007` to `0008` was verified on disposable PostgreSQL. The correction is integrated into `main` by PR #2, merge commit `435e88f`. The operator formally approved R5 closure on 2026-10-24; the closure record below preserves the verification qualifications and Task-execution dependency. ADR-0027 remains `Proposed`. R6-A was subsequently authorized and is complete (see the R6 section).

#### Formal R5 closure record — 2026-10-24

**Decision:** The operator explicitly approved closing R5, with the Task-execution dependency retained for R6. R5 is CLOSED as of 2026-10-24. This is a milestone-gate decision, not acceptance of ADR-0027 or authorization to start R6.

**Exit-gate basis:**

- R5-A is recorded READY for Plan materialization, reconstruction, integrity, prerequisite admission, quota, atomicity, idempotency, concurrency, immutability, and provenance.
- R5-B is recorded READY for Plan lifecycle transitions, terminal-state protection, durable completion preconditions, stop/supersession rules, Event validation, reconstruction, concurrency, and rollback behavior. The database constraint correction was integrated through PR #2 (merge `435e88f`); the preceding R5 status-alignment documentation was integrated through PR #3 (merge `9ba1072`).
- Programmer-reported verification on disposable PostgreSQL: 38 lifecycle tests, 147 focused R5-A/Strategy regression tests, and 260 full-suite tests passed; `ruff check .`, `mypy core` (11 source files), and `git diff --check` passed. This record preserves those results as reported; they were not independently rerun during closure documentation.
- Migration qualification: upgrading an existing disposable database from `0007_plan_lifecycle` to `0008_plan_lifecycle_state` and the later `0008 → 0007 → 0008` round trip were reported successful. A fresh full-chain installation through `0008` was not rerun, and schema equivalence after the downgrade/upgrade round trip was not separately compared.

**Task-execution dependency retained for R6:** The current repository has no worker/execution path that transitions a Task to `done`; R5-B completion tests therefore use durable Task/Event state prepared for the test. R5 verified that Plan completion is allowed only when its required durable preconditions hold. Delivering the end-to-end Task execution path remains R6 work and is not claimed as completed by R5.

**Decision boundaries:** ADR-0027 remains `Proposed`. R5 closure does not itself authorize R6; a separate operator authorization and R6 entry-gate review are required.


### Daily quota semantics and authority

The quota setting is `TeamPolicy.rules["budgets"]["max_tasks_per_day"]`. It is distinct from `StrategyProposal.constraints.max_tasks`, which bounds Actions within a Strategy. When configured, the daily quota counts successful starts from durable `task_started` Events associated with the Team, including successful retries, over the UTC calendar day. Rejected starts count zero; absence preserves unlimited behavior; zero permits no starts that UTC day; configured values must be non-negative integers, with booleans and non-integer types rejected. Quota check, Task transition, attempt increment, and Event must be transactionally consistent and concurrency-safe.

ADR-0027 remains `Proposed` in the decision index. The R5-A implementation/test task must not change that status implicitly, claim that the ADR has been formally accepted, or broaden task-count accounting into spend accounting.

### Overall R5 exit criteria

- R5-A materialization, reconstruction, integrity, prerequisite admission, quota, atomicity, idempotency, concurrency, immutability, and provenance criteria pass.
- R5-B lifecycle transitions, completion/stopping/supersession rules, and durable reconstruction criteria pass.
- Task dependencies do not create a new scheduler or mutate Task states behind the runtime.
- Required focused and full verification is freshly run; migration/integration evidence uses a disposable PostgreSQL database.
- All checks and the formal phase exit gate are recorded honestly.

## R6 — Knowledge-grounded execution and experience distillation

**Status and authority:** R6-G0 and R6-A through R6-E are complete. R6-F Checkpoints 1–4 are complete and merged. PR #33 merged on 2026-11-03 at `de1af38d67a7e79d71110bdda7155244717fbf73`; local C3+C4 verification passed on the exact merged tree against a disposable PostgreSQL database, with one `0013_team_experience_projection` head, 118 focused tests, Ruff, Mypy (27 source files), 594 full-suite tests and diff check. Hosted CI run [41613573334](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41613573334) passed fresh migrations, Ruff, Mypy and 594 tests. D10 and D7 are resolved; D7 implementation resides in C4. R6-G was completed and formally closed on 2026-11-04 after explicit Operator approval and merge of PR #35.

**R6-A implementation record.** The operator authorized R6-A implementation. Four checkpoints were delivered on branch `r6a-step1-schema-outcome` and merged to `main` by PR #12 (merge commit `ebbc48d`, 2026-10-28): Step 1 schema at `42257ad` (migration `0009_task_lifecycle_outcome` — Task `created_at`, nullable `completed_at`, `max_attempts` with a backfill from the earliest `task_started` Event, `uq_tasks_id_team`, and the `outcomes` table with its eight named constraints — the matching `Outcome` ORM mapping, explicit `max_attempts=3` pinning in `PlanService._create`, and focused schema tests); Checkpoint 2A terminal finalization at `c3e9428` (atomic terminal `task_execution` Outcome persistence with observation Snapshot, terminal Task status, and terminal Events in one transaction, plus replay/idempotency and conflict handling); Checkpoint 2B retry scheduling and attempt exhaustion at `e05a8a4` (retryable failure returns the Task to `pending` with `task_attempt_failed`/`task_retry_scheduled`, exhausted admission is rejected with `task_attempts_exhausted`, and duplicate/corrupt retry reports are rejected); and Checkpoint 2C interrupted-task recovery at `da47694` in `TaskRuntime.recover_interrupted()` (read-only discovery, Task-row-lock recheck, retry through the existing durable disposition, exhausted recovery through the single terminal finalizer with a deterministic observation, and safe handling of races, missing current-attempt evidence, and corruption), with focused tests in `tests/test_task_lifecycle_recovery.py`. Automated CI is committed at `bda8d55` and passed on the merged head `ffe8e76`. R6-A's exit criteria in [the R6 entry gate](docs/development/historical-r6-entry-gate.md) are satisfied: legal transitions only, Task state and Events agree, terminal finalization cannot commit without its required Outcome, and retries and crashes do not double-commit or leave partial lifecycle changes.

**R6-B implementation record.** `core/dispatcher.py` and `core/source_fetch.py` form the bounded configured-source path: startup interrupted-task recovery, durable source resolution from a Plan Action, restricted fetch, `IngestionService` commit, and lifecycle reporting through `TaskRuntime`. Durable source identity is authorized by `TeamPolicy.rules["sources"]`; the path deliberately does not add a second runtime or general-purpose scheduler.

**R6-C implementation record.** `core/execution_assessment.py` rebuilds a deterministic read-only execution assessment from Plan intent, Tasks, attempts, Events, terminal Outcomes, and Snapshot/Signal evidence. It validates outcome-to-event consistency and hashes the canonical derived result. It does not persist an Evaluation or write lifecycle records. RAG Context, persistent Evaluation/KnowledgeItem, and experience-distillation/index-publication paths remain later work.

**Revised target:** deliver the first small end-to-end knowledge cycle: retrieve scoped, source-traceable knowledge through RAG; assemble a bounded task Context; propose and validate Strategy; materialize immutable Plan and ordinary Tasks; execute one bounded configured-source Task; persist durable evidence and Outcome; reassess; distill an evidence-linked abstraction from experience; commit it through the authorized learning path; index the accepted canonical version; then retrieve it for a later task.

The logical knowledge layers are: **Domain Knowledge Core** (what the team knows about the subject), **Team Experience Core** (what it has learned from doing the work), and a derived **Task Context** (what matters for one job). RAG indexes are regenerable projections, not authority. A vector match does not establish truth; current canonical records, source provenance, access control, status, uncertainty, and the existing application/Kernel validation gates remain authoritative. The layers may share physical retrieval infrastructure, but their scope and semantics must remain distinguishable.

**R6-G closeout:** the integrated Objective/assessment → RAG Context → validated Strategy → immutable Plan/Tasks → three bounded source cases → terminal Outcomes → deterministic reassessment → recorded rule Evaluations → mixed-case ExperienceDistiller proposal → explicit Operator decision → canonical KnowledgeItem → Team Experience projection → later-Task retrieval path is implemented and merged by PR #35. Its ten acceptance proofs passed technical review; the Operator approved the R6 exit gate on 2026-11-04. Preserve one TaskRuntime, the narrow configured-source TaskDispatcher, D10 create-only scope, and all existing validation, provenance, write-scope, policy, budget and canonical-authority boundaries.
### R6-G implementation, verification and closure record — 2026-11-04

**D9 RESOLVED by explicit Operator decision:** the first R6-G integrated slice uses the deterministic ruleset `watch.r6g.ingest-source-rules`, revision `1`, for configured-source `ingest_source` terminal Outcomes only. No human or model-generated Evaluation producer is included. The Operator separately authorized the bounded implementation and approved the R6-G exit gate after the ten-proof technical review; PR #35 merged on 2026-11-04 at `56745b613b5b77a21a514b4e261d3450f90c0df1`.

**Step 1 — evaluator source selected and bounded.** The initial ruleset is `watch.r6g.ingest-source-rules`, revision `1`, for `ingest_source` Task Outcomes only. It verifies immutable terminal Outcome/Task Events and their linked canonical Signal/Snapshot records. `success_signal_created` and `success_no_change` classify as `worked` only when every required identity, status, event, and hash predicate agrees; `terminal_failure` classifies as `failed` only when the terminal failure record is internally consistent. Inconsistent, stale, cross-Team, corrupt, or unsupported evidence fails closed and creates no Evaluation. The conclusion describes ingestion execution-contract conformance, not source truth, causal impact, or Objective achievement. The ruleset emits no `mixed` conclusion in revision 1; unsupported cases are not forced into `inconclusive`. The existing `EvaluationService` remains the proposal/provenance/disposition boundary; the rule evaluator cannot record its own status or commit knowledge.

**Step 2 — integrated fixture and service interaction implemented.** The implementation follows `docs/development/historical-r6g-integrated-fixture-design.md`: one Team/Objective, baseline Domain Knowledge, real hybrid Context retrieval, fake StrategyProposer, immutable Plan and three Plan-materialized ingestion cases (new Signal, legitimate no-change, terminal failure), D9 evaluator Tasks, read-only ExecutionAssessment, ExperienceDistiller, Operator rejection/acceptance, Team Experience indexing and later-Task retrieval. Source terminalization creates the evaluator Task and request Event atomically; TaskRuntime recovers committed Evaluations; v2 evidence packs preserve terminal failure as contrary evidence while leaving canonical EvidenceLink stance unchanged. Each persisted case has an explicit schema marker; legacy unmarked R6-F v1 evidence is reconstructed using the original v1 representation. The design's one-runtime and narrow-dispatcher boundaries remain unchanged.

**Step 3 — acceptance tests, exact-head verification and ten-proof review complete; Operator exit approved; PR #35 merged.** The branch contains `tests/test_rule_evaluator.py`, `tests/test_evaluation_tasks.py`, `tests/test_r6g_distillation.py`, `tests/test_r6g_vertical_slice.py`, and extensions to Strategy, Plan and ExperienceDistiller suites. Coverage includes deterministic D9 mappings, atomic evaluator enqueue and committed-Evaluation recovery, failed-case contrary evidence, historical v1 reconstruction, typed Strategy/Plan Task completion and the integrated path to later-Task Team Experience retrieval. `docs/testing.md` retains the ten-criterion acceptance checklist. Hosted CI passed on exact implementation head `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3` (run [41782439302](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41782439302)): fresh PostgreSQL migration/head validation, Ruff, Mypy, and 614 tests in 44.93s. Programmer-local disposable-PostgreSQL verification on that same exact head also passed; full details are recorded below. The technical ten-proof review supports all ten criteria with no blocking gap; the Operator explicitly approved the exit gate on 2026-11-04 and PR #35 merged.



**Programmer-local verification — 2026-11-04 (operator-reported on the exact implementation head).** On branch `r6g-implementation-20261103`, commit `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`, the working tree was clean before and after verification.

- Environment: Python 3.12.12; `uv sync --locked` passed.
- Disposable PostgreSQL: container `watch-r6g-local-20261104-b`, image `pgvector/pgvector:pg16`, database `watch_r6g_check`, host binding `127.0.0.1:55466`. The database was confirmed fresh before migration (`0` user tables; no `alembic_version`). Both `DATABASE_URL` and `TEST_DATABASE_URL` targeted this database during the run and were restored afterwards. The container and its anonymous volume were removed after success; the persistent `watch` database was not targeted.
- `uv run alembic upgrade head` passed. `uv run alembic heads` and `uv run alembic current` both reported the single revision `0013_team_experience_projection (head)`.
- Focused R6-G suite (rule evaluator, evaluator Tasks, R6-G distillation/vertical slice, ExperienceDistiller, StrategyProposer and Plans): **134 passed in 32.23s**.
- `uv run ruff check core tests migrations` passed.
- `uv run mypy core` passed (29 source files).
- `uv run pytest -q` (full suite): **614 passed in 74.48s**.
- `git diff --check` passed; disposable container cleanup succeeded; final `git status --short --branch` was clean and `HEAD` remained `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`.

This is operator-reported local evidence, recorded distinctly from hosted CI. It verifies implementation commit `2a55acfeadaf37e23b9f2cffd8819b7b460ba6b3`, which is the source-code tree merged by PR #35; subsequent commits on that PR were documentation-only. The ten-proof technical review and explicit Operator exit approval are recorded in `docs/testing.md`.

**Gate disposition: CLOSED — 2026-11-04.** The ten-proof technical review found no blocking gap; the Operator explicitly approved the R6-G exit gate, and PR #35 merged to `main` at `56745b613b5b77a21a514b4e261d3450f90c0df1`. Final PR-head CI, exact implementation-head CI and operator-local disposable-PostgreSQL results are recorded above. Preserve one TaskRuntime, the narrow configured-source TaskDispatcher, R6-F create-only D10 scope, no production R6-F provider, and all canonical evidence, write-scope and security checks.

**R6-D local verification record (2026-10-29/30):** The first 2026-10-29 local smoke passed functionally but targeted the persistent Compose `watch` database on host port `5432`; it is retained as historical evidence only and is not the disposable-database result. On 2026-10-30, the operator reran the integration against the dedicated container `watch-r6d-embedding-smoke-pg`, bound to `127.0.0.1:55450`, database `watch_embedding_smoke`. Both `DATABASE_URL` and `TEST_DATABASE_URL` pointed to that exact target. `uv run alembic upgrade head` succeeded and `uv run alembic current` reported `0010_knowledge_chunk_projection (head)`. The embedding integration smoke test reported PASS for provider `openai_compatible`, model `text-embedding-bge-m3`, revision `metadata-sha256:e8ffcf172118d67251eccbf45916e407b7e0537deef08f70bbd62e86518e9c69`, 1,024 dimensions, projection indexing, repeat-indexing idempotency, and authorized hybrid retrieval. The same test was repeated with `WATCH_EMBEDDING_REVISION` explicitly set to that exact value and passed again. **Disposable database verification: PASSED. Embedding integration smoke test: PASSED.** The value is the API metadata fingerprint observed during qualification; it is not proof of the model-file or quantized-weight bytes. The operator must change the explicit pin when model weights, quantization, normalization, or preprocessing changes.
### R6-E implementation and verification record — 2026-11-01

R6-E was delivered on `r6e-cloudflare-llama31-provider` in three separately verified checkpoints. The selected generation provider is Cloudflare Workers AI with `@cf/meta/llama-3.1-8b-instruct-fp8` (ADR-0031).

- **Step 1 — Context assembly:** operator-local disposable PostgreSQL verification at `0010_knowledge_chunk_projection`; 12 focused Context assembly tests passed and the full suite passed. The immutable Context Snapshot and Task-attributed manifest/Event are implemented.
- **Step 2 — StrategyProposer:** 30 focused Context/StateAssessment/StrategyProposer tests passed; the full suite passed (**501 passed**). Hosted CI run [41202063715](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41202063715) passed. Provider output remains an untrusted proposal and acceptance stays within `StrategyService`.
- **Step 3 — Task cost accounting:** operator-local disposable PostgreSQL reached `0011_task_generation_cost` with exactly one Alembic head. The focused generation/cost/proposer/assessment suite passed (**43 passed**); Ruff, mypy, the full test suite, and `git diff --check` passed. The disposable PostgreSQL container was stopped and the prior `DATABASE_URL` / `TEST_DATABASE_URL` values were restored.
- **Hosted CI on implementation head `936e4794`:** [run 41279796198](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41279796198) passed fresh migrations, single-head verification, Ruff, mypy, and the full suite (**515 passed in 24.95s**).

**Merge boundary:** PR #28 merged on 2026-11-01, and R6-E is formally closed. R6-F Checkpoints 1–4 are integrated; C3 and C4 merge/verification details are recorded in the current R6 status above. R6-G was separately authorized, verified, approved and merged by PR #35 on 2026-11-04; the C4 merge alone did not confer that authorization.

**Traversal after G0 (design gate completed 2026-10-25):** R6-A Task lifecycle and recovery, including atomic terminal `task_execution` Outcome persistence; R6-B one bounded configured-source worker; R6-C Outcome-backed deterministic read-only reassessment; R6-D minimal RAG-backed Knowledge Cores and safe, traceable retrieval; R6-E bounded Context assembly, StrategyProposer, and Task generation cost accounting (**implementation and verification complete; PR #28 merged and R6-E closed**); R6-F first experience-distillation path through the authorized learning path; R6-G integrated vertical slice, full verification, and explicit exit gate. Each slice has its own narrow scope, tests, and predecessor gate. The terminal Outcome is written atomically with terminal Task finalization in R6-A, and R6-C consumes those already-durable Outcomes; [ADR-0030](docs/decisions/ADR-0030-r6-bounded-execution-source-safety-outcome.md) §5 fixes this sequencing boundary without changing the accepted Outcome contract. Exact decisions and acceptance conditions are listed in [the R6 entry gate](docs/development/historical-r6-entry-gate.md).

**G0 design decisions are recorded** in ADR-0025, ADR-0026, ADR-0028, ADR-0029, ADR-0030 and the [R6 entry gate](docs/development/historical-r6-entry-gate.md). ADR-0027 remains Proposed. All G0 exit criteria are satisfied and R6-G0 is COMPLETE. The operator selected local BAAI/BGE-M3 through LM Studio's OpenAI-compatible embeddings API for R6-D on 2026-10-29; ADR-0028 records the API contract, model/revision fingerprint, readiness policy, and rebuild requirement. The generation provider/model was subsequently selected for R6-E and recorded in ADR-0031; R6-E implementation and verification are complete, and PR #28 merged on 2026-11-01.

### R6-G0 local preflight record — 2026-10-25

This is the evidence-based operational prerequisite required before R6-G0 could be declared complete. It records a documentation-only closeout: no application code, tests, migrations, schema, Docker volumes, or persistent database contents were changed, and no commit, push, merge, reset, or branch deletion was performed.

**Verified local Git state:**

- Branch: `R5-rebased`; HEAD: `f9207156533b6944d320a6adfff42963f7e1e17c`.
- HEAD is identical to `origin/main` (`f920715`); no divergence and no local-only commits (`git rev-list --left-right --count origin/main...HEAD` → `0 0`).
- The preflight checks were completed while the working tree was clean. The closeout itself introduces six intentional, unstaged documentation modifications (`PLAN.md`, `docs/development/historical-r6-entry-gate.md`, `docs/development/historical-r6-g0-decision-proposals.md`, `CHANGE_MAP.md`, `CONTEXT.md`, `docs/control-model.md`). The working tree is therefore **not** clean at the end of this closeout; nothing is staged, committed, or pushed.

**Migrations (source-only inspection; no database commands were run during this closeout):**

- Source migration chain is a single lineage ending at `0008_plan_lifecycle_state`, preceded by `0001` → `0007` in order.
- The recorded preflight ran `uv run alembic upgrade head`, `uv run alembic current`, and `uv run alembic heads` against the isolated disposable database `watch_r6_preflight`, reporting `0008_plan_lifecycle_state (head)` and exactly one head.

**Recorded preflight verification results (not rerun during this documentation-only closeout):**

- `DATABASE_URL` and `TEST_DATABASE_URL` were verified to target `watch_r6_preflight` on `127.0.0.1:55448`; the persistent `watch` database was never targeted.
- `uv run pytest` → **260 passed** in 25.88 seconds.
- `uv run ruff check core tests migrations` → passed.
- `uv run mypy core` → passed, 11 source files.
- `git diff --check` → clean.

**G0 exit criteria disposition:** every item in the §6 checklist of the [R6 entry gate](docs/development/historical-r6-entry-gate.md) is satisfied — the design-decision items are recorded in the accepted ADRs, and the previously unchecked operational item (verified local branch, HEAD, merge status, worktree, migrations, and disposable PostgreSQL database) is satisfied by this record. **R6-G0 status: COMPLETE.**

**Boundary retained:** this closeout records the G0 gate only; it did not start R6-A, accept ADR-0027, or weaken any R5 constraint. At the time of this G0 closeout, provider selection was pending. Those provider prerequisites were subsequently satisfied: R6-D's embedding choice is recorded in ADR-0028, and R6-E's generation provider/model choice is recorded in ADR-0031. R6-A was authorized separately afterwards and is implemented end to end; R6-E was separately authorized, implemented, and verified, with formal phase closeout pending PR #28 merge.

## R7 — Knowledge quality evaluation and lifecycle

### R7-0 — Architecture and entry gate

R7-0 is complete. ADR-0032 was accepted on 2026-11-04 and its INV-12 amendment is active in docs/invariants.md.

### R7-A — Evidence lineage and knowledge-quality assessment — COMPLETE

PR [#39](https://github.com/abtn/Watch-Architecture-Rev2/pull/39) merged on 2026-11-04 at 75122a7b34c15e2445b81a2a719020667b55bf06. Tested PR head 47ffa532dacbc10b146ac7b0768302761a2a0b1b has the same tree as the merge commit. It adds deterministic related/independent/unknown lineage classification, immutable KnowledgeQualityAssessment and migration 0014, the narrow assess_knowledge_quality Task, and the assessment guard for accepted KnowledgeItem creates.

**Verification:** hosted exact-head CI [41844600681](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/41844600681) passed. Operator-local verification on the same tree passed fresh disposable-PostgreSQL migration to the single 0014_knowledge_quality head, Ruff, Mypy (31 source files), and 631 tests in 79.22s. The committed runner restored both database environment variables and removed its temporary container. Full evidence is in docs/testing.md. No production evaluator provider was selected.

### R7-B — Canonical KnowledgeItem lifecycle — B0–B3 complete; B4.1–B4.3 merged; B4.4 formally closed

**Status:** B0 was merged by PR #41 on 2026-11-05 at `64d5fb19be541d80b3cb8941ce3359d4b69565c1`. B1 was separately authorized on 2026-11-05, accepted on 2026-11-06, and merged by PR [#43](https://github.com/abtn/Watch-Architecture-Rev2/pull/43) on 2026-11-06 at `d1a8b88fd930207142304fc9b0b7274de5de4992`. The migration rejects create roots unless `version = 1`, `status = active`, and JSON `last_validated_at = null`; live history validation rejects reciprocal predecessor links unless the predecessor is `retired`. Operator-local verification passed at code head `ca498ecd43207e72082332c803a74eb30173d41c` with disposable PostgreSQL migration to `0015_r7b_history`, 33 focused migration tests, Ruff, Mypy (32 files), and 690 full-suite tests. Final PR-head hosted CI [run 42246346103](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/42246346103) passed on `a7c6d4a7de5529ea9fb4faff5c9ab17bbbc51fd8`: fresh PostgreSQL migration/single-head checks, Ruff, Mypy (32 files), 690 tests, and cleanup. Full evidence is in `docs/testing.md`.

**Historical checkpoint (2026-11-10):** B3.5 had just merged through PR #66 at `a6cc81c2aef47d659252b89421e27b08735d944b`; at that point B3.6–B3.9 were still separately gated. Those gates were subsequently completed, and B3 was formally closed on 2026-11-10 as recorded in the current status summary and B3 closeout record.



**Accepted B0 decisions:**
- Confidence participates in semantic content identity. A confidence-only revise changes content hash/version and clears `last_validated_at`; revalidation preserves confidence, version, and hash.
- Verified re-examination of existing canonical evidence may qualify only while temporally relevant and source-valid. Time-sensitive/current-condition claims, expired/changed sources, or material newer/contradictory evidence require new observations.
- The trusted host-supplied Operator issuer/subject remains in the immutable approval-request fingerprint and decision record; the R7 fingerprint binds the complete target/evidence/assessment/policy/successor contract.
- Snapshot separator: `watch.r7b.knowledge-item-state.v1`. Content separator: `watch.r7b.knowledge-content.v2`.
- D5 candidate guards, abandonment/replacement rules, all edge cases, fresh supersession from a `needs_review` predecessor under operation-specific guards, reciprocal publication gating, and Team-scoped graph locking are accepted.

Snapshot-first history reconstruction is conditionally accepted, subject to B1 proof from immutable snapshots, the validated current pointer, and the D7 overlay. If proof fails, stop and seek a separate Operator decision on the smallest append-only history record.

**B0 — Design freeze (documentation only):** complete cross-document integration, cross-reference and authority checks, and the documentation-only PR. No source, schema, migration, test, runtime, provider, active Task-scope or Task-registration changes.

**B1 — Schema and reconstruction proof:** add/backfill the current LearningChange pointer and both supersession links; update both LearningChange operation/target constraints; roll out create-pointer writes atomically; add the legacy snapshot decoder and D7-overlay-aware history validator. Stop if reconstruction cannot be proven; propose the smallest append-only history record rather than adding one unilaterally.

**B2 — Hash and canonicality consumers:** introduce the versioned content-hash scheme and controlled stale/republish transition; update canonicality checks, projections and Context manifest v3 while preserving v1/v2 replay; exercise only the create operation.

**B3 — Assessments:** implement immutable KnowledgeRevalidationAssessment and KnowledgeLifecycleAssessment with narrow assessment Tasks. No production evaluator provider or model scoring for lifecycle assessments.

**B4 — Revise/revalidate:** extend the single LearningChange/trusted Operator/TaskRuntime commit path with exact pointer/version compare-and-set, status-preserving revise, and evidence-bound revalidation.

**B5 — Supersede/retire/candidate creation:** implement create-with-supersedes_item_id, the D7-aware reciprocal publication gate, abandoned-candidate rules and Team-scoped graph lock. The predecessor and candidate must never both be exposed.

**B6 — Legacy lifecycle hardening:** see the active [B6 delivery plan](docs/development/r7-b-b6-legacy-lifecycle-hardening-plan.md). Its scope is not predefined; derive acceptance criteria from the read-only audit.

**Historical note:** the preceding G1–G6 and B4.4 records describe the November 13 closeout sequence. B4.4 is formally closed. B5.4 is also complete and closed by PR #122. Current R7 status and the next B6 action are stated at the top of this file; do not use older narrative snapshots as current status.

### R7-C — Retrieval quality and downstream-use evaluation — NOT AUTHORIZED

R7-C remains separately gated: retrieval benchmark, label provenance/small-n reporting, application-written per-claim TaskKnowledgeReference, typed KnowledgeUseAssessment, and later-Task outcome evaluation without causal overclaiming. No R7-C implementation is authorized by R7-A completion or R7-B planning.

## R8 — Multi-Domain Evaluation & Triage Calibration — CLOSED — Conditional GO (2026-12-25)

R8 is **CLOSED — Conditional GO (2026-12-25)** following the verified native triage calibration and Biology, Computer Science, and History evaluations. The optional fourth Economics domain was not added. This closes the R8 evaluation milestone only; it does not establish production readiness, universal correctness, or conclusive cross-domain generalization. The verified evidence, preserved caveats, and authorized next engineering sequence are recorded in the [R8 closeout section](#r8-closeout-2026-12-25).

## R9 — Agent-assisted production workflow (future)

Codify bounded task packets, test-first changes, architecture reviews, verification evidence, and human approval boundaries.

## Deferred cross-cutting work (not part of R5-A or R5-B)

### Execution security and complete spend accounting

Before expanding beyond tightly bounded workers, define and enforce each worker's allowed filesystem, network, and tool surface; keep secrets out of worker contexts; and isolate execution. Before claiming monetary or token-cost limits, account for all relevant model and tool spend, including failed calls and retries, and test the completeness of that accounting. The current bounded ingestion capability with zero tools and zero cost does not require a general cost-accounting framework or recursive harness.

### Broader experience library beyond the initial R6 slice

The first bounded Domain Knowledge Core, Team Experience Core, and controlled distillation/retrieval loop are now part of the proposed R6 target. A broad, multi-domain experience library and more advanced transfer learning remain later work. Retain abstractions only with an identified situation, supporting evidence, applicability boundaries, known limitations, counterexamples where available, and a reason they may transfer. Do not store arbitrary reflections as durable knowledge or implement recursive self-improvement inside the Kernel or Plan materialization layer.

## Change rule

Update this file whenever milestone status or its gate changes. Other documents should link here instead of duplicating a separate current-status table. Changes to the architecture contract require the applicable spec/ADR and `CHANGE_MAP.md` updates as well.

### RW-3 Checkpoint 4 — approved

Checkpoint 4 deterministic request/proposal identity decisions are approved and recorded across the six planning documents. The request uses Team-scoped fixed-namespace UUIDv5 identity and the R6-F conflict-safe Task/Event creation pattern; request fingerprints are versioned and domain-separated, persist only an idempotency-key hash, and bind canonical requester, Thread, and pinned policy. Replay preserves the original policy pin after policy advancement and fails closed on evidence mismatch. Proposal-set identity remains separate and binds the exact typed proposal set to its Task attempt, receipt, and charge.

This is a planning decision only. PR #135 was squash-merged to `main` at `850bf0413a24ff97b863c8107de26b974d9119cb` after hosted CI run #1444 passed. The sixth independent review's creator-authority finding and the seventh review's P2 stale-status finding were resolved in the merged documentation. The separate RW-3 implementation authorization was granted on 2026-11-19; it does not authorize live provider calls.

### RW-3 Checkpoint 5 — cross-document reconciliation

The six in-scope planning documents have been reconciled after approval of Checkpoints 1–4. The authority split is explicit: the RW-3 design plan owns detailed protocol, identity, replay, generation, commit, and recovery semantics; the implementation plan owns slice sequencing and proof obligations; docs/tasks.md owns the Task envelope, write scope, and budget; docs/architecture.md summarizes the architectural boundary; this file alone owns current milestone status and authorization; CHANGE_MAP.md maps the active sources.

The reconciled Checkpoint 4 contract is Team-scoped fixed-namespace UUIDv5 identity; R6-F conflict-safe Task/Event creation; versioned canonical request fingerprint with canonical requester and hashed-key-only persistence; same-Team/key conflict for a different Thread or requester; a separate identity scope for the same UUID in another Team; replay against the original Task-pinned policy despite policy advancement; and a distinct attempt/receipt/charge-bound proposal-set fingerprint. The request and proposal-set fingerprints must never be conflated.

Checkpoint 5 was a documentation-only reconciliation and did not itself authorize implementation. PR #135 was squash-merged after its final hosted CI passed. On 2026-11-19, the Operator separately authorized RW-3 implementation beginning with RW3.1 only. The current implementation branch and verification state are recorded in the Current gate above. A separate explicit provider-authorization decision remains required before any live provider call.


## R8-S2 missing-capability decision (2026-12-02)

The Operator accepted the R8-S2 disposition: **no capability expansion** for the R8-S1 technical-operability objective. Retain exactly CG-01 + C-01 in the disposable isolated environment. The assessment found no demonstrated missing capability that blocks the selected claims. Excluded capabilities remain deferred or separately gated; their omission is not a claim that they are implemented or generally unnecessary. Any future claim that depends on an excluded capability must return for a specific scope decision before implementation or execution.

At the time of the R8-S2 decision, this was a planning/documentation decision only; it authorized no scenario invocation, Run ID allocation, evidence creation, environment provisioning/mutation, implementation, production/persistent database operation, live provider, campaign expansion, or R8-ready transition. Criterion 1 remained PARTIAL at that time. The separate bounded state-transition authorization was subsequently granted in R8-S5; all other exclusions remain.

## Post-DESI Hardening, F1, and R8 Diagnostics — verified closeout (2026-12-24)

**Verified baseline:** main at c81390d7225fedd8af447eb538239cb051d610d6; Alembic has the single head 0029_f1_runtime_lock_helpers. The recorded engineering and live-stack results below are bounded to this baseline.

### DESI DR2 1-Week Pilot — CLOSED (GO; n=1 caveat retained)

- Blinded Pilot v2 used Qwen4-35B-A3B. Condition C (Watch + Playbook) ranked first in both independent grading passes.
- Supervisor grading: A = 13/16, B = 14/16, C = 15/16. ChatGPT second-pass grading: A = 13/16, B = 12/16, C = 14/16.
- Disposition: **GO for the bounded pilot outcome**. This is one pilot (n=1), not evidence of population-level generalization; retain the sample-size and external-validity caveats.
- The pilot exposed confidence-polarity and live-worker gaps. Those gaps are addressed by the hardening milestones below; this closeout does not erase the original blinded scores or limitations.

### Post-DESI hardening and runtime foundation

- **PR [#314](https://github.com/abtn/Watch-Architecture-Rev2/pull/314) — P0 confidence polarity (84567704):** confidence_change polarity is enforced in core/world_memory.py: supporting evidence cannot lower confidence and challenging evidence cannot raise it. This is polarity-only; there is no step cap and no migration.
- **PR [#315](https://github.com/abtn/Watch-Architecture-Rev2/pull/315) — P1a live update-thread provider/resolver (fab914e9):** adds OpenAICompatibleGenerationConfig / Provider, explicit AuthorizedUpdateThreadRateCard, explicit Proposal JSON-schema SYSTEM_PROMPT, and a deterministic Python Unicode character-offset span resolver (1–4,000 characters, with optional unquoted links). Live update_thread budgets are bounded by max_cost_usd <= 1.0 and deadline_seconds <= 300.
- **PR [#316](https://github.com/abtn/Watch-Architecture-Rev2/pull/316) — P1b context assembly (385a3327):** adds UpdateThreadContextAssembler v2 (rw3-update-thread-context-v2): a bounded recency EvidenceLink window (up to 32 links / 16k characters), chronological confidence_changes, prefix-truncated incoming_signals, optional canonically validated Team Experience Playbook retrieval, live request signal_id / budget wiring, and byte-exact v1 replay preservation.
- **PR [#317](https://github.com/abtn/Watch-Architecture-Rev2/pull/317) — F1 least-privilege runtime lock helpers (7bc4a4a4):** adds seven fixed watch_owner-owned SECURITY DEFINER row-lock helpers in watch_runtime_locks, the watch_runtime_lock_helpers session hook, and explicit opt-in scripts/provision_runtime_dml.py. Provisioning grants exact column-level DML, zero UPDATE on 19 immutable tables, and DELETE only on knowledge_chunks / team_experience_chunks; default watch_runtime SELECT-only behavior remains preserved for existing role tests. Real-login positive and negative privilege proofs are in tests/test_f1_runtime_least_privilege.py.
- **PR [#318](https://github.com/abtn/Watch-Architecture-Rev2/pull/318) — R8 Diagnostics & Resilience (c81390d7):** adds content-free update_thread_output_rejected diagnostic Events and UpdateThreadWorkerError.diagnostic; fails fast on more than eight proposals before snapshot reads; clarifies the SYSTEM_PROMPT; and changes the persistent-database guard in provision_runtime_dml.py to use .casefold().
- **PR #318 post-merge CI:** run [#51542125809](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/51542125809) passed on the verified main baseline: 2041 passed, 1 skipped, 189 warnings; Ruff reported All checks passed!; Mypy reported Success: no issues found in 56 source files.

### Full live-stack proof under the real watch_runtime identity

- Verified on c81390d7 using disposable PostgreSQL 16.16, AvalAI qwen4-35b-a3b, and LM Studio text-embedding-bge-m3; zero core/ edits were required.
- All six negative privilege proofs were denied (6/6), establishing the tested least-privilege rejection boundary under a real watch_runtime login.
- The live sequence D2 → D7 → D8 completed 3/3 turns; all 18/18 proposals were accepted.
- Exact Unicode character-offset linking passed 16/16, including long verbatim quotes of 302–321 characters; no polarity or offset violations were observed (0).
- The Playbook returned 3/3 chunks per turn. The 11 prior links on Turn 3 were handled cleanly.
- Turn 3 created a fourth hypothesis and promoted H1 from low to moderate confidence.
- Replay passed 3/3 turns. These are bounded disposable-environment results, not a claim of production deployment or broad multi-domain generalization.

## Authorized next phase — R8 Multi-Domain Evaluation & Triage Calibration

**Priority:** execute this phase before the Minimal Deployable Host / CLI Composition Root. The host/CLI remains deferred until the R8 evaluation demonstrates transferable research value.

**Goal:** establish whether Watch forms transferable knowledge across domains, synthesizes answers to unseen questions, revises under contradiction, abstains when evidence is insufficient, and supports calibrated triage thresholds. Report architectural correctness separately from epistemic quality; passing plumbing/protocol checks must not be presented as proof of sound conclusions.

### Approved evaluation domains

1. **Biology / Medicine:** anti-amyloid Alzheimer's trials versus ARIA / unblinding systematics versus tau / neuroimmune mechanisms.
2. **Computer Science:** HTTP/2 versus HTTP/3 QUIC head-of-line blocking, loss/latency trade-offs, Rapid Reset (CVE-2023-44487), and UDP / CPU / middlebox overhead.
3. **History:** Late Bronze Age Collapse (~1200–1150 BCE), comparing Sea Peoples invasion, paleoclimate megadrought, and trade-network systems collapse.
4. **Economics:** optional fourth-domain expansion only if the first three domains leave a material evaluation gap.

### Phased execution plan

**Phase 0 — Immediate native Triage Calibration (LLM spend: $0.00).**

- Build approximately 135 labelled native triage signals across the three approved domains, with a 50/50 calibration / held-out split.
- Use two active Threads per domain to test ambiguity; run local BGE-M3 embeddings and disposable PostgreSQL under the real watch_runtime identity.
- Report Wilson 95% confidence intervals at the current 0.65 threshold and run any threshold sweep on calibration data only; do not tune against held-out labels.
- Keep native triage calibration strictly separate from forced-continuation lanes and their outcomes. No LLM generation spend is authorized for this phase.

**Phase 1 — Bounded Biology pilot (Domain 1).**

- Compare A-rolling, A-full reference arm, B (Watch without Playbook), and C (Watch with a frozen, non-leaking Playbook) under real watch_runtime.
- Execute Stages A–E: 12 source documents, a final reassessment turn, and six unseen questions, including two explicit abstention traps.
- Blind the X / Y / Z dossiers for rubric grading and checkpoint every turn; preserve the exact evidence, Context, proposal, and outcome artifacts needed to reconstruct each turn.
- Do not infer a general domain-transfer result from the Biology pilot alone; retain arm-level and question-level failures, abstentions, contradictions, and uncertainty.

**Phase 2 — Computer Science and History (Domains 2 and 3).**

- Reuse the frozen harness and frozen Playbook. Do not make mid-run prompt, rubric, corpus, retrieval, threshold, or configuration tweaks.
- Keep each domain's evidence and outcomes distinct so cross-domain transfer can be assessed without leakage between the evaluation sets.

### Standby core gates — no speculative edits

- Provider / task timeout cap (current core/ 180s / 300s cap versus Pilot v2's external 600s timeout), per-proposal unresolved-quote isolation, and MINIMUM_SCORE_THRESHOLD = 0.65 remain untouched unless Phase 0 or Phase 1 evidence demonstrates a specific required correction.
- Any threshold recalibration must be justified by calibration-set evidence and reported against held-out results; the held-out split is never used for tuning.
- Preserve all existing write-authority, provenance, replay, budget, and least-privilege boundaries. No speculative core/ edits are authorized.

### Deferred workstreams

- Minimal Deployable Host / CLI Composition Root, until this R8 phase demonstrates transferable research value.
- TeamDraft (RW-D14); Thread dormancy (§4.5); Artifact, render_output, Consultation, and Trigger.
- RWN-01 corpus freeze; core/task_runtime.py modularization; and local merged-branch cleanup.

<a id="r8-closeout-2026-12-25"></a>

## R8 Multi-Domain Evaluation & Triage Calibration — verified closeout (2026-12-25)

**Disposition:** **CLOSED — Conditional GO (2026-12-25).** The verified R8 evaluation covered native triage calibration and Biology, Computer Science, and History. The optional fourth Economics domain was not added.

### Verified baseline & PR #320 parity update

- **Closeout main baseline:** a9adca0b191dad12f1240e79a4bf68750ef6f41d. It includes PR #320: common 600s live timeout/deadline parity across OpenAICompatibleGenerationConfig.timeout_seconds, MAX_LIVE_DEADLINE_SECONDS, and MAX_LIVE_PROVIDER_TIMEOUT_SECONDS; sanitized _unique_json_object detail="key=<name>" while keeping strict fail-closed parsing; a one-sentence no-duplicate-key prompt rule; and the default TASK_BUDGET 45s / $0.02 preserved.
- **Post-merge hosted CI:** run [#51605772101](https://github.com/abtn/Watch-Architecture-Rev2/actions/runs/51605772101) passed on a9adca0b: **2,049 passed, 1 skipped, 189 warnings**; Ruff clean; Mypy: **56 source files clean**.
- **Local disposable PostgreSQL parity:** PostgreSQL 16.16 verification passed on PR #320 head db2bffa7ea066558a1d96a3a206a5cc152031846 (**2,049 passed, 1 skipped**). Alembic has the single head 0029_f1_runtime_lock_helpers.

### Experiment results by phase

- **Phase 0 — Native 3-Domain Triage Calibration (1a6afc3a; $0.00 LLM spend):** Audited the three-domain benchmark: 12 anchors + 96 non-duplicate evaluation signals (48 calibration / 48 held-out) + 15 exact duplicates = 111 evaluation signals; two active Threads per domain across Biology, Computer Science, and History; local LM Studio text-embedding-bge-m3; frozen D4b pin sha256:085c228a...19ed1b; real watch_runtime. Integrity: 6/6 negative SQL proofs DENIED; 15/15 duplicates (100%); 0/19 distractor leakage at 0.65; pooled ROC-AUC = 0.923 (Biology 0.961, CS 0.941, History 0.815); PR-AUC = 0.912. At frozen 0.650000, pooled held-out Recall was 0.476 (10/21), F1 0.645, and History held-out Recall 0/5. Calibration-only candidate T* = 0.575, applied to held-out for evaluation only, yielded Recall 0.762 (16/21), F1 0.821 (+0.175), Precision 0.889, FPR 0.074, and History held-out 0/5 → 5/5. All 4/4 remaining Biology held-out misses were deferred:ambiguous_thread_match against WINNER_MARGIN = 0.050. **MINIMUM_SCORE_THRESHOLD remains frozen at 0.650000** pending a full calibration evidence review.
- **Phase 1 — Domain 1 Biology Pilot (1a6afc3a; pre-PR #320 asymmetric 180s Watch vs. 600s baseline A):** 12 real papers (2017–2026-12). Committed-state integrity 100%: 6/6 watch_runtime DENIED, 0/102 offset errors, 0/8 polarity errors, 22/22 replay PASS, and 100% Q5/Q6 abstention. Operational completeness: B 12/13 (lost B9 to duplicate_json_object_key); C 10/13 (lost B3/B13 to 180s timeout and B5 to duplicate_json_object_key). Blind grades (Supervisor / ChatGPT /72, mean): A_FULL 69/64 (66.5), B 63/63 (63.0), A 63/63 (63.0), C 66/57 (61.5). Classified **INCONCLUSIVE** because of asymmetric timeout. Post-PR #320 targeted four-turn verification (a9adca0b, 600s): **4/4 done**, 22/22 accepted, 4/4 replay=PASS.
- **Phase 2a — Domain 2 Computer Science (a9adca0b; 600s parity across all four arms; qwen4-35b-a3b, max_output_tokens=14336, temperature=0.1, zero auto-retries):** 12 real arXiv HTTP/2 vs. HTTP/3 papers (2019–2026-07). Committed-state integrity 100%: 6/6 watch_runtime DENIED, 0/85 offset errors, 0/12 polarity errors, 20/20 replay PASS, and 0 timeouts. Operational completeness: B 9/13 (4 fail-closed model rejections: 2× duplicate_json_object_key detail="key=key" on C6/C8; 1× pydantic_validation_error uuid_parsing at confidence_change.evidence_link_id on C1; 1× snapshot_reference_mismatch on C12). C 11/13 (0 model rejections across 11/11 HTTP-200 turns; 2 upstream HTTP 502 on C9/C10 left pending (conservative charge=unknown transition per core/generation_cost.py; charge status was not printed in the CS summary); C13 had 7 accepted and 1 idempotent dedup rejection evidence_link_already_exists). Baseline A hit the 14,336 output-token cap on A_C4/A_C11 (cut off mid-text in cached output; finish_reason was not yet logged in CS), hit the 24k-character cap on 8/12 turns, and **leaked RFC 9000 (and RFC 7540/9113) from pretraining and falsely attributed it to corpus documents**. Blind grades (Supervisor / ChatGPT /72, mean): A_FULL 71/63 (67.0), C 63/69 (66.0), B 63/67 (65.0), A 55/52 (53.5). This is encouraging evidence that Watch improved over the rolling-summary baseline (+11.5 to +12.5 mean points) and resisted RFC 9000 leakage. Lexical-retention smoke test (**not semantic evaluation**): A_FULL 16/16, A 15/16, B 13/16, C 13/16.
- **Phase 2b — Domain 3 History (a9adca0b; 600s wall-clock parity across all four arms):** Used frozen core/ and a hardened harness with deterministic Q6 scan, content-addressed cache, $1.80 fail-closed harness-side estimated-cost ledger, per-turn pg_dump -Fc plus PostgreSQL 16 pg_restore proof, cryptographic blinding, six pretraining probes, and automated_lexical_compound_audit. Corpus: 12 real Late Bronze Age Collapse papers (2011–2026-06; 19,495 characters; 0 forbidden Q6 matches). Committed-state integrity 100%: 6/6 watch_runtime DENIED, 0/82 offset errors, 0/15 polarity errors, 23/23 replay PASS, 0 timeouts, 0 finish_reason=length truncations; PostgreSQL 16 pg_dump -Fc → fresh-container pg_restore verified with 10/10 exact table counts and 6/6 DENIED. Harness-side estimated cost was $1.294350 / $1.80 cap, including $0.169827 conservatively retained across four failed calls. Operational completeness: B 12/13 (0 model rejections across 12/12 HTTP-200 turns, 70/70 accepted, 1 upstream 502 on H12 left pending); C 11/13 (51/51 accepted, 1 duplicate_json_object_key detail="key=key" on H7, 1 upstream 502 on H13_REASSESS left pending). Baseline A hit the 24k-character rolling cap on 10/12 turns (H3..H12, up to 39,551 raw characters), flipped 1/3 → 2/3 Central Asian, overstated H5/H6 as an Uluburun contradiction, contradicted H4 (no delta-13C), and fabricated "single-group self-citation risk (D1, D2, D9)". **Mixed / split blind grading** (Supervisor / GLM-5.4 /72, mean): A_FULL 71/72 (71.5), C 65/62 (63.5), B 64/63 (63.5), A 58/68 (63.0). This is **not an unambiguous Watch victory**: Supervisor ranked C > B > A on provenance and anti-corruption; GLM-5.4 ranked A > B > C, penalizing Watch abstentions on corpus details omitted from quotes or dropped turns. Pretraining probes (6): the model knew Ramesses III Year 8 (Q6), while H11 (2025) and H12 (2026) returned UNKNOWN; **all four arms** resisted Year 8 leakage on Q6, so this is not attributable exclusively to Watch. automated_lexical_compound_audit (**not semantic evaluation**): A_FULL 15/16, A 13/16, B 9/16, C 9/16.

### Key History architectural finding — information access / retrieval limitation

- Canonical Signal Snapshots remained preserved intact in SnapshotStore, but the Stage D synthesis path received only a restricted projection of World Memory (Hypotheses, verbatim EvidenceLink quotes, and ConfidenceChanges). Unquoted dates, proxies, and sample counts were therefore inaccessible to synthesis. This is an information-access/retrieval limitation, not loss of underlying memory.

### Preserved distinctions, limitations, and known core/ gaps (a9adca0b)

- Combined committed-state integrity was 100% (42/42 watch_runtime proofs DENIED, 0/269 offset errors, 0/35 polarity errors, 69/69 replays PASS, incl. the 4-turn Biology verify). This establishes only that the tested invariants held in the evaluated disposable runs; it does not establish universal correctness or production readiness. F2 remains external; RW3.4's seven PARTIAL proof rows remain unchanged.
- CS is encouraging evidence that Watch can beat a rolling-summary baseline. History is mixed/split and must not be described as an unambiguous Watch win.
- A_FULL is a diagnostic full-raw-document upper bound, not an equivalent deployable baseline.
- Lexical-retention checks are strictly separate from semantic evaluation.
- Q6 Year 8 abstention occurred across all four arms and is not unique to Watch.
- Playbook C's incremental gain over B remains modest and must not be overstated.
- The evaluation covered one topic per domain (n=1 per domain; three domains), a single LLM (qwen4-35b-a3b), and a single embedding model (text-embedding-bge-m3). Cross-domain generalization remains promising, not conclusively established.
- Documented core/ limitations carried out of R8:
  - CORE-LIM-01: missing explicit SYSTEM_PROMPT guidance in core/update_thread_worker.py:120-122 that confidence_change.evidence_link_id must reference an existing committed EvidenceLink UUID from Context, never a same-turn proposed link.
  - CORE-LIM-02: missing dedicated regression tests in tests/test_update_thread.py for invalid/dangling evidence_link_id and snapshot_reference_mismatch.
  - CORE-LIM-03: missing finish_reason capture in core/generation.py:965-1015.

### Disposition & Authorized Next Engineering Sequence (2026-12-25)

- **Disposition:** **Conditional GO — R8 formally CLOSED** without adding the optional fourth Economics domain.
- **Long-term objective:** Make an ordinary model (qwen4-35b-a3b) demonstrably more reliable and useful *with* Watch than *without* Watch through repeatable Dev / Regression / Hidden-Holdout improvement cycles, measuring reasoning, retrieval, and execution failures separately, before running a separate strong-model 2×2 experiment.
- **Authorized serial sequence:**
  1. **PR #1a — Evidence-Backed Core Hardening (CORE-LIM-01..03, authorized next):** a narrow PR adding confidence_change.evidence_link_id prompt guidance while keeping application validation authoritative; regression tests for non-UUID/dangling evidence_link_id and snapshot_reference_mismatch; and backward-compatible optional finish_reason capture in GenerationResult, the generation receipt, and tests for both "stop" and "length". Do **not** combine this with triage-threshold changes; keep MINIMUM_SCORE_THRESHOLD = 0.650000 frozen.
  2. **Gated Phase 0 Calibration Evidence Review (before any PR #1b):** produce full per-domain and pooled confusion matrices, class counts, calibration/holdout zero-leakage confirmation, small-n uncertainty assessment, and downstream false-positive consequence analysis. 0.650000 remains frozen until explicitly authorized.
  3. **Next Major Milestone — Minimal Deployable Host / CLI Composition Root + Grounded Snapshot Retrieval + Repeatable Model–Watch Improvement Loop:** implement controlled, retryable pending Task execution/recovery, strictly separate from permanent validation failures, with safe unknown-charge handling and idempotent execution; design and test a bounded canonical Signal Snapshot retrieval contract alongside World Memory for downstream synthesis; and build a Dev / Regression / Hidden-Holdout evaluation harness with a measurable retrieval audit. Defer strong-model 2×2 testing until ordinary-model improvement with Watch is repeatable across unseen cases.

## Post-R8 Hardening, Host CLI, and Iterations 1–2 Evaluation (PRs #322–#328, 2026-12-29)

### Verified baseline and merged engineering work

- **Verified baseline:** `main` at `4b1d960f8fed457c4e2d42c187d0a69b33a436dc` (Alembic single head `0029_f1_runtime_lock_helpers`). Post-merge CI #3074 (`52505307687`): Ruff clean, Mypy clean (58 source files), `2137 passed, 1 skipped, 190 warnings in 289.93s`.
- **Merged PRs #322–#328 (zero migrations added):**
  - **PR #322 (`3f0273a6`, PR #1a, CI `#51792221690`):** `CORE-LIM-01..03` — `confidence_change.evidence_link_id` committed-Context UUID prompt guidance, `GenerationResult.finish_reason` capture + 2-shape receipt replay, fail-closed `generation_truncated_length`/`generation_incomplete`, and regression tests.
  - **PR #323 (`bf9658f7`, PR #1b, CI `#51915575072`):** `MINIMUM_SCORE_THRESHOLD` updated `0.650000 -> 0.575000` (interim R8 calibration-selected point; `WINNER_MARGIN = 0.050000` frozen; historical `0.650000` and `0.820000` receipt replay preserved).
  - **PR #324 (`ced32f2d`, Slice 4A, CI `#51954057684`):** Read-only `GroundedSynthesisRetriever` (`core/synthesis_retrieval.py`), default `6` signals / `12,000` chars / `2,500` chars/signal, normalized-to-raw UTF-8 offset mapping, fail-closed integrity, and omission-manifest partition.
  - **PR #325 (`10df43e8`, Slice 4B, CI `#51980318198`):** Minimal deployable Host / CLI composition root (`core/host_cli.py`, `HostRuntimeSession`, `HostRetryPolicy`, subcommands `check-env`, `recover`, `run-task`, `run-pending`, `query-thread`).
  - **PR #326 (`14aa3f09`, Slice 4C-Imp1, CI `#52290291094`):** `SYSTEM_PROMPT` `"kind"`-first JSON skeletons + omit optional `snapshot_ref`/`snapshot_hash` (eliminating `key=key`, `key_note`, and `snapshot_reference_mismatch` drops) + opt-in bounded content-free validation-feedback retry (`WATCH_RETRY_INVALID_MODEL_OUTPUT`, default `False`, preserving `json_decode_error` event contract and excluding non-stop `finish_reason`).
  - **PR #327 (`818a29b7`, CI `#52456417830`):** Live `openai_compatible` `success_no_change` (`{"proposals": []}`) finalization in `core/task_runtime.py` (`UPDATE_THREAD_ALLOWED_PROVIDERS`, `finish_reason` check, `charge.provider == receipt["provider"]`) + fail-closed `TaskNotFinalizable` reason surfacing and non-zero exit code (`1`) on `running`/`error` outcomes in `core/host_cli.py`.
  - **PR #328 (`4b1d960f`, CI `#52505307687`):** Grounded Synthesis Retrieval v2 — completed-`update_thread` reviewed-signal authorization (`reviewed_update_thread` / `multiple`, `include_reviewed_update_threads=True`, cross-domain guard) + optional authorized-only `focus_signal_ids` / `--focus-signal-id` (fail-closed `focus_signal_unauthorized`, missing-initial-passage recovery, zero hash drift for non-focused queries).

### Verified live evaluation evidence

- **Evaluation setup:** `qwen4-35b-a3b`, `600s` parity, real `watch_runtime`, external blind grader `GLM-5.3`.
- **Slice 4C Iteration 1 — History Regression (`10df43e8`):**
  - `1a` (`6/12k` `query-thread` ablation): `A_FULL 71/72 (71.5)`, `C_4A 70/66 (68.0, +4.5 vs R8)`, `B_4A 67/67 (67.0, +3.5 vs R8)`, `A 58/66 (62.0)`; `K01..K16`: `B_4A/C_4A 15/16`.
  - `1b`: live `host_cli run-task` Attempt-2 recovery of `B/H12` (`502` task) succeeded `done`, preserving Attempt 1 `$0.052159` `unknown` charge alongside Attempt 2 `$0.023526` `reconciled`; idempotency confirmed; `B_4A+4B K01..K16 = 16/16`.
- **Separate `$0.00` OOD Energy-Storage Triage Check (`n_pos=10, n_neg=10`):** `0.650000 -> F1 0.4615 (TP=3, FP=0, FN=7, TN=10)` vs. `0.575000 -> F1 0.8889 (TP=8, FP=0, FN=2, TN=10)`.
- **Iteration 2 Dev — Grid-Scale Energy Storage (`10df43e8`, `$1.158531 / $2.00`):** Two-grader mean (Sup / GLM-5.3 `/72`): `A_FULL 72/71 (71.5)`, `C 69/66 (67.5, +6.5 vs A)`, `B 65/63 (64.0, +3.0 vs A)`, `A 58/64 (61.0)`; `K01..K16`: `A_FULL 15/16, C 14/16, B 12/16, A 10/16`; `0` offset/polarity errors, `21/21` replay PASS, `12/12` `watch_runtime DENIED`; drops (`B: 4`, `C: 1`) were `3x key=key`, `1x snapshot_reference_mismatch`, `1x extra_forbidden key_note`.
- **PR #326 6-turn live verification (`14aa3f09`, `$0.084910`):** Formerly-failing `Dev B/E3,E4,E5,E8`, `Dev C/E7`, and `Hist C/H7` passed **`6/6` on Attempt 1** (`32/32` accepted, `0` `key=key`, `0` `key_note`, `0` `snapshot_ref`, `6/6 replay PASS`).
- **Iteration 2 Sealed Holdout — AMR & Bacteriophage Therapy (`14aa3f09`, `$1.197108 / $2.25`, within-biomedical qualification retained):** Two-grader mean (Sup / GLM-5.3 `/72`): `A_FULL 70/70 (70.0)`, `C 67/68 (67.5, +3.5 vs A)`, `B 66/68 (67.0, +3.0 vs A)`, `A 59/69 (64.0)`; `K01..K16`: `A_FULL 11/16, B 10/16, A 10/16, C 8/16`; honest split noted (`GLM-5.3` ranked `A > B/C` on corpus dates and omitted `P4–P6`/`P9` coverage; Supervisor ranked `C > B > A` on provenance/anti-extrapolation). `0/26` JSON/schema drops (`B: 13/13` Attempt-1 `done`, `13/13 replay PASS`, `6/6 DENIED`). Surfaced two real gaps fixed in PRs #327–#328: `C/P9` `{"proposals": []}` stuck `running` (PR #327) and `Q2 R=0.000` / missing `P9` auth (PR #328).
- **`$0.00` archived-data proof on `4b1d960f` (`watch_runtime`, `6/6 DENIED`):** `host_cli recover` healed `C/P9` `running -> done` (`success_no_change`, 1 `Outcome`); PR #328 lifted `Q1 AuthCov 0.833 -> 1.000` (`R=0.667`, `P9="reviewed_update_thread"`), `Q2 R 0.000 -> 1.000`, `Q3 R 0.400 -> 1.000`; both `--no-reviewed-update-threads` on `P9` and random `--focus-signal-id` failed closed with `focus_signal_unauthorized`.
- **Environment note:** Local LM Studio embedding host moved from `192.168.1.51:1234` (`sha256:085c228afad8207e4c1693c161901d33266ad6835de78e13001a2db8aa19ed1b`) to `192.168.1.50:1234` (`sha256:1203d8252bdce07f6644e16e568d7fd3084091182122798a535594c23b59922e`); code D4b pin remains untouched until explicitly re-pinned.

### Next gate

- **Do NOT start the strong-model 2x2 experiment yet.** Next step is **Iteration 3 — one clean, wholly non-biomedical Sealed Holdout** on `4b1d960f` (PRs #326–#328 active, fair `[doc_id | publication_date | source_url]` snapshot header parity, domain-matched rubric, frozen `PLAYBOOK_BODY`, frozen `GLM-5.3`) to confirm repeatable Watch > rolling-baseline wins across both blind graders.

## Ordinary-Model Repeatability Gate and Iterations 3–4 (2027-01-01)

### Verified baseline and merged PRs #330–#333

- **Verified baseline:** `main` at `9577c9c1250746e9c46a0266e4d21ada460df42f`; zero migrations added across PRs #330–#333; Alembic remains at the single head `0029_f1_runtime_lock_helpers`.
- **PR #330 (`77a06f78`, CI #52732694744, 2,153 passed, 1 skipped):** Added exponential retry backoff (`--retry-backoff`, `--max-retry-delay`) in `core/host_cli.py`, plus `AuthorizedSignalCatalogEntry` / `authorized_signal_catalog` in `core/synthesis_retrieval.py`, strictly guarded on indexed and verified signals; zero retrieval-manifest hash drift.
- **PR #332 (`ba9217d7`):** Fixed the TX2 wall-clock leak in `core/knowledge_index.py::TeamExperienceIndexer.index_knowledge_item`. `_current_time()` preserves live wall-clock time when `now is None` and the injected `reference_time` across transactions when `now is not None`; added a deterministic `2020-01-01` regression test.
- **PR #331 (`fca22f39`, CI #53001994959, 2,157 passed, 1 skipped):** Added graceful v2 active-hypothesis windowing in `core/update_thread_context.py`: `V2_MAX_HYPOTHESES` 16 → 32; deterministic recency-ordered selection in TX1 and TX2, re-sorted canonically by `(created_at, id)`. V1 `MAX_HYPOTHESES = 8` remains untouched; three PostgreSQL 16 regression tests added.
- **PR #333 (`9577c9c1250746e9c46a0266e4d21ada460df42f`, post-merge push CI run #53123380057, 2,160 passed, 1 skipped):** Added balanced two-pass `EvidenceLink` selection in `core/synthesis_retrieval.py` while retaining the frozen `max_evidence_links = 64` default. Pass 1 preserves `ConfidenceChange.evidence_link_id` referential integrity; Pass 2 fills capacity breadth-first by distinct source, newest-source-first. The fast path is unchanged when evidence count is within budget; retrieval-manifest hash drift is zero. Three PostgreSQL 16 regression tests cover breadth-first source coverage, referenced-link preservation, and referenced-link overflow.

### Verified live evaluation evidence

- **Evaluation protocol:** `qwen4-35b-a3b`, 600s wall-clock parity, real `watch_runtime`, external blind grader `GLM-5.3`.
- **Iteration 3 — Non-Biomedical Macroeconomics** (`aace0485`; 12 papers; 15,756 chars, below the 24k cap; `header_parity=True`; M9 exoplanet control; $1.379997 / $2.25):
  - Supervisor / GLM-5.3 scores out of 72 (mean): `A_FULL 71/71 (71.0)`, `A 67/69 (68.0)`, `C 67/67 (67.0)`, `B 62/63 (62.5)`. B/M11 had two HTTP 502 failures before PR #330.
  - Single-variable `C_330` ablation on `77a06f78`, with `authorized_signal_catalog` and the frozen 6-signal / 12k-char budget: **`C_330 71/70 (70.5)`**, +3.5 vs C, +2.5 vs A, and −0.5 vs A_FULL; zero false-absence errors and 12/12 dates.
- **Iteration 4 — Long-Horizon Non-Biomedical AMOC / Climate / Ocean Sciences:** 22 arXiv papers (`O1–O22`), 31,708 chars (above the 24k rolling cap), O16 `math.NT` control, and O17–O22 all from 2026.
  - **Initial run on `77a06f78` ($2.195068 / $3.50):** Hit `update_thread_hypothesis_bound_exceeded` at hypothesis 17 on B/O18–O23 and C/O16–O23. Blind GLM-5.3 scores: A_FULL 70, A 66, C 61, B 54. This motivated PR #331.
  - **Complete 23/23 resume on `fca22f39`:** Additional committed spend $0.968551; combined $3.163619 / $3.50. Fresh `secrets.SystemRandom` blinding; GLM-5.3 strictly blind; Supervisor blind to the unblind key, logs, and summary, with the GLM-5.3 report co-submitted. Supervisor / GLM-5.3 scores out of 72 (mean): **B 70/71 (70.5, +13.5 vs A, +0.5 vs A_FULL)**; **A_FULL 70/70 (70.0)**; **C 67/68 (67.5, +10.5 vs A)**; **A 57/57 (57.0; 20/22 steps character-truncated)**. B exceeded A_FULL for the first time while retrieving only six excerpts (7.7k–9.2k chars per question).
  - **B versus C qualification:** C had cleaner write acceptance (23/23 all-accepted, zero rejected; B 21/23, three rejected), while B scored +3.0 over C on Stage D. C_Q4 hit `finish_reason="length"` with 8,663 reasoning tokens.
  - **Committed-state integrity:** B 23/23 done (130 accepted / 3 rejected, 21 hypotheses / 91 EvidenceLinks / 20 ConfidenceChanges, 23/23 replay PASS; B/O18 PR #326 auto-recovery). C 23/23 done (135 accepted / 0 rejected, 23 hypotheses / 98 EvidenceLinks / 16 ConfidenceChanges, 23/23 replay PASS; C/O17 and C/O22 PR #330 backoff). Both: zero offset/polarity errors, 12/12 `watch_runtime DENIED`, mean AuthCov 1.000.
  - **$0.00 archived-data proof of PR #333:** On Iteration 4 Complete B (91 EvidenceLinks) and C (98 EvidenceLinks), the 64-link cap retains all 21/21 linked AMOC documents (2–4 links each; O16 has zero) and leaves zero dangling `ConfidenceChange.evidence_link_id` references (20/20 B, 16/16 C); 6/6 `watch_runtime` negative proofs remain DENIED.

### Gate disposition and authorized next milestone

- **Ordinary-model repeatability gate: PASSED.** `qwen4-35b-a3b` repeatably outperformed rolling baseline A across five disjoint domains, including +10.5 to +13.5 points on the >24k-character long-horizon non-biomedical corpus.
- **Authorized next step:** Design and execute the **Strong-Model 2×2 Experiment**: ordinary model (`qwen4-35b-a3b`) versus a strong model, each tested without Watch (A) and with Watch, on a fresh unseen >24k-character long-horizon corpus. Use strict separate-message double-blinding.

## Strong-Model 2x2 Experiment — Hubble Tension H_0 (2027-01-01)

### Verified baseline and setup

- **Verified baseline:** `main` at `c367d53df0e6d0aa8e882ccf17dadf7014697b79` (PRs #326–#334 merged; Alembic single head `0029_f1_runtime_lock_helpers`; post-merge CI #53123380057: `2,160 passed, 1 skipped`).
- **Corpus (`exp2x2-hubble-tension-22doc-v1`):** wholly non-biomedical Astrophysics / Cosmology, Hubble Tension `H_0`; 22 arXiv papers (`H1–H22`), 36,864 characters (`153.6%` of Condition A's 24,000-character rolling cap); canonical SHA-256 `sha256:a0ddc423ec3b15fd70740c599067e665dcd3bd2d4a5e203ed5d718395e471d21`.
- **Corpus chronology and controls:** H1–H15 dated Oct–Dec 2024; H16 is the pure-mathematics off-topic control (`2023-12-29`, `arXiv:2312.17519v1`); H17–H22 dated Dec 15–30, 2026. `q6_forbidden_matches=0`; `header_parity=True`.
- **Models and budgets:** ordinary `qwen4-35b-a3b` via AvalAI (`$2.00` cap); strong `deepseek-v4.1-flash-1214` via Tars (`https://api.tars.chat/v1`), conservative official list ceiling `$0.15/$0.60` per million input/output tokens (Tars 2× discount `$0.075/$0.30`), `$3.00` cap. `claude-haiku-5-5` was eliminated after a 60-second timeout on a 25-token smoke test.
- **Execution parity:** `600s` wall-clock deadline, `14,336` maximum output tokens, real `watch_runtime`; Watch Core condition B has no playbook and uses frozen `6` signals / `12,000` excerpt characters plus `64` balanced EvidenceLinks.

### Independently double-blinded results

- **Protocol:** separate-message independent blinding with `secrets.SystemRandom`; five arms (`V/W/X/Y/Z`). Design Supervisor and frozen external grader `GLM-5.3` locked their grades independently before unblinding.
- **Two-grader totals (Supervisor / GLM-5.3; mean out of 72):**
  - `STR_A_FULL` (strong-model raw oracle): `72 / 72` (mean **`72.0`**).
  - `ORD_B` (ordinary + Watch): `70 / 71` (mean **`70.5`**; `+11.5` vs `ORD_A`, `+6.5` vs `STR_A`).
  - `STR_B` (strong + Watch): `69 / 69` (mean **`69.0`**; `+5.0` vs `STR_A`, with Supervisor `+10` and GLM-5.3 tied).
  - `STR_A` (strong, no Watch): `59 / 69` (mean **`64.0`**; 13/22 character-truncated, with H13/H14 and H13–H22 dates dropped).
  - `ORD_A` (ordinary, no Watch): `50 / 68` (mean **`59.0`**; 7/22 token-limit and 19/22 character-truncated; all 22 H1–H22 document IDs lost).
- **Hypothesis verdicts:** Architecture Equalizer (`ORD_B >= STR_A`) **CONFIRMED by both graders**: Supervisor `+11`, GLM-5.3 `+2`; `ORD_B` also exceeded `STR_B` (`70.5` vs `69.0`). Watch Main Effect (`B > A`) was strong for ordinary (`+11.5` mean; Supervisor `+20`, GLM-5.3 `+3`) and positive but grader-split for strong (`+5.0` mean; Supervisor `+10`, GLM-5.3 tie). The strong-model ceiling (`STR_B` vs `STR_A_FULL`) was not met (`69.0` vs `72.0`).

### Integrity, cost, and authorized next gate

- **Committed-state integrity:** 46/46 Watch turns `done` (zero failed), 46/46 replay PASS, zero offset/polarity errors, 12/12 `watch_runtime` negative checks DENIED, mean AuthCov `1.000`.
- **PR #333 live coverage proof:** `ORD_B` selected 80 links before the 64-link cap and retained 64 balanced links; coverage includes 21/21 linked documents (H16 has zero links) with zero dangling `ConfidenceChange` references (17/17) across all six questions. `STR_B` wrote 42 links, covers 21/21 linked documents, has zero dangling references (3/3), and completed 23/23 turns on Attempt 1.
- **Combined spend:** `$2.151328 / $5.00` — AvalAI `$1.827767 / $2.00`; Tars `$0.323561 / $3.00` ceiling, approximately `$0.15` at the actual discounted Tars rate.
- **Authorized next step:** one targeted core PR addressing (1) write-side quote-richness prompt guidance in `core/update_thread_worker.py` (STR_B wrote 42 sparse links / 5 hypotheses versus ORD_B's 80 links / 22 hypotheses), and (2) read-side exact header/document-ID lexical matching in `core/synthesis_retrieval.py` (mean retrieval recall `0.2504`: Q1 `0.125`, Q2 `0.200`, Q3 `0.333`). Follow with a Tars-only `STR_B` ablation on the frozen Hubble corpus, estimated at `$0.15–$0.25`.
