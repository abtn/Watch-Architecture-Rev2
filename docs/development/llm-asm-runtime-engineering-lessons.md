# External runtime-engineering lessons from llm.asm

**Document class:** Supporting research note; non-normative  
**Prepared:** 2026-12-04  
**Watch source baseline:** `main` at `123a942dbfe6ead5481b0b87f0fc0c5cc1a35129`  
**External source baseline:** `alesha-pro/llm.asm` at `2e5203d79786854dc5388ff23b22050958cd31f4`  
**Disposition:** Recommendations for future design consideration. This document does not amend an accepted ADR, invariant, Task contract, milestone, or implementation authorization.

## 1. Purpose and conclusion

This note records the useful runtime-engineering ideas found in Phase 02 of [`alesha-pro/llm.asm`](https://github.com/alesha-pro/llm.asm/tree/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os), and investigates how they could fit Watch's existing architecture and delivery sequence.

Phase 02 is a small bootable x86-64 operating system that loads and runs a language model directly on hardware or under QEMU/KVM. It is not a persistent team system, an evidence store, or a general multi-user inference service. Its strongest transferable ideas are resource and state separation, on-demand working-memory allocation, and explicit runtime readiness.

**Overall recommendation:** retain A, B, and C as future Worker-host/runtime design principles. Retain D and E as future observability and verification guidance. Reuse Watch's existing Task, Context, provider, budget, and commit mechanisms rather than introducing a second runtime or an independent memory/authority model.

| Finding | Lesson | Watch disposition |
|---|---|---|
| A | Share immutable model resources; isolate mutable per-invocation state | Strong conceptual fit. Apply if/when Watch operates a local model runtime; preserve the existing Task-bound Context contract now. |
| B | Allocate working resources on demand and reclaim them explicitly | Useful for a future local inference capacity layer. Existing Task cost accounting is not a substitute for RAM/VRAM capacity management. |
| C | Report explicit readiness and bounded capabilities | Useful future Worker-host interface. Capability reporting must never become authorization. |
| D | Measure inference phases separately | Future operational utility. Begin with timings the current provider actually exposes; do not invent prefill/decode or time-to-first-token metrics for a non-streaming API. |
| E | Verify execution against independent references | Strong testing principle. Apply deterministically to Watch's application contracts and differentially to any future local inference implementation; do not demand identical outputs across unrelated probabilistic providers. |

## 2. Review boundary and source evidence

The external review is pinned to commit `2e5203d79786854dc5388ff23b22050958cd31f4` (the repository's `main` revision reviewed on 2026-12-04). The most relevant source files are:

- [Phase 02 README](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/README.md) — purpose, session semantics, paged KV-cache, readiness command, build/run path, and reported performance.
- [kernel.asm](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/kernel.asm) — session save/restore, command handling, and model execution.
- [runtime.asm](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/runtime.asm) — physical-memory selection, bump allocation, and zeroing.
- [smp.asm](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/smp.asm) — CPU startup and inference-work distribution.
- [boot.asm](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/boot.asm) — CPU feature checks, paging, and boot transition.

This is a source/documentation review. The kernel was not built or booted as part of this work, and upstream benchmarks were not independently reproduced. Performance numbers in the external README remain author-reported measurements.

## 3. What Phase 02 does

Phase 02 boots a bare-metal x86-64 kernel and runs Qwen inference without Linux or Windows underneath. It initializes CPU features and paging, identifies usable physical memory, loads model weights from a boot module, initializes its inference workspace and KV-cache, starts additional CPU cores, and provides an interactive console.

The relevant design choices are narrower than the operating-system implementation:

1. **Read-only model sharing:** model weights are bound directly from the loaded model module and shared by sessions.
2. **Private session state:** each optional chat session has its own saved context, scratch/workspace state, and KV-cache block table.
3. **Shared cache capacity:** sessions obtain KV-cache blocks from a shared pool on demand. A session's block table identifies its own logical-to-physical allocation.
4. **Explicit cache reclamation:** clearing/resetting a session returns its KV blocks to the pool; blocks are zeroed before reuse. Context-full handling also has an explicit reset/shift policy.
5. **Explicit runtime status:** `/status` emits a versioned readiness record with model readiness, active CPU count, and context usage/capacity.
6. **Bounded low-level parallelism:** CPU workers divide mathematical operations and synchronize through a purpose-built spin barrier.

The README limits the optional console to at most four sessions and explicitly says that session switching is not user authentication or simultaneous network access; inference is serialized on the console. That limitation matters: the session mechanism is a useful resource-isolation example, not a production multi-tenant security design.

A further qualification: the OS uses a bump allocator for general scratch allocations, and its bare-metal `sys_munmap` is a no-op. The explicit reclamation mechanism applies to the paged KV-cache pool, not to every allocation. Watch should copy the lifecycle discipline, not assume the whole allocator is a general-purpose reclaiming memory manager.

## 4. A — Shared immutable resources and isolated working contexts

### External pattern

Phase 02 shares the loaded model weights read-only across sessions while keeping mutable conversation state and KV-cache mappings private to each session. Its session save/restore routines run only from the console while inference is not in flight; swapping the global active context during an SMP dispatch would race with workers reading that context.

This is a clear separation between:

- expensive, reusable, immutable model resources;
- mutable state belonging to one active conversation/inference context;
- shared capacity from which private context allocations are made.

### Existing Watch alignment

Watch already has the more important application-level form of this separation:

- INV-01 says workers coordinate through durable records, not a shared conversation transcript.
- RW-3 assembles a bounded Context for one Task attempt, stores it as an immutable Snapshot, and records its identity in a Task-attributed Event.
- `UpdateThreadContextAssembler.verify_context()` reloads the durable Context and checks the Task, attempt, Event, Snapshot reference, and content hash before provider use.
- The generation receipt and proposal fingerprint bind the model result to that exact Context identity.
- The `GenerationProvider` interface is structurally replaceable; provider implementation is separate from durable Task and memory authority.

This is already the correct Watch-level interpretation of private working context. A Task Context is not a chat session that may be carried forward as an implicit memory source. A later Task assembles its own Context from current eligible canonical records and accepted projections.

### Recommended future application

If Watch later runs local models in a shared host process, use one loaded, version-pinned model instance for multiple bounded invocations where the backend supports it. Keep each invocation's mutable state private:

- private prompt and generation state;
- private KV-cache or equivalent attention state;
- private cancellation/deadline state;
- private Task/attempt identity and usage accounting.

Model artifacts and weights may be shared read-only only when their identity is pinned by provider, model, revision/content hash, tokenizer, and relevant runtime/quantization configuration. Do not copy model weights into each Task's scratch area.

Any reusable inference cache must be treated as derived execution state, not canonical memory. Its key and access boundary must prevent cross-Team or cross-policy reuse. A cache entry must not make one Task's prompt, output, or private Context visible to another Team. Reusing the loaded model is not permission to reuse prior conversation state.

### Fit and constraints

- **No new Watch memory entity is justified.** Continue to use the existing Task-attempt Context Snapshot/Event and canonical source records.
- **No persistent transcript or cross-Task chat-history mechanism should be added.** It would conflict with INV-01.
- **No cache is authoritative.** Rebuild or evict it without changing durable Watch records, consistent with INV-11.
- **No session context may be swapped while an inference call is using it.** A future local backend must provide its own safe per-request context ownership and concurrency semantics.
- **No cross-Team sharing of mutable state.** Shared read-only model bytes are materially different from sharing prompts, KV-cache blocks, retrieved evidence, or worker state.

**Recommendation:** carry A into a future local-generation provider/Worker-host design. For the current hosted-provider and deterministic-fake paths, retain the existing Context isolation contract; there is no immediate implementation change.

## 5. B — On-demand allocation and explicit resource reclamation

### External pattern

Phase 02 divides KV-cache into fixed-size blocks, maps blocks as a conversation grows, and returns them to a common pool when the session is cleared or reset. Allocation failure is explicit; it does not silently overwrite another session's context. Reused blocks are zeroed before reuse.

The useful pattern is:

1. estimate or bound the required resource;
2. acquire only the capacity needed for the current operation;
3. keep ownership tied to the session/invocation;
4. release it at a defined lifecycle boundary;
5. report exhaustion as a controlled failure;
6. ensure a failed or repeated operation cannot release another owner's resources.

### Existing Watch alignment and gap

Watch already has bounded Task execution and model-spend accounting:

- Task budgets and attempt limits are part of the durable Task contract.
- `TaskGenerationCostService` reserves a maximum generation cost against the Task under the Task-row lock before a model call.
- Actual provider usage is reconciled to that reservation.
- If the provider call's outcome is unknown, the full reservation remains accounted for rather than being optimistically released.
- The RW-3 worker applies a bounded execution deadline and provider timeout.
- `generation.py` has a small process-wide DNS resolver concurrency bound.

These mechanisms are not a memory manager. The cost reservation controls money/token exposure; the DNS semaphore bounds one network setup resource. Neither accounts for a local model's RAM, VRAM, loaded weights, KV-cache capacity, or simultaneous inference slots. Watch does not currently implement a general local-model memory/cache pool.

### Recommended future application

For a concrete local inference backend, introduce a provider-local capacity boundary rather than a second Task runtime. It should bound only resources the backend can actually measure or enforce, for example:

- maximum concurrent generations;
- maximum active context tokens or cache blocks;
- model-specific memory/VRAM budget;
- maximum prompt and output sizes;
- a bounded wait or immediate capacity-exhaustion result.

A safe invocation lifecycle would be:

`validate request → estimate → acquire capacity → execute → reconcile usage → release attempt-local capacity`

The acquire/release pair must cover success, provider error, timeout, cancellation, and recovery from an interrupted attempt. Release must be idempotent and owned by the invocation that acquired the resource. If the inference engine process exits, its process-owned allocations disappear with it; a separately managed remote engine needs its own lease/recovery protocol.

Keep two different ledgers conceptually separate:

- **Task spend accounting:** existing durable `TaskGenerationCharge` and its reservation/reconciliation rules.
- **Ephemeral compute capacity:** local slots, cache blocks, and memory held only while the invocation needs them.

Do not persist every cache-block allocation as a Watch business record. A process-local semaphore or provider-managed queue is sufficient for a single process. Cross-process or multi-host capacity requires an explicit host/engine ownership and recovery design; a process-local semaphore cannot prove global capacity. Only if that deployment need is demonstrated should a durable lease or shared capacity coordinator be considered.

Database transactions and canonical Thread/Hypothesis locks must not be held across long-running model inference just to reserve physical memory. Capacity admission belongs at the execution/provider boundary. Database locking remains governed by TaskRuntime and the accepted RW-5 order.

**Recommendation:** preserve B as a future local-runtime requirement, but do not add a generic allocator, KV-cache table, capacity lease, or scheduler now. First choose a local inference deployment and measure the actual contention or memory-exhaustion problem.

## 6. C — Explicit Worker readiness and capability reporting

### External pattern

The `/status` command returns a versioned machine-readable readiness record. Its value is not the console command itself; it makes runtime state inspectable rather than requiring an operator to infer readiness from a running process or banner.

The external record includes model readiness and context/capacity facts. It is not an authentication mechanism or a declaration that the OS can safely serve arbitrary clients.

### Existing Watch alignment and gap

Watch's provider and Task boundaries already validate some configuration and runtime constraints:

- `GenerationProvider` defines a common generation interface and identifies its provider.
- `CloudflareWorkersAIConfig` validates the supported provider/model, endpoint, timeout, and output-token bounds.
- `TaskGenerationCostService` validates the operation, Task type, write scope, provider/model/pricing pins, and budget.
- The RW-3 Worker rejects a live provider and accepts only its deterministic test provider while live-provider authorization is closed.
- The current `TaskDispatcher` is deliberately narrow: it dispatches the supported `ingest_source` path, not an arbitrary catalogue of Workers.

The inspected code does not provide a general Worker capability registry or an end-to-end production Worker-host composition/readiness service. Provider identity and request validation are present, but that is not the same as a unified statement of what a deployed Worker can currently execute.

### Recommended future application

When more than one real Worker/provider or a local inference host needs operational selection, define a small, versioned, read-only readiness/capability report. Candidate fields for design discussion:

| Field | Purpose |
|---|---|
| `schema_version` | Explicitly version the report contract. |
| `worker_id` / `provider_id` | Identify the configured adapter/Worker implementation. |
| `provider_revision`, `model_id`, `model_revision` | Pin the executable/model identity; include tokenizer/quantization/runtime identity when relevant. |
| `state` | Distinguish `starting`, `ready`, `degraded`, and `unavailable`. |
| `supported_operations` | Identify the bounded operation types the implementation supports. |
| `input_limit`, `output_limit`, `context_limit` | Report hard technical limits, not policy grants. |
| `parallelism_limit` / `capacity_available` | Report current or configured capacity where it can be measured. |
| `streaming` and other protocol features | Report adapter behavior that affects instrumentation or consumers. |
| `tool_scope` / `network_scope` | Describe the adapter's configured external surface for audit and host checks. |
| `checked_at`, `reason_code` | Make staleness and bounded unavailability diagnosable without exposing secrets. |

This report has four distinct roles that must not be conflated:

- **Liveness:** is the process reachable?
- **Readiness:** can it accept the supported operation now?
- **Capability:** what bounded technical operations and limits does it implement?
- **Authorization:** may this particular Task/Team/Operator use it for this operation?

The first three are operational facts. The fourth remains governed by trusted host identity, Control Room/Task creation, TeamPolicy, Task write scope, budgets, and application validation. A Worker cannot grant itself access by advertising a capability. A capability report must not create Task types, grant tools, widen network access, or bypass a provider/model authorization gate.

Start with in-process configuration validation and a host-facing readiness endpoint/report when a real composition root exists. Do not introduce a durable Worker registry or database table unless operators need historical capability inventory or multi-host coordination that cannot be handled by configuration and health checks.

**Recommendation:** C is the most broadly reusable future idea, including for non-local providers. Defer its implementation until Watch has an authorized, concrete Worker-host integration or more than one live Worker requiring selection. Do not build a speculative registry.

## 7. D — Inference performance instrumentation for future utility

### External lesson

Phase 02 reports boot-to-ready, prompt prefill throughput, decode throughput, context use, and hardware/concurrency characteristics separately. The useful lesson is to identify where time and capacity are spent rather than report only one end-to-end number.

### Existing Watch instrumentation

The current generation result includes elapsed request time, model identity, token usage, and a request identifier. The generation-cost path durably records provider/model/pricing pins, reserved and reconciled usage, and unknown-call treatment. The provider implementation inspected for this review is a single-request, non-streaming Chat Completions adapter.

That means Watch can potentially report provider round-trip time and prompt/output usage for the current adapter. It cannot truthfully report internal prompt-prefill time, token-by-token decode throughput, or time to first streamed token from a non-streaming response that exposes no such timing.

### Future metrics

When operational monitoring is in scope, consider the following, recording only values the runtime can observe:

- Task queue/admission wait;
- Context assembly and verification duration;
- capacity-acquisition wait and capacity-exhaustion count;
- provider request round-trip duration;
- prompt and completion token counts;
- estimated versus reconciled spend and unresolved/unknown reservations;
- retry and timeout counts by safe reason code;
- cache hit/miss and allocated/released cache capacity, if a local engine exposes them;
- time to first token, prefill rate, and decode rate only for a streaming/local engine that exposes the relevant boundaries;
- peak resident RAM/VRAM and active invocation count where measurable.

Use monotonic clocks for durations. Aggregate by provider/model revision, operation, and bounded time window. Avoid prompt text, raw model output, reasoning traces, credentials, or other sensitive Context in metrics. Metrics are operational projections, not business truth and not substitutes for Task-attributed Outcomes or Events. Do not add schema or event volume merely to preserve every timing sample.

A first implementation, when justified, can wrap existing provider/context boundaries with monotonic timers and export aggregate metrics. Persist only the minimal receipt metadata needed for cost/replay contracts; send high-cardinality measurements to an operational metrics sink if one is selected.

## 8. E — Verification discipline for future utility

### External lesson

The repository compares its inference engine with reference implementations, checks numerical behavior, validates token output across core counts, and tests malformed model artifacts. This is a strong engineering discipline for low-level inference optimization.

### Translation to Watch

Watch's system-level correctness is different from numerical inference parity. Its model workers are probabilistic; two providers or model revisions are not expected to return identical prose. The deterministic guarantee belongs primarily to the application boundary.

For existing and future Workers, verification should establish:

- invalid, malformed, stale, cross-Team, and out-of-scope Context is rejected before provider use;
- provider/model identity, request limits, deadline, and Task budget are pinned and enforced;
- unknown provider-call outcomes retain conservative cost accounting;
- replay does not repeat durable commits or duplicate evidence;
- Task-attempt/Context/receipt/proposal identities remain consistent through interruption and recovery;
- resource acquisition is bounded and every success/failure/timeout/cancellation path releases only the capacity it owns;
- readiness failure and capacity exhaustion are classified without creating business success;
- deterministic fake-provider tests exercise application validation, rejection, commit, and replay independently of live model output.

For any future local inference implementation, add a separate differential suite against a pinned reference model/runtime. Depending on the claimed optimization, compare tokenizer IDs, selected logits within a declared numeric tolerance, greedy token sequences, and output consistency across thread counts. Record model/weights hash, tokenizer, quantization, compiler/runtime, hardware, and thread configuration. Exact parity may be appropriate for a specific greedy/reference contract; it must not be generalized into a requirement that unrelated providers produce identical natural-language output.

Keep the two testing layers separate:

1. **Watch contract tests:** prove the same application-level invariants with deterministic fakes and database-backed fixtures.
2. **Inference implementation tests:** prove the numerical/performance claims of a particular local engine against a pinned reference.

Benchmarks should disclose cold/warm state, model and quantization, context/prompt/output sizes, concurrency, hardware, and percentile distribution. A high token-per-second result without those conditions is not a reliable comparison.

**Recommendation:** adopt E as a verification philosophy, not as a requirement to reproduce Phase 02's Assembly kernel or its benchmark suite.

## 9. Fit to Watch's delivery path and recommended sequencing

### Historical research baseline

The source inspection and Watch implementation comparisons in §§3–8 were performed against Watch `main` at `123a942dbfe6ead5481b0b87f0fc0c5cc1a35129` (the PR #282 merge commit). That is an intentional, reproducible research baseline, not a claim that the repository remains at that state. The external `llm.asm` source remains pinned independently to `2e5203d79786854dc5388ff23b22050958cd31f4`.

The implementation observations in this note should therefore be read as findings about that reviewed Watch snapshot. The following reconciliation updates the project-level implications without silently rewriting the historical source review.

### Post-review Watch reconciliation (2026-12-05)

The current Watch `main` head is `de7a59896e1f74b935395905c7f7bb9190b47dd1`, following these relevant documentation milestones:

- PR [#283](https://github.com/abtn/Watch-Architecture-Rev2/pull/283) reconciled the independent physical-design findings and merged at `68344b54e705b82121cec8de4be5c27251b2f462`.
- PR [#285](https://github.com/abtn/Watch-Architecture-Rev2/pull/285) recorded the D4.2 Signal-lock decision and F3 guard specification, then merged at `de7a59896e1f74b935395905c7f7bb9190b47dd1`.
- The Operator accepted D4.2 Option A: receipt and finalization acquire the complete parent-Signal set individually in ascending ID order using `FOR SHARE`, after the canonical sorted Hypothesis locks. Finalization first re-derives candidate/evidence Signal-ID membership from locked domain inputs and compares it with the receipt's exact set before acquiring Signal locks or reading KnowledgeChunk projections. This is a D4.2-specific extension; it does not change RW-5's canonical helper order.

These are design/documentation decisions, not physical proof or implementation authorization. The RW4-1B physical contract remains **NOT READY**: F1 is partially delivered/open; F2 remains OPEN/BLOCKING; F3's guard and F4's ORM refresh behavior still require physical/concurrency proof. D4.2 Signal-lock placement is decided, but the KnowledgeIndexService interleavings and protection against direct KnowledgeChunk DML bypass remain unproven. The exact current status and authorization continue to belong to [PLAN.md](../../PLAN.md), not this research note.

The research recommendations A–E remain useful as future engineering principles, but none changes the current delivery gates:

- **A — shared immutable model resources/private invocation state:** remains a future local-runtime/provider-host design principle. It does not justify persistent cross-Task conversation memory or shared mutable Context.
- **B — bounded capacity and reclamation:** remains conditional on a concrete local inference deployment and measured RAM/VRAM, KV-cache, or concurrency constraints. Existing Task spend accounting remains a separate concern.
- **C — readiness/capability reporting:** remains useful when a real Worker-host composition boundary or multiple selectable Workers exist. It must remain observational and cannot grant authorization.
- **D — phase-level instrumentation:** use only timing and usage boundaries the selected provider/runtime actually exposes. Do not claim prefill, decode, or first-token metrics from a non-streaming adapter.
- **E — verification discipline:** continue deterministic tests for Watch application contracts; use a separate pinned-reference differential suite only for a concrete local inference implementation.

### Recommended adoption sequence

1. **Do not insert local-model runtime work into the active Full Design or RW foundation sequence.** Preserve the current RW-4/RW-5 gates and use `PLAN.md` for the live next action.
2. **Require a concrete deployment decision before implementing A/B/C.** Identify the provider/engine, process and host topology, model and tokenizer revisions, hardware/resource constraints, authentication boundary, and intended Task workload. A local inference runtime is not an implied Watch requirement.
3. **If that deployment demonstrates a need, design the smallest provider/host boundary.** Start with private invocation state and bounded capacity; add a read-only readiness/capability report only where an operator or dispatcher has a real selection/diagnostic need. Preserve the existing TaskRuntime and Task Context Snapshot model.
4. **Instrument a defined operational question.** Start with provider round-trip, queue/admission wait, Context assembly, and existing usage/cost data. Add prefill/decode/first-token measurements only when the runtime exposes those phases.
5. **Verify the correct layer.** Prove Watch authorization, Context isolation, budget, replay, and commit contracts with deterministic application/database tests. Separately prove local-engine numerical and performance claims against a pinned reference.
6. **Seek separate review and explicit authorization for each implementation slice.** Any live provider, host authentication, network/tool scope, persistence, or schema change must pass its own existing decision and security gates.

The smallest plausible future step, if justified by a real host deployment, is a read-only readiness report plus observable bounded capacity at the provider/host boundary. A shared model pool, block-based KV-cache, durable capacity lease, Worker registry, or second scheduler should be introduced only when a selected engine and measured deployment evidence demonstrate that the simpler boundary is insufficient.

This research does not alter the separately bounded R8-ready internal-testing scope (CG-01 + C-01), authorize local-model execution, or change the principle that **Workers propose; application code validates; the system commits**.

## 10. Explicit non-goals and safeguards

This recommendation does not propose:

- porting the bare-metal kernel, bootloader, x86 paging, APIC/SMP implementation, Assembly inference engine, or low-level drivers into Watch;
- replacing Python/PostgreSQL or the ordinary TaskRuntime;
- introducing a second scheduler, dispatcher, task state machine, or model-owned coordinator;
- adding persistent chat transcripts or cross-Task conversation memory;
- making KV-cache, embeddings, summaries, metrics, or readiness reports authoritative memory;
- treating session separation or a capability report as Team isolation, user authentication, or permission to access data/tools;
- introducing a generic memory allocator, durable capacity leases, Worker registry, new Task type, new Event vocabulary, database schema, or migration without a demonstrated requirement and separate design/authorization;
- enabling a live provider call or expanding the accepted R8-ready test scope.

The core Watch authority rule remains unchanged: **Workers propose; application code validates; the system commits.** Hardware/runtime capability can constrain what a Worker can do, but it cannot enlarge what Watch has authorized it to do.

## 11. References

### External project

- [Repository at reviewed commit](https://github.com/alesha-pro/llm.asm/tree/2e5203d79786854dc5388ff23b22050958cd31f4)
- [Phase 02 README](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/README.md)
- [Phase 02 kernel/session code](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/kernel.asm)
- [Phase 02 runtime allocator](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/runtime.asm)
- [Phase 02 SMP worker pool](https://github.com/alesha-pro/llm.asm/blob/2e5203d79786854dc5388ff23b22050958cd31f4/02-baremetal-os/smp.asm)

### Watch at the reviewed source baseline

- [Architecture](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/docs/architecture.md)
- [Invariants](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/docs/invariants.md)
- [Task specifications](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/docs/tasks.md)
- [Current development plan](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/PLAN.md)
- [RW-3 design and acceptance](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/docs/development/rw-3-design-and-acceptance.md)
- [Generation provider contract](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/core/generation.py)
- [Task generation cost accounting](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/core/generation_cost.py)
- [RW-3 Context assembler](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/core/update_thread_context.py)
- [RW-3 Worker boundary](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/core/update_thread_worker.py)
- [Current narrow dispatcher](https://github.com/abtn/Watch-Architecture-Rev2/blob/123a942dbfe6ead5481b0b87f0fc0c5cc1a35129/core/dispatcher.py)
