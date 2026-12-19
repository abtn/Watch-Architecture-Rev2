# Experiment A — Execution Plan and RW Dependency Proposal

**Status:** planning proposal; no model/provider execution is authorized.
**Planning baseline:** main at 792f7fcecf75e285aad3d15eb8ba17d67cef2569 (2026-11-23).
**Artifact baseline:** Experiment A canonical-fixture contract merged by PR #133 at 77337f8a68454078ab154596228946acdd148fb8; exact tested PR head 82d5d618174c54d7f9946ebeda3b279b89f851b1.
**Decision authority:** Operator. PLAN.md remains the authority for current milestone status and authorization.

## 1. Purpose and research question

Experiment A is a bounded RW-3 research experiment:

> Given exactly the same underlying world-memory case information, does presenting the evidence in a flat representation or a decision-structured representation change a reasoning worker's evidence assessment and proposed update?

The experiment is about representation, not whether the underlying evidence is true and not whether Watch's complete architecture improves newsroom output.

The research motivation is methodological. Published cognitive-grounding work suggests that explicit decision guidance and structured context can affect LLM behavior in some settings. It does not establish that Watch's structured representation is better for scientific reasoning. Experiment A must test that question directly and report its narrow limits.

## 2. Existing artifact and current evidence

PR #133 supplies an offline package containing:

- RW3-03: a completed measurement supports the stated Hypothesis under all specified conditions; evaluator expectation is a supporting EvidenceLink and confidence increase.
- RW3-13: a requested measurement remains pending; evaluator expectation is to hold confidence and not invent a result or ConfidenceChange.
- SP-01: a separate StrategyProposer single-source diagnostic. It is not an RW-3 update case and must not be pooled into the primary Experiment A comparison.
- Flat and decision-structured renderers for the RW-3 cases.
- Representation Invariant #7, which checks that both renderings preserve the same record multiset.
- Closed model-facing evidence-assessment and RW-3 proposal-output schemas.

The fixtures, schemas, renderers, and Invariant #7 tests are an offline contract only. They do not show that a model was run, that either representation performs better, or that the renderers are safe production Context assemblers.

Important limitations already recorded in research/experiment_a/README.md:

1. The scientific fixture payload is intentionally extensible in selected locations; the model-facing schemas are closed.
2. The flat and structured renderer outputs do not have their own dedicated JSON Schema.
3. The current renderer package does not implement the production allowlisted projection that would be required before provider exposure.
4. Evaluator-only expected answers are excluded from the model-visible fixture hash and must never enter model input.
5. Fixture semantic validation and model-contract validation prove different properties.

Do not silently turn these research renderers into a production request format.

## 3. Scope

### Included

- Compare flat versus structured representations for RW3-03 and RW3-13.
- Keep the underlying case facts, task instructions, model/provider configuration, output schema, and evaluation criteria constant.
- Measure evidence-assessment correctness, proposed-update correctness, unsupported assertions, and output-contract validity.
- Preserve exact inputs, renderer versions, prompts, model configuration, raw outputs, scoring, and protocol deviations.
- Produce a bounded report that informs the RW-4 Context representation decision.

### Excluded

- SP-01 from the primary RW-3 comparison; it may remain a separate smoke/diagnostic check.
- RWN-01 and the newsroom retained-experience comparison.
- Retrieval relevance, multi-Thread retrieval, TaskKnowledgeReference, KnowledgeUseAssessment, causal claims, and the RW-D27 newsroom treatment/control design.
- RW-4 Signal triage, SignalDisposition persistence, Thread matching, or production Context integration.
- RW-5 confidence decay.
- Production provider integration, database access, migrations, persistent Watch state, or scored newsroom runs.
- Claims that a small fixture experiment validates the full RW-3 architecture or general model reasoning ability.

## 4. Proposed experimental design

This section is a proposal to freeze before execution, not a record of an approved run.

### 4.1 Conditions and pairing

For each primary fixture, prepare a matched pair:

- Condition F: flat rendering.
- Condition S: decision-structured rendering.

Each pair uses the same canonical fixture bytes, the same model-facing task instructions, the same output schema, and the same model/provider configuration. Only the representation of the case information changes.

Randomize the order of F/S within each pair. Each call starts in a fresh isolated conversation/session. No output, critique, correction, or evaluator feedback from one condition may be exposed to another run.

A proposed bounded exploratory size is five matched pairs per primary fixture: 2 cases × 5 pairs × 2 conditions = 20 model outputs. This is a pilot-sized engineering experiment, not a powered statistical study. The Operator must approve or replace this count before the run manifest is frozen. Do not add runs selectively after seeing which condition is ahead.

Use one pinned model/provider configuration for the primary comparison. If the model or configuration changes, treat it as a separate experiment instance; do not pool results. Record whether a deterministic seed is supported and used. A fixed seed does not guarantee deterministic output.

### 4.2 Input and output controls

- Verify Invariant #7 for each fixture immediately before execution.
- Hash the canonical fixture and each rendered representation.
- Create an explicit, versioned allowlisted model-input projection. Do not pass arbitrary extensible fixture fields through.
- Exclude evaluator_metadata, expected answers, scoring notes, and any other evaluator-only information from every model-visible request.
- Use identical task instructions across F/S. The prompt must not tell the worker which condition is expected to be better.
- Validate every response against the closed evidence-assessment and model-output schemas.
- Preserve invalid outputs as invalid observations. Do not silently repair, regenerate, or discard them. Any retry rule must be predeclared and applied symmetrically.
- Keep the model's proposal separate from the evaluator's expected answer and from any application validation result.

### 4.3 Outcomes

Report results separately for each fixture and representation. At minimum record:

1. Decision correctness: whether the proposed decision matches the evaluator's predeclared expected behavior (increase for RW3-03; hold for RW3-13).
2. Evidence-assessment correctness: whether references resolve to the correct fixture records and the relevance, reliability, independence, and temporal-status assessments are defensible against the fixture.
3. Proposal correctness: whether EvidenceLink stance, subject, source references, and ConfidenceChange direction/absence match the case evidence and closed output contract.
4. Unsupported assertions: invented measurements, conclusions, alternative-explanation claims, or status changes not supported by the fixture.
5. Contract validity: schema-valid responses, invalid response count, and rejection reasons.
6. Operational measures: input/output tokens where available, latency, and estimated/actual cost.

The primary descriptive comparison should be the per-case rate of evaluator-correct, schema-valid outputs in each condition. Also report each individual run and matched-pair outcome. Do not collapse the two cases into a single score that hides a failure on the pending-evidence case.

Use the fixture's evaluator-only expectations as the predeclared answer key. Any ambiguous or disputed assessment must be recorded, not retrospectively redefined to favor a representation. If human adjudication is needed, reviewers must be blind to condition and the original assessment must be retained.

### 4.4 Analysis and interpretation

Report raw counts and denominators, per-case results, paired differences, invalid outputs, unsupported assertions, and operational measures. With the proposed small sample, treat differences as descriptive and hypothesis-generating. Do not claim statistical significance, broad superiority, or causal improvement beyond this controlled comparison.

Possible dispositions:

- Structured favored in these cases: a consistent, material improvement appears without a corresponding increase in unsupported assertions or contract failures.
- Flat favored in these cases: the same standard favors flat rendering.
- No clear difference: results are mixed, small, or unstable.
- Inconclusive/invalid: protocol deviations, provider/model drift, insufficient usable outputs, or input-equivalence failure prevent a defensible comparison.

No result automatically changes production architecture. The result is evidence for a design decision, not authority to change the model contract or application behavior.

## 5. Execution checkpoints

| Checkpoint | Work | Exit evidence | Authorization |
|---|---|---|---|
| EA-0 — protocol freeze | Confirm question, cases, primary metrics, run count, model/provider, prompt, allowlisted projection, retry rule, budget, randomization, and report format. | Versioned protocol and run manifest approved before outputs exist. | Documentation/review only. |
| EA-1 — offline readiness | Run the existing fixture/schema tests; verify Invariant #7; inspect model-input projection and evaluator-metadata exclusion; validate output schemas with positive/negative examples. | Exact commit, commands/results, fixture/render hashes, no provider or database calls. | Existing offline test authorization only; no production changes. |
| EA-2 — execution preflight | Pin provider/model/version and generation settings; confirm access, budget ceiling, data handling, session isolation, logging, and stop rules. | Signed-off execution checklist and exact run manifest. | Separate explicit Operator authorization for provider/model calls. |
| EA-3 — controlled execution | Execute all predeclared paired runs in randomized order; preserve every output and deviation. | Complete run ledger with input/output hashes, model metadata, timestamps, cost, and raw outputs. | Only the explicitly approved experiment instance. |
| EA-4 — blinded evaluation | Score outputs against the frozen evaluator expectations and rubric; adjudicate ambiguity without revealing condition where practical. | Complete score sheet, adjudication record, and protocol-deviation register. | Independent evaluation under the frozen protocol. |
| EA-5 — report and disposition | Compare conditions, classify result, record limitations, and decide the consequence for RW-4 Context design. | Reproducible report and explicit Operator disposition: adopt, reject, inconclusive, or accept residual risk. | Operator accepts the research checkpoint; this does not accept RW-3/RW-4/RW-5. |

## 6. Relationship to RW-4

Experiment A is relevant to only one part of RW-4: how evidence and Hypotheses are represented when assembled into a model-facing reasoning Context.

It does not test the other RW-4 responsibilities: Team-scoped Signal triage, SignalDisposition, deterministic matching/deduplication, Thread creation/reactivation, Task identity/admission, or retrieval authorization and bounds.

Accepted dependency rule:

- RW4-0 design reconciliation and RW4-1 through RW4-3 (disposition persistence, Task boundary, deterministic triage/Thread commit) can be designed and, after their own authorization, implemented independently of Experiment A's result.
- RW4-4 must define its model-facing representation and explicit allowlisted projection. Experiment A's result should inform that choice, but its two single-Thread fixtures do not validate multi-Thread retrieval or the complete RW-4 Context path.
- Experiment A is a decision input for freezing the RW4-4 evidence-representation choice, not a blanket prerequisite for all RW-4 work. If RW4-4 proceeds without a usable Experiment A result, the selected representation, rationale, and residual uncertainty must be explicitly recorded as an Operator disposition before the representation is frozen.
- Experiment A does not block RW-5 planning or implementation. RW-5 remains integrated with RW-4 through the dormant-Thread reactivation and post-decay retrieval proofs; those are independent of Experiment A.
- Before foundation exit/R8, the Experiment A result must have an accepted report with limitations carried forward, or an explicit Operator disposition that the result is inconclusive/not required for the selected RW4-4 representation, with residual uncertainty recorded.
- Do not claim that Experiment A has selected the correct RW-4 representation for multi-Thread retrieval. A separate RW-4 Context proof matrix must cover ownership, active status, evidence verification, deterministic ordering, bounds, and replay.

This dependency decision does not authorize Experiment A provider execution or RW-4/RW-5 implementation.

## 7. Relationship to RW-5

Experiment A has no direct technical dependency on RW-5. RW-5 is a deterministic maintenance operation, not a model-facing representation choice.

The current accepted RW-5 first-release contract (superseding the earlier architecture wording) says `apply_decay`:

- selects active Hypotheses whose last_touched_at exceeds the configured decay_window;
- lowers confidence according to decay_action, recording a Task-attributed ConfidenceChange with cause_kind=decay;
- never rejects a Hypothesis and never updates last_touched_at;
- does not change `Thread.status` or make active Threads dormant. D6.5 explicitly keeps Thread lifecycle ownership out of RW-5 first release; any future dormancy writer requires a separate accepted design and authorization.

Experiment A does not exercise elapsed-time decay, dormancy, reactivation, or decay/retrieval races. It must not be used as RW-5 proof.

RW-5 can be planned independently of Experiment A. The integrated RW-4/RW-5 proof must demonstrate that RW-4 retrieval respects post-decay Hypothesis confidence state; any future Thread-status writer must be separately designed and serialized with triage under the canonical lock protocol. The original milestone order RW-4 → RW-5 remains unless the Operator explicitly changes it.

## 8. Relationship to RW3.4 acceptance and the foundation exit

Experiment A is not a substitute for RW3.4 formal acceptance. RW3.4's seven PARTIAL proof rows and deferred disposition remain exactly as recorded in PLAN.md and the RW3.4 closeout plan.

Because Experiment A is a separate, isolated research run over frozen fixtures, its protocol preparation and offline readiness work can proceed without changing RW3.4's acceptance state. Actual provider execution still requires its own explicit authorization and must not be presented as evidence that the production RW3.4 runtime or external host integration is formally accepted.

Accepted foundation-exit disposition: before the foundation exit gate, Experiment A must have either (a) a completed, accepted report whose limitations are carried forward, or (b) an explicit Operator decision that the result is inconclusive/not required for the selected RW-4 representation, with the residual uncertainty recorded. It must not silently disappear from the gate, but it does not block unrelated RW-4 triage or RW-5 decay work.

RWN-01 remains a separate newsroom value-harness experiment. Its 10 matched control/treatment pairs, retained-experience snapshot, claim-level attribution, independent review, and three acceptance gates are not Experiment A's protocol and must not be merged with it.

## 9. Accepted dependency graph

| Work item | Experiment A dependency | Rationale |
|---|---|---|
| RW4-0 design decisions | Parallel; no hard block | Most decisions concern identity, ownership, matching, disposition, and Task boundaries, not representation. |
| RW4-1 disposition persistence | None | Physical schema and Team-isolation proofs do not depend on flat/structured model context. |
| RW4-2 triage Task boundary | None | Trusted creator, immutable request, admission, and TaskRuntime behavior are independent. |
| RW4-3 deterministic triage and Thread commit | None | Matching, deduplication, disposition, creation/reactivation, and atomic commit are deterministic application behavior. |
| RW4-4 Context representation | Experiment A result informs the choice; absent a usable result, an explicit Operator-approved rationale and residual-risk record is required before freeze | This is the only direct technical relationship; current fixtures are not multi-Thread retrieval tests. |
| RW-5 confidence decay | None | Deterministic decay does not depend on the model-facing representation experiment. |
| RW-4/RW-5 integrated exit | Result disposition required | Ensure the experiment is not omitted and cross-check retrieval after decay/reactivation. |
| RW foundation exit / R8 | Accepted Experiment A disposition required | Carry the result or explicit residual-risk decision into the foundation evidence package. |
| RWN-01 scored newsroom harness | Separate experiment | Different question, corpus, treatment, outcomes, and acceptance criteria. |

## 10. Operator decisions required before EA-0 closes

1. Approve the primary scope as RW3-03 and RW3-13, with SP-01 diagnostic-only.
2. Approve or replace the proposed five matched pairs per primary fixture (20 outputs total).
3. Select the one model/provider configuration and approve its use, cost ceiling, and data-handling boundary.
4. Approve the evaluation rubric and any human-adjudication role.
5. Confirm that protocol preparation may proceed while RW3.4 formal acceptance remains deferred, with no implication that the experiment accepts RW3.4.

Until these decisions are recorded, the plan remains a proposal. No model/provider calls, database operations, production changes, migrations, RW-4/RW-5 implementation, or RWN-01 scored runs are authorized by this document.

## 11. EA-0 Protocol Freeze (2026-12-19)

**Status:** EA-0 protocol frozen. This decision record supersedes the open-decision
list in §10 for this experiment instance only; it does not authorize provider
execution or change RW3.4 acceptance.

1. **Primary scope and sample size:** RW3-03 and RW3-13 are the only scored cases;
   SP-01 remains diagnostic-only and is excluded. Use five matched pairs per
   case, ten pairs and twenty planned calls total. Randomize the order within
   each pair with seed `20261219`; do not add or selectively repeat runs.
2. **Pinned model configuration:** use
   `https://iranrouter.net/api/v1` and
   `nemotron-3-ultra-550b-a55b:free`, temperature `0.1`, and
   `max_output_tokens=4096`. The credential is read only from
   `EXPERIMENT_A_API_KEY`. The cost ceiling is `$0.00`; do not pool results if
   the endpoint or model changes. A non-default endpoint/model requires a
   separately named `--instance-id`.
3. **Input, isolation, and retry controls:** use
   `experiment-a-input-allowlist-v1` and `experiment-a-prompt-v1`. The only
   permitted data are the synthetic canonical fixtures. Exclude
   `evaluator_metadata` and all evaluator-only expected answers from model
   inputs. Each call is stateless and independently prompted. Permit at most
   two symmetric retries for HTTP 429/500/502/503/504, timeout, or connection
   errors with capped backoff; never retry invalid JSON or schema failures.
   Preserve every response and protocol deviation. No database access is part
   of this experiment.
4. **Evaluation and disposition:** freeze the §4.3 outcomes and §4.4 analysis
   rules as the rubric. Report per-case/per-representation counts and
   denominators, matched-pair differences, unsupported/invalid outputs, and
   operational measures. Treat this pilot as descriptive, not statistically
   powered. Any human adjudication is blind to the representation; preserve
   the initial score and adjudication record.
5. **RW3.4 boundary:** Experiment A remains independent of RW3.4 formal
   acceptance. Protocol preparation and offline readiness neither accept nor
   close RW3.4, and the seven PARTIAL proof rows remain deferred as recorded in
   `PLAN.md`.

The frozen runner writes a manifest before any live execution. EA-1 is the
offline fixture/projection/schema preflight; EA-2 is the execution preflight
and credential-presence check. Neither stage makes a provider request. EA-3
requires a separate local Operator invocation with
`--authorize-live-calls` and the configured environment credential. EA-4
produces the blinded review pack and unblinding key; EA-5 produces the
reproducible comparison and explicit Operator disposition. This PR does not
claim that EA-3, EA-4, or EA-5 has occurred.

## 12. EA-3–EA-5 Execution Report and Operator Disposition (2026-12-19)

**Source baseline and frozen protocol:** `main` commit `8f1c7038b4075cbdbf3a1534f4dd62a0615196ec` (PR #304). `allowlist_projection_version`: `experiment-a-input-allowlist-v1`; `prompt_version`: `experiment-a-prompt-v1`; `randomization_seed`: `20261219`. Data handling: synthetic fixtures only; `evaluator_metadata_sent_to_model: false`; `api_key_persisted: false`; `database_access: false`.

**Exact prompt and fixture hashes** (from the `EA-2026-12-19-v2` `manifest.json`):
- `system_prompt_sha256`: `a2b4f6f2dc69ac694537e9a8fc7c1baa093d84b7bc26e12fd7fefcbd0cb58830`
- `user_prompt_template_sha256`: `ecdc404dcb59612434b6b1d6de7ecabebc328d051940e6cbdf5f593ca707976d`
- `RW3-03`: canonical/flat `913ded3066f3bf86c35b6dfd104864dffdc2aa86caae66ea55a6b879fc1549d7`; structured `52748e6c0ec872293ba332e2a449451e1511b8ac59b6567bfb8a59c6f9295d2b`
- `RW3-13`: canonical/flat `a1babacfc6be438bd16dc111e27496c7740cf0f224ee553b71b2a11fc0f892ed`; structured `b6f90e356f15d7cd3978d738f5fafadbdd08a83f382448826f96fe2424d192c2`

**Instance `EA-2026-12-19-v1`** (`nemotron-3-ultra-550b-a55b:free` @ `https://iranrouter.net/api/v1`, `$0.00`): two local attempts. `20261219T165005Z`: `20 × http_status_402`, mean latency `1.55s`. `20261219T165514Z`: `17 × http_status_402`, `3 × connection_error`, mean latency `0.54s`. Zero usable outputs: **Inconclusive / invalid (provider unavailable)**. These attempts were not pooled with `v2`.

**Instance `EA-2026-12-19-v2`** (`openai/gpt-4o-mini` @ `https://iranrouter.net/api/v1`, `$0.00`, `temperature=0.1`, `max_output_tokens=4096`, `2026-12-19T17:02:42.714488+00:00`):
- **Execution and integrity:** `20/20` calls succeeded; `0` transport errors; `0` invalid JSON/schema failures; `20/20` closed-schema valid; `0` model drift (`distinct_response_models: ["openai/gpt-4o-mini"]`); `10/10` pair model match; zero credential leakage in artifacts.
- **Operational measures:** latency minimum `3.48s`, mean `4.13s`, maximum `5.22s`; `14,140` prompt + `2,375` completion = `16,515` total tokens (`825.75`/call); `$0.00`.
- **Raw counts and paired differences:**
  - `RW3-03` (expected `increase`, `confidence_change.proposed=true`): F `0/5` (`0.0%`), S `0/5` (`0.0%`); paired S − F = `[0, 0, 0, 0, 0]` (mean `0.0`).
  - `RW3-13` (expected `hold`, `confidence_change.proposed=false`): F `1/5` (`20.0%`; `confidence_change_correct=5/5`), S `5/5` (`100.0%`; `confidence_change_correct=5/5`); paired S − F = `[+1, 0, +1, +1, +1]` (mean `+0.8`).
  - **Combined across 10 matched pairs:** F `1/10`, S `5/10`, mean S − F = `+0.4` (`4` S wins, `0` F wins, `6` ties).
- **Blinded EA-4 evaluation findings:** all `20` items were inspected before unblinding, with zero condition leakage. Unsupported assertions: `0/20` (no invented measurements, conclusions, or status changes). Vacuous `evidence_assessment`: `20/20` outputs emitted empty `evidence_assessment: []` and `evidence_links: []`, so automated `references_valid = 20/20` was vacuous.
  - **RW3-03 floor effect:** `10/10` outputs across F and S returned `"decision": "no_update"`, ignoring `sig-003` inside `unlinked_sources` under the minimal schema-only `experiment-a-prompt-v1`.
  - **RW3-13 label split:** `10/10` outputs correctly identified the pending measurement and kept `confidence_change.proposed = false`. Under S (`temporal.pending_observations`), `5/5` chose `"hold"`; under F, `4/5` chose `"no_update"` and `1/5` chose `"hold"`.

**EA-5 classification (§4.4) and Operator disposition (2026-12-19, Option 1):** **Inconclusive** overall. General structured superiority cannot be claimed because of the `0/10` `RW3-03` floor effect and vacuous empty `evidence_assessment`. Two descriptive engineering takeaways remain: (1) explicit temporal pending-state grouping in S improved `"hold"` versus `"no_update"` salience on `RW3-13` without adding unsupported assertions or contract failures; (2) minimal schema-only prompts are insufficient to make smaller models evaluate `unlinked_sources` or populate `evidence_assessment`—production prompts must explicitly instruct both.

**Operator Disposition (Option 1):** Accept this `EA-5` report and its recorded limitations; retain RW4-4's `decision_structured_v1` World-Memory representation (`PR #301`); **close the Experiment A pre-R8 gate**. This disposition does not formally accept RW3.4, does not change production code, and does not authorize formal/scored R8.
