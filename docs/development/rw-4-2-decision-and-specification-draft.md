# RW4-2 — Trusted Task boundary and canonical identity

**Status (2026-11-27):** D1 and all six D2 decisions remain accepted. D1 existing-writer centralization is implemented and merged by PR [#207](https://github.com/abtn/Watch-Architecture-Rev2/pull/207) (including correction #208); D2 canonical Task identity schema is implemented and merged by PR [#203](https://github.com/abtn/Watch-Architecture-Rev2/pull/203), migration `0020_rw4_task_identity.py`. D3-A/B/C and D4.1/D4.1a/D4.2/D4.3, D5.1–D5.4, and D6.1–D6.6 remain accepted. D4's policy shape is frozen, while canonical Team/hash persistence design, measured matcher thresholds/margins/bounds/query cost, score serialization, and actual v1 matching-pin values remain open evidence/design gates. The triage creator and its runtime request validation/replay/concurrency proofs remain unimplemented. This document is the Stage A specification; the exact request Event v1 contract and evidence split are reconciled in [the Stage A closure record](rw4-2-stage-a-contract-closure.md). Stage B implementation remains separately gated and unauthorized.

**Preparation baseline:** `main` after PR #187 squash merge `94563be9e551ebf73faee626d952e9b839b57946` (2026-11-25); PR #184 is the earlier D1/D2 proposal baseline.

**Authority:** `PLAN.md` remains the sole milestone/authorization status authority. Accepted D3 decisions are recorded in [issue #189](https://github.com/abtn/Watch-Architecture-Rev2/issues/189). This document is the bounded RW4-2 Stage A specification artifact. PR #187 records the accepted D1/D2 documentation reconciliation; neither this PR nor this document authorizes Stage B implementation.

## 1. Purpose and boundary

RW4-2 establishes the trusted host-to-application Task-creation boundary and the canonical identity/replay contract for one `triage_signal` operation over one Signal and one Team.

The intended boundary is:

```text
trusted host (authentication integration is a post-R8-test prerequisite)
    -> typed principal + exact Team/action grant
    -> Control Room (the single application authority for Task creation)
    -> immutable canonical triage_signal Task + one request Event
    -> existing TaskRuntime owns all later lifecycle transitions
```

The model is not involved in Task creation, identity selection, authorization, or request replay. This slice does not implement the triage decision/matcher or SignalDisposition persistence.

### In scope for this specification

- D1 Control Room as the single Task-creation authority, with a typed trusted principal and exact Team/action grant.
- D2 business, Task, request-provenance, and disposition identities.
- One narrow Task creator and its immutable request Event.
- Database-enforced canonical Task uniqueness, atomic creation, concurrency arbitration, replay, and conflict semantics.
- Exact Task envelope and immutable request pins, with accepted code-owned v1 ownership and actual values deferred to D4b.
- A requirement-to-test matrix for the creator/replay boundary.

### Explicitly out of scope

- SignalDisposition ORM/table, migration, uniqueness constraint, or lifecycle (RW4-1).
- Matching, duplicate classification, Thread selection/creation, or disposition commit (RW4-3).
- Dormant Thread reactivation and RW-5 decay implementation. RW4-2 Task-creator implementation depends on the separately authorized canonical RW-5 lock-helper implementation; this draft does not authorize or implement that helper.
- New scheduler, TaskDispatcher expansion, ingestion-triggered Task creation, routes, CLI, public API, or general-purpose Task factory.
- Production host authentication/composition root; the repository currently has no production host composition root.
- Model/provider invocation, embeddings, new projections, or matching configuration infrastructure.
- Changes to RW-3 `update_thread`, RW-2 Operator commits, or existing TaskRuntime lifecycle ownership.

## 2. Current source facts

The current ORM and application contracts establish the following:

1. `Task.id` remains the database primary key. Migration `0020_rw4_task_identity.py` adds nullable `Task.signal_id` and `Task.identity_version` mappings for canonical triage identity; non-triage Task types retain NULL identity fields. PR #203 delivered this D2 schema.
2. `Task.team_id` and `Task.policy_version` are constrained to a TeamPolicy version for that Team.
3. `Signal` has a UUID ID, domain, source type, origin URL, fetched time, content hash, and immutable Snapshot reference. It has no Team foreign key; ingestion derives Signal.domain from Team.domain.
4. Migration `0020_rw4_task_identity.py` adds the accepted PostgreSQL partial unique index for at-most-one `triage_signal_requested` Event per Task. That index does not prove Event existence or payload validity; atomic Task/Event creation and strict runtime replay validation remain Stage B requirements.
5. `core/operator_application.py` and the RW-3 `create_update_thread_task` flow provide a proven host-invoked adapter pattern: typed principal, exact Team/action grant, canonical identity, Task/Event atomic creation, deterministic Task ID, and replay validation.
6. The RW-3 identity namespace and key are specific to `update_thread` and its host idempotency UUID. They must not be reused for triage.
7. The production host composition/authentication boundary is absent. Watch-side validation of a supplied in-process principal is not proof of end-to-end authentication.

These are source observations, not acceptance of the proposed RW4 contract.

**Stage A migration and writer audit (2026-11-25; implementation reconciliation 2026-11-27):** [Task migration and existing-writer compatibility audit](rw4-2-migration-and-writer-compatibility-audit.md) records the original source audit and migration design. Its ten-producer inventory was implemented by D1 PR #207/#208; the D2 schema and locked zero-history migration guard were implemented by PR #203. The migration inspected the target database at migration time; this does not attest any separate persistent deployment. The triage creator remains unimplemented.

## 3. D1 — Trusted host invocation

### Accepted Operator decision (2026-11-24)

D1 is accepted with the following decisions:

1. **Single Task-creation authority:** the application Control Room is the only authority allowed to create/persist Tasks. Control Room is the logical application boundary/owner in this decision; this wording does not claim that a dedicated Control Room module or service already exists in the repository. Host-facing adapters and feature-specific entrypoints may request work, but they must delegate to a named Control Room operation. Workers, models, ingestion code, and feature modules must not create Tasks directly or introduce parallel Task factories. All supported Task-creation paths, including the ten inventoried production writers, must delegate to named Control Room operations. This is a conformance requirement of accepted D1, not an optional triage-only boundary. It does not require a new service/framework or change TaskRuntime lifecycle ownership; the concrete migration plan must preserve each caller's existing transaction and authorization semantics.
2. **Team eligibility:** only a Team whose persisted state is exactly `active` is eligible for triage Task creation or replay.
3. **Authentication timing:** the host remains responsible for authenticating the requester. Production host authentication integration is accepted as a required prerequisite, scheduled after the R8 test. It must be complete before production use; this decision does not claim authentication is implemented or authorize production use before it exists. The in-process principal remains forgeable by code inside the process.
4. **URL normalization:** broader URL normalization is deferred until after the R8 test. Until then, compare the persisted `origin_url` and `source_type` values exactly. The future minimal foundation should treat DNS hostname case as insignificant (for example, `Google.com` and `google.com` compare as the same host) while preserving scheme, port, path, query, fragment, and trailing-slash distinctions; `source_type` remains exact. This is a proposed narrow rule for the post-R8-test normalization work, not current behavior or implementation authorization.
5. **Policy selection:** use the greatest immutable `TeamPolicy.version` for the Team, resolved under the canonical Team lock. Missing, malformed, or unsupported greatest-version policy/source data fails closed; never fall back to an older version.

### Accepted adapter contract

The host invokes one narrow Control Room operation that requests triage for one Signal under one exact Team grant. The host selects the intended Team and supplies a typed principal with stable issuer/subject identity and an invocation-scoped Team/action grant. The request itself cannot supply authority or select a Team.

The host authenticates the requester and supplies a typed principal with stable issuer and subject identity and an exact Team/action grant. The host is responsible for deciding which Team grant to issue. The adapter must not infer authority from a Team ID, role, email, display name, or claimed identity in an untrusted request payload.

### Proposed adapter contract

Proposed operation name:

```python
create_triage_signal_task(
    principal: TrustedOperatorPrincipal,
    request: TriageSignalTaskRequest,
) -> TriageSignalTaskResult
```

Proposed request shape:

```python
@dataclass(frozen=True)
class TriageSignalTaskRequest:
    signal_id: UUID
```

The request deliberately has no Team ID, requester ID, Task ID, policy version, matcher configuration, or caller-selected identity. The trusted principal carries the exact Team/action grant. The adapter derives the Team from that grant and validates the canonical Signal against it.

Proposed action string: `triage_signal`.

The Control Room operation must:

1. Reject a missing, wrong-type, malformed, or unsupported principal before durable writes.
2. Validate stable issuer/subject identity using the existing canonical principal-identity rules; do not invent a second actor-identity encoding.
3. Require exactly one invocation-scoped Team grant for action `triage_signal`. The principal may hold grants for other actions; those are irrelevant. If more than one Team grant for `triage_signal` is supplied for this invocation, fail closed rather than choosing one. The host selects the intended Team and supplies that exact grant.
4. Load the canonical Signal and Team. Require both (a) `Signal.domain == Team.domain` using stored values and (b) the persisted `(Signal.origin_url, Signal.source_type)` pair to appear in the greatest-version immutable TeamPolicy's `rules["sources"]` allowlist, following ADR-0028. The greatest `TeamPolicy.version` is resolved under the canonical Team lock; there is no active-policy pointer. Domain equality alone is insufficient; an allowlist match alone is also insufficient. Until the separately gated post-R8-test URL-normalization work is accepted and implemented, compare the persisted URL and source type exactly. A request cannot override any of these values. If no policy exists, or the greatest-version policy/schema/source entry is malformed or unsupported, fail closed without falling back to an older version.
5. Require the Team state to be exactly `active`; fail closed for missing or any other Team state, or a missing Signal. Resolve and pin the applicable TeamPolicy version using the accepted creator/lock contract.
6. Independently authorize every caller before either creating a Task or resolving/replaying an existing canonical Task.
7. Create or resolve only the canonical `triage_signal` Task described in D2.
8. Return a typed result identifying the Task and whether it was newly created or replayed. It does not admit, execute, or finalize the Task.


### Control Room transaction contract (required for Stage A freeze)

The Control Room is the sole logical Task-creation authority, but it does not own the outer database transaction. Every named Control Room operation is session-bound: the caller supplies its active SQLAlchemy Session; the operation validates/authorizes, obtains the operation's required locks, writes the Task and any required Event, and flushes as needed. It must not create an independent Session, begin/commit/rollback a separate transaction, or commit/rollback the caller's Session. The outer workflow remains the transaction owner.

For triage creation, the Task and its triage_signal_requested Event are written in the same caller-owned transaction. They commit together or roll back together. A successful flush is not a durable commit. Any failure before the outer commit leaves neither row durable.

TaskRuntime follow-on creation must delegate through the corresponding named Control Room operation using the existing Session and the transaction that owns the originating Task's terminal/follow-on work. It must not open or commit a separate transaction; otherwise the originating Task finalization and its follow-on Task could become partially durable. This centralizes creation authority without transferring lifecycle authority away from TaskRuntime.

The same rule applies to all ten inventoried production writers. The named operations below are owned by the Control Room; the source components are callers and must delegate rather than retain a direct Task persistence fallback:

| Existing producer / caller | Control Room-owned operation | Required delegation boundary |
|---|---|---|
| `OperatorApplicationAdapter` update_thread path (currently exposed as `create_update_thread_task`) | `create_update_thread_task` | The adapter method becomes a delegating entrypoint; the persistence operation belongs to Control Room. Do not treat renaming the adapter method as satisfying D1. |
| LearningChange decision request in `OperatorApplication` | `create_approve_learning_change_task` | OperatorApplication delegates; Control Room owns Task persistence. |
| Operator update request in `OperatorApplication` | `create_operator_update_task` | OperatorApplication delegates; Control Room owns Task persistence. |
| Plan materialization in `PlanService` | `create_ingest_source_task` | PlanService delegates once per child Task inside its existing plan transaction. |
| TaskRuntime follow-on evaluation | `create_evaluate_outcome_task` | TaskRuntime delegates using its existing Session and transaction. |
| TaskRuntime Knowledge Quality follow-on | `create_assess_knowledge_quality_task` | TaskRuntime delegates using its existing Session and transaction. |
| TaskRuntime Knowledge Revalidation follow-on | `create_assess_knowledge_revalidation_task` | TaskRuntime delegates using its existing Session and transaction. |
| TaskRuntime Knowledge Lifecycle follow-on | `create_assess_knowledge_lifecycle_task` | TaskRuntime delegates using its existing Session and transaction. |
| `KnowledgeRevalidationService` task producer | `create_assess_knowledge_revalidation_task` | The service delegates to the same Control Room persistence operation as the TaskRuntime producer. |

The two Knowledge Revalidation producer workflows remain distinct; this contract does not consolidate or refactor their business workflows. They converge only at the shared Control Room-owned Task-persistence operation. These names make authority ownership explicit without freezing method signatures. Each operation preserves its caller's existing authorization, idempotency, Session, and transaction semantics. A new triage-only operation does not satisfy D1 while these other writers remain direct persistence paths.

Illustrative shape (not a required public API):

```python
with session_factory.begin() as session:
    result = control_room.create_triage_signal_task(
        session=session,
        principal=principal,
        request=request,
    )
```

The context manager owns commit/rollback. The Control Room operation must not call session.commit() or session.rollback(). A small logical module/facade is sufficient; no new service, generic factory, or framework is implied.

These are creation-time checks, not execution guarantees. Team status, domain/source eligibility, and policy may change while the Task is queued. RW4-3 must revalidate current Team eligibility and the Signal-to-Team source scope under the accepted RW-5 lock chain immediately before matching/commit. A Task that no longer qualifies must not be executed against stale authority.

### Trust limitation

The principal is an in-process trust contract, not a credential or an unforgeable runtime object: any code in the process can construct the Python value. D1 establishes a trusted-application-code boundary, not a database-enforced authorization boundary. The Control Room is the sole logical application authority that may persist Tasks; its named operations derive authority from the applicable trusted invocation and canonical database records. Host-facing adapters and all ten inventoried production Task producers must delegate to Control Room. Workers/models/feature modules and other application code are unsupported direct Task writers. Out-of-band SQL writers, manual database writes, and external host code are outside the supported threat model and must be operationally excluded; the current shared runtime database role does not cryptographically distinguish a Control Room INSERT from a direct SQL INSERT. If an unsupported writer inserts a valid-looking triage Task first, the current schema cannot prove its Control Room origin, and the Control Room must not describe that row as database-authorized merely because the trigger serialized it. The trigger below guarantees Team-lock participation only; it does not enforce D1 authority. Enforcing a database-role/function boundary would require a separately designed and reviewed deployment/role model and is not claimed here. Every supported operation receives the caller's active Session and leaves commit/rollback to the outer transaction owner. Request payload fields cannot supply or override Team, requester, role, or authority. Tests must prove forged/payload-supplied authority is ignored or rejected. No production host composition root currently exists, so Watch-side validation proves only the application-side contract, not end-to-end authentication. The host must authenticate before constructing/calling the adapter; this integration is required before production use and is scheduled after the R8 test.

### D1 non-goals

No login, token verifier, user store, RBAC framework, deployed Watch API/CLI, automatic ingestion trigger, scheduler, queue expansion, or TaskDispatcher change. No URL normalization is implemented in this stage; its narrow hostname-case rule is deferred until after the R8 test. The implementation plan must stage the existing-writer conformance work without changing RW-3 business behavior or TaskRuntime lifecycle ownership. D1 is not satisfied by adding only a new triage-specific Control Room method while the other production writers continue to persist Tasks directly.

## 4. D2 — Canonical identity and replay

### 4.1 Keep identities distinct

| Identity | Accepted definition | Purpose |
|---|---|---|
| Business identity | `(signal_id, team_id)` | One Team-specific triage result |
| Task identity | Deterministic UUIDv5 over canonical Team, Signal, `triage_signal`, and fixed identity version `triage_identity_v1`, under a dedicated RW4 namespace | One canonical Task for the pair in the first identity generation |
| Request provenance | One immutable Task-attributed request Event | Records who requested the first canonical Task and the immutable request basis |
| Disposition identity | Unique `(signal_id, team_id)` | One persisted disposition; implemented separately in RW4-1 |
| Execution identity | Existing Task ID plus TaskRuntime attempt/recovery state | TaskRuntime owns retries and lifecycle; attempts do not create new Tasks |

### 4.2 Canonical Task ID

**Operator decision (2026-11-24): ACCEPT; schema delivered by PR #203.** Use the deterministic UUIDv5 as `Task.id` itself, and separately require persisted identity components and a database unique constraint on `(team_id, signal_id, identity_version)`. The Task primary key arbitrates duplicate UUIDs; the tuple constraint prevents a second writer from assigning a different UUID to the same Team/Signal pair within the same identity generation. The original source audit found no `signal_id` or `identity_version` fields on Task and no such unique constraint (see §4.9); migration `0020_rw4_task_identity.py` now installs the accepted fields and constraints. The schema migration is merged; creator implementation remains separately gated.

The UUIDv5 namespace must be dedicated to RW4 triage and versioned in source/documentation. Accepted frozen namespace UUID: `383bbdde-37be-4895-8fb7-1afa196b5cf7` (UUIDv4 generated for this contract; once accepted, never regenerate or derive it). The canonical name must unambiguously encode, using canonical lowercase UUID text and a fixed documented delimiter/field order:

- fixed identity version `triage_identity_v1`;
- operation/task type `triage_signal`;
- canonical Team UUID;
- canonical Signal UUID.

The canonical name template is exactly `triage_identity_v1|triage_signal|team:<team-uuid>|signal:<signal-uuid>`, with lowercase canonical UUID text and no whitespace. The dedicated RW4 namespace UUID is a separate frozen contract constant; do not reuse the RW-3 `update_thread` namespace. Both constants must be recorded in the accepted spec before implementation. A golden test must pin the resulting UUID for fixed Team/Signal inputs so namespace or encoding drift fails visibly. The accepted golden vector is Team `00000000-0000-4000-8000-000000000001`, Signal `00000000-0000-4000-8000-000000000002`, expected Task ID `5b45ed53-a50f-51e8-ba81-ce52512aa922` under the accepted namespace above. The namespace, canonical name template, identity version, and golden vector are frozen D2 v1 constants.

The Task ID is independent of requester identity, policy version, matcher/embedding/chunking pins, Team revision watermark, and retry attempt. Pins belong in the request fingerprint and conflict on mismatch; they are not part of identity. Reusing the same Signal/Team pair in the first generation derives the same Task ID even if the caller or pins differ; identical pins replay, while changed pins return a conflict against that same canonical identity. Each caller must be authorized before either creation or replay, and an unauthorized caller must not learn whether the Task exists.

**Re-triage rule for the first release:** there is exactly one Task identity per `(signal_id, team_id, triage_identity_v1)`. A terminally failed or superseded Task continues to occupy that identity; ordinary retry/replay never creates a replacement. A changed policy or matching pin conflicts with the existing Task and does not create a second Task. This means a Signal/Team pair superseded after a legitimate matcher, embedding, or chunking change is not automatically reachable again under v1. The sanctioned future route is an explicitly Operator-approved `triage_identity_v2` generation, introduced only with a documented transition and new canonical identity input; it is not an automatic retry, replay, or re-triage path. The trigger for considering v2 is the first accepted matcher, embedding-space, or chunking change that makes existing v1 Tasks stale, or a separately approved need to recover from terminal failure. Until that approval and transition exist, the pair remains unavailable for another generation. Never mutate v1 semantics or silently create v2.

Because the deterministic ID is the Task primary key, concurrent inserts are arbitrated by PostgreSQL primary-key uniqueness. The PK alone does not prove that a row's stored semantics match its ID: every load/replay must recompute the expected UUID from the row's canonical Team, Signal, operation, and identity version, then compare it to `Task.id`. A mismatch fails closed and is never repaired in place. Application pre-checks alone are insufficient.

### 4.3 Immutable request Event

The winning Task-creation transaction writes exactly one request Event. Task and Event commit or roll back together. The accepted D2 #3 database guard is a PostgreSQL partial unique index on `events(task_id)` restricted to `type = 'triage_signal_requested'`; it enforces at-most-one request Event per Task. The atomic creation transaction establishes existence, and replay validation verifies exactly one valid Event.

Event type: `triage_signal_requested`.

Required payload fields (exact types, canonical representations, strict unknown-field rejection, hash preimages, and replay-equivalence rules are frozen in [RW4-2 Stage A contract closure](rw4-2-stage-a-contract-closure.md); Stage B must implement this contract without extending it implicitly):

- `schema_version`
- `task_id`
- `team_id`
- `signal_id`
- `signal_snapshot_ref`
- `signal_content_hash`
- `as_of` (the result of PostgreSQL `SELECT clock_timestamp()` captured after acquiring the canonical Team lock; application time, `now()`, and `CURRENT_TIMESTAMP` are prohibited)
- `team_revision_watermark` (captured under that same lock)
- `policy_version`
- `matcher_id`
- `matcher_version`
- `embedding_space_key`
- `chunking_version`
- `requested_by_principal` (canonical issuer/subject attribution)
- `request_fingerprint`
- `matching_pins` (the complete versioned pin object defined in §7)
- `matching_pins_hash` (SHA-256 of the canonical serialized `matching_pins` object)

The Event envelope supplies Event ID, Task ID attribution, type, and creation timestamp. Avoid duplicating envelope fields in payload unless the existing Event convention requires them; if duplicated, validate exact equality. The D2 partial unique index is already merged by PR #203 and enforces at-most-one request Event per Task; it does not prove that the Event exists or that its payload is valid.

The request fingerprint is SHA-256 over canonical compact UTF-8 JSON with a fixed domain tag and schema version. It binds canonical Team/Signal/Task identity, the selected policy version, the Signal snapshot/content identity, and all immutable matching pins (including the complete `matching_pins` object and its content hash). It excludes the fingerprint field itself, requester identity, raw database `as_of`, and the Team revision watermark. The latter two are immutable first-writer cutoff metadata captured under the Team lock; they are validated as part of the stored request Event and returned unchanged on replay, but a later replay attempt must not conflict merely because the current database clock or Team revision has advanced. The raw principal credential/token must never be stored. The matcher/embedding/chunking pins are explicitly not inputs to Task identity; they affect replay equivalence only.

The Event is immutable after creation. A later independently authorized caller with the same canonical pair and identical semantic pins resolves the same Task; it does not replace the first requester's provenance or append another request Event. Requester identity and first-writer `as_of`/Team revision metadata are excluded from semantic request equivalence; the stored provenance and watermark values are still validated and returned unchanged.

### 4.4 Atomic creation and concurrency

All steps below execute inside the caller's already-active SQLAlchemy Session and transaction. **The supported isolation level for every triage creator invocation is PostgreSQL READ COMMITTED.** Before the first Task/Team/Signal/policy data read, lock, or write, the operation must query `SHOW transaction_isolation` in that transaction and fail closed unless the result is exactly `read committed`. The outer transaction owner must start the transaction at READ COMMITTED; it must not attempt to change isolation after a transaction has begun. This check is mandatory even when the caller believes it configured the Session correctly. Existing repository workflows that use REPEATABLE READ or SERIALIZABLE must not invoke this operation in those transactions; they must call it through a fresh Session/transaction explicitly configured for READ COMMITTED, or wait for a separately reviewed higher-isolation protocol. The Control Room operation does not begin, commit, or roll back a transaction, create an independent Session, or retry by itself. The outer workflow/transaction owner controls transaction lifetime. Every bounded retry uses a fresh Session/transaction that independently passes this isolation check.

1. Verify that the caller supplied an active transaction and execute `SHOW transaction_isolation` before any application data read, lock, or write. Require exactly `read committed`; reject REPEATABLE READ and SERIALIZABLE before examining Task existence. Then validate the typed request and principal, resolve the exact Team grant and canonical Signal/Team identifiers, and derive the canonical Task UUID. Preliminary reads do not establish the policy/pin snapshot and must be revalidated under lock.
2. Perform a non-locking existence probe for that canonical Task ID only to select the lock path; it is not an authorization, consistency, or replay decision.
3. **If the Task already exists:** within the current caller-owned transaction, use the canonical RW-5 helper to lock Task `FOR UPDATE` first, then Team `FOR NO KEY UPDATE`. Reload both rows after both locks. Require the persisted Team state to be exactly `active`; a missing or non-active Team fails closed before the Task/replay result is disclosed or resolved. Then validate the Task identity, immutable request Event, original cutoff metadata, original policy pin, Signal/Snapshot/hash, and all matching pins. Replay validates the policy version stored on the original Task/Event; it does not substitute a newer TeamPolicy version. The replay path is read-only.
4. **If the Task does not exist:** within the current caller-owned transaction, use the canonical RW-5 helper's no-Task creator path to lock Team `FOR NO KEY UPDATE` first. No Task row exists at this point. Do not acquire Thread/Hypothesis locks because Task creation does not mutate those rows.
5. Under the Team lock, re-read the Task by canonical ID. If it is still absent, reload and revalidate Team status/domain, Signal source eligibility, the current immutable TeamPolicy, and the code-owned immutable matching-pin declaration. Fail closed if any value is missing, malformed, or no longer eligible. The Team status check must require exactly `active`.
6. If the Task appeared after the non-locking probe while this transaction waited for Team, do not lock Task after Team. Return a typed retry-required outcome without attempting replay in this transaction. This is the expected serialized race between supported Control Room creators: the database triage-insert trigger described below makes every triage Task INSERT acquire the same Team `FOR NO KEY UPDATE` lock before unique-index arbitration, even if a supported Control Room code path accidentally omits the application helper. The trigger does not make a direct-SQL writer supported or authorized; those writers are outside the trust boundary described above. The outer transaction owner must roll back the entire caller-owned transaction, release Team, and reinvoke the operation using a fresh Session and transaction; the new invocation then takes the existing-Task path and acquires Task → Team in the frozen order.
7. For a genuinely new Task, capture `as_of` by executing PostgreSQL `SELECT clock_timestamp()` after the Team lock is held, and capture the current Team revision watermark under that same lock. Store the returned `timestamptz` as immutable first-writer cutoff metadata. Application clocks, PostgreSQL `now()`/`CURRENT_TIMESTAMP` (transaction-start time), `Task.created_at`, and caller-supplied timestamps are not substitutes. RW4-3 later captures/revalidates a separate current watermark; it never overwrites this creation-time cutoff.
8. Derive the semantic request fingerprint from the validated identity, selected policy, Signal snapshot/content identity, and matching pins. Do not include the newly sampled `as_of` or Team revision watermark in replay-equivalence calculation.
9. Insert the pending Task with the exact Task envelope and no Objective/Plan/PlanAction links. A PostgreSQL `BEFORE INSERT FOR EACH ROW` trigger restricted to `task_type = 'triage_signal'` must acquire the referenced Team row `FOR NO KEY UPDATE` before the insert proceeds, and fail closed if the Team row is missing. The Control Room already holds this lock on the normal creator path, so the trigger is re-entrant in that transaction; its purpose is to prevent a direct/non-conforming SQL INSERT from bypassing Team serialization. The trigger is a narrow database lock guard only: it does not authorize the writer, validate the request, or replace the Control Room. A direct-SQL writer that wins the Team lock before a Control Room creator is an unsupported out-of-band writer, not a conforming Control Room race winner. The trigger serializes that insert but cannot attest its origin; because the current database role does not distinguish the caller, the Control Room cannot reliably distinguish a valid-looking direct-SQL row from a Control Room-created row. Such writes must be excluded by the trusted-application-code operational boundary and treated as an integrity incident if discovered. Do not claim the trigger prevents direct SQL creation or proves Control Room-only creation. The runtime database role must not own `tasks`, be a superuser, be a member of the table-owner/superuser role, or be able to alter the table/disable the trigger. PostgreSQL also requires `UPDATE` privilege on at least one Team column, in addition to `SELECT`, for an invoker to use `FOR NO KEY UPDATE`; do not grant broad Team-update rights solely for this trigger. If needed, use a narrowly owned `SECURITY DEFINER` trigger function with schema-qualified references and a fixed safe `search_path`, and review its owner/grants. Only the transaction that wins this insertion writes `triage_signal_requested`; commit Task and Event atomically through the outer transaction owner.
10. Use `INSERT ... ON CONFLICT (id) DO NOTHING RETURNING id` as the final Task-PK uniqueness guard. If the insert returns no row after the protected Team-lock recheck found no Task, do not issue a Task `SELECT` while holding Team (that would violate Task → Team lock order for replay). Return a terminal typed protocol/integrity failure; do not classify it as the ordinary retry-required race, do not retry it in a fresh transaction, and do not append a request Event. The database trigger in step 9 makes an ordinary triage INSERT participate in Team serialization; therefore a final PK conflict not already observed by the protected recheck indicates a broken/disabled lock guard, an unsupported writer path, or another integrity defect. Fail closed rather than adopting the row on a later invocation. Only the transaction that inserts the Task may insert the request Event.
11. Return replay only if the semantic request is identical. Preserve and return the winner's original `as_of`, Team revision watermark, and requester provenance. Missing, duplicate, malformed, cross-Team, or mismatched evidence fails closed. A losing transaction never writes another request Event.

**Bounded retry contract:** only the typed retry-required outcome from step 6 (a Task found by the protected post-Team-lock recheck) is retryable. The outer transaction owner may make at most three total invocations for one request (the initial invocation plus at most two fresh-transaction retries). Each such outcome requires rollback of the entire current transaction and a new Session/transaction before reinvocation; the Control Room never performs that rollback or loops internally. If the third invocation still returns retry-required, the outer owner stops and returns a typed terminal concurrency/retry-exhausted failure. The final PK conflict in step 10 is a distinct terminal protocol/integrity failure and is never retried. The owner must not commit a transaction that returned retry-required, retry indefinitely, or fall back to an unlocked read. Ordinary validation, authorization, inactive-Team, or semantic-pin conflicts are terminal and are not retried.

The lock order remains: existing-Task replay locks Task `FOR UPDATE` → Team `FOR NO KEY UPDATE`; first creation locks Team only because no Task row exists yet. The triage-only BEFORE INSERT trigger is a database backstop for Team-lock participation, not an application authorization mechanism. Real two-session PostgreSQL tests must prove (a) a direct triage INSERT that does not explicitly lock Team blocks behind a creator-held Team lock because the trigger acquires it, (b) the reverse ordering: an explicitly out-of-band direct-SQL insert acquires Team first and commits, demonstrating that the trigger serializes but does not attest Control Room origin; a later Control Room lookup cannot distinguish that row under the current shared DB role/schema, so the test must not claim the application rejects or safely authorizes it; this is a negative trust-boundary demonstration, not support for that writer, (c) the protected recheck and fresh-transaction replay path for a conforming Control Room winner, (d) a final PK conflict returns terminal failure without replay/retry/Event insertion, and (e) retry exhaustion for repeated step-6 outcomes. The reverse-order test must not be presented as proving that the Control Room can detect or reject the unsupported writer.

### 4.5 Replay and conflict matrix

| Condition | Required result |
|---|---|
| First authorized request for pair | Create one Task and one request Event |
| Same pair, same immutable pins, same requester | Replay canonical Task; no new Event |
| Same pair, same immutable pins, different independently authorized requester | Replay canonical Task; preserve original requester provenance |
| Same pair, changed policy pin | Conflict; no second Task/Event |
| Same pair, changed matcher/embedding/chunking pin | Conflict; no second Task/Event; if already queued, execution must not proceed on stale pins and the Task must be terminally superseded by a TaskRuntime-owned path (see §7) |
| Same pair, Team missing or persisted state is not exactly `active` | Fail closed before disclosing or resolving an existing Task; applies to both creation and replay |
| Same pair, malformed/missing/duplicate request Event | Fail closed; no repair-by-overwrite; the partial unique index prevents a second request Event, while replay validation rejects missing or malformed evidence |
| Same pair, unauthorized caller | Authorization failure before replay result is disclosed; caller must not learn whether a Task exists |
| Concurrent same-pair requests | One Task and one request Event; loser validates winner |
| Different Team, same Signal | Separate canonical Task, if Signal/Team domain eligibility passes |
| Different Signal, same Team | Separate canonical Task |

### 4.6 Disposition uniqueness is separate

RW4-2 does not create SignalDisposition. RW4-1 must separately enforce one disposition per `(signal_id, team_id)`. A disposition uniqueness constraint does not replace canonical Task uniqueness, and Task uniqueness does not replace disposition uniqueness.

## 4.7 Canonical-identity uniqueness — Task-schema migration accepted (2026-11-24)

**Status: ACCEPTED — 2026-11-24.**

**Operator decision (2026-11-24): ACCEPT.** The Operator explicitly accepted the Task-schema migration and database composite unique constraint. The current Task primary key guarantees uniqueness only for the UUID value inserted; the additional composite constraint prevents a writer supplying a different UUID from creating another row for the same canonical `(team_id, signal_id, identity_version)` tuple. The existing source audit found no persisted `signal_id`/`identity_version` fields on Task and no pair-level unique constraint (see §4.9).

**Accepted D2 requirement (2026-11-24; implemented by PR #203):** persist `signal_id` and `identity_version` on triage Tasks and enforce a database unique constraint on `(team_id, signal_id, identity_version)`, with a database check requiring both identity components for `task_type = 'triage_signal'` and requiring both columns to be NULL for every other Task type. Migration `0020_rw4_task_identity.py` installs the fields, FK/check/unique constraints, support key, locked zero-history preflight, and associated protections. Callers cannot supply or override the persisted identity components. Historical repair remains unsupported; the migration fails closed on non-empty triage history.

The narrow Control Room creator and recompute-on-load validation remain proposed parts of the broader D2 contract. Acceptance of the Task identity constants and schema requirement does not authorize implementation.

**Delivered schema evidence and remaining creator work:** PR #203 implemented the exact migration and locked zero-history preflight, with PostgreSQL migration/constraint/locking tests recorded in that PR. No historical repair/backfill is performed; non-empty triage history aborts. The UUIDv5 namespace, name, golden vector, and v1 identity semantics remain frozen D2 decisions. This delivery does not authorize or implement the triage creator; its runtime validation, exact replay, transaction, and concurrency proofs remain Stage B work. D2 decisions 3–6 were accepted on 2026-11-24 as recorded in §§4.8 and 4.10–4.12.

## 4.8 Request-Event exact-one cardinality — ACCEPTED (2026-11-24)

**Status: ACCEPTED — Option B.**

**Original risk at the 2026-11-24 decision baseline:** the Event schema had no unique constraint for one `triage_signal_requested` Event per Task. PR #203 subsequently delivered the partial unique index in migration `0020_rw4_task_identity.py`. The index enforces at-most-one cardinality; it does not prove Event existence or payload validity, which remain atomic-creation and Stage B replay-validation obligations.

**Accepted Operator decision; schema delivered by PR #203:** require a PostgreSQL partial unique index on `events(task_id)` for rows whose type is `triage_signal_requested`. The migration's locked zero-history preflight and PostgreSQL proofs are merged. Task insertion and its one request Event must remain one atomic transaction; Stage B replay must reject missing, duplicate, malformed, or inconsistent evidence. The index enforces at-most-one cardinality; transactional creation plus replay validation establish and verify exactly one. The index alone does not prove Event existence or payload validity. Creator implementation remains unauthorized.

## 4.9 Recorded source/schema audit — baseline evidence for accepted decisions

**Audit scope:** current `main` source/schema at the PR preparation baseline; inspected ORM declarations, matching/index implementation, and existing projection migrations. Findings are evidence for the two risk dispositions and the matching-pin ownership question, not proof of future implementation behavior.

| Area | Inspected source | Recorded finding |
|---|---|---|
| Task canonical identity | `core/models.py`, `Task` model, lines 153–214; `tasks` table | `Task.id` is the primary key; existing unique constraints are `uq_tasks_plan_action` and `uq_tasks_id_team`. Task has no `signal_id`, `identity_version`, or canonical-identity column and no unique constraint over a triage pair/key. **No existing database constraint enforces one Task per canonical Team/Signal identity.** |
| Request Event cardinality | `core/models.py`, `Event` model, lines 240–254; `events` table | `uq_events_id_task` is uniqueness of Event ID/Task attribution, while `ix_events_task_id_type` is a non-unique index. There is no unique or partial unique constraint for `(task_id, type='triage_signal_requested')`. **No existing database constraint enforces exactly one triage request Event per Task.** |
| Signal index configuration | `core/knowledge_index.py`, `CHUNKING_VERSION` and `SignalIndexer.index_signal` | Chunking version is a code constant; the embedding space is obtained from `EmbeddingProvider.current_space()`. The indexer validates the active space during indexing, but this is not a durable single authoritative source-index configuration record used to pin Task creation. |
| Projection metadata | `core/models.py`, `KnowledgeChunk` (line 423 onward); `migrations/versions/0010_knowledge_chunk_projection.py`; `TeamExperienceChunk` (line 491 onward); `migrations/versions/0013_team_experience_projection.py` | Projection rows persist per-row `chunking_version`, `embedding_space_key`, and embedding configuration/provider metadata, with per-projection uniqueness. These are projection facts, not one authoritative immutable source-index configuration record. |
| Team Experience index state | `core/models.py`, `TeamExperienceIndexState` (line 587 onward); migration `0013_team_experience_projection` | The state row tracks publication status and an optional `embedding_space_key`; it does not establish a single authoritative record for both embedding-space and chunking-version ownership. |

**Audit conclusion:** no existing canonical Task identity uniqueness constraint; no existing exact-one triage request Event constraint; and no authoritative source-index configuration record jointly owning the embedding/chunking pins. The expected finding for the latter is therefore "no existing authoritative record", not an inferred future capability. The four matching-pin values are accepted as code-owned for v1 as stated in §7; their actual values remain deferred to D4b.

**Evidence required before implementation:** preserve these source references in the implementation PR and re-run the schema/source audit against that PR's exact base and head. Record whether equivalent constraints have appeared since this baseline. Reuse an existing equivalent constraint only after its predicate, columns, validation state, and PostgreSQL behavior are independently verified; otherwise add the accepted migration. This audit may change the required migration delta, but it does not reopen or silently reverse the accepted invariant.

## 5. Proposed Task envelope

The following is a draft contract, not a frozen implementation instruction. The Task creator captures the applicable Team revision watermark while holding the canonical RW-5 Team lock. The creation-time `as_of` and `team_revision_watermark` are persisted in the immutable `triage_signal_requested` Event payload as the Task's request basis; they are not new columns on the current Task ORM row. This avoids adding Task columns for cutoff metadata. It does not remove either accepted migration: the Task logical-pair uniqueness migration or the request-Event partial unique-index migration. RW4-3 must reacquire the same canonical lock chain and revalidate current Team, policy, Signal, and candidate state before matching/commit; it must not treat the creation-time watermark as proof that later state is unchanged.

- `task_type = "triage_signal"`
- `team_id`: Team derived from the trusted grant and canonical Signal/Team validation
- `policy_version`: one validated TeamPolicy version for that Team, selected and pinned while holding the canonical Team lock
- `status = "pending"`
- `objective_id = plan_id = plan_action_id = NULL`
- `max_attempts`: use the existing ordinary Task default unless a specific RW4 proof justifies a different value
- `allowed_writes = []`: the Task has no model/worker business-write grant. Its later SignalDisposition effect, if accepted, is a narrowly specified Kernel-managed effect and is never added to worker `allowed_writes`.
- `budget`: zero model/tool cost for this deterministic application operation; no provider call is part of RW4-2
- `as_of` and `team_revision_watermark`: captured under the canonical Team lock and stored in the immutable request Event payload; do not add Task ORM columns for these cutoff values. This does not waive the canonical-identity uniqueness migration required by the recommended v1 guarantee.
- Task creation and request Event are application-managed; subsequent lifecycle remains exclusively TaskRuntime-owned

The creator does not transition the Task to running, create an Outcome, execute matching, write SignalDisposition, or mutate a Thread.

## 6. TeamPolicy and lock-order boundary

**Implementation sequencing constraint:** RW4-2 is split into two non-overlapping stages to preserve the approved serial stream without violating RW-5. Stage A is this decision/specification work: accept D1/D2 and freeze the creator contract, but do not create production code. Stage B (creator implementation) is deferred until after RW4-1 persistence and the separately authorized RW-5 canonical lock-helper/Team-revision/writer retrofit have landed with their required PostgreSQL proofs. The sequence is therefore RW4-2 design/decision → RW4-1 → RW-5 helper/retrofit → RW4-2 creator implementation → RW4-3. This is a sequencing clarification, not permission to run parallel production streams. No bespoke or temporary helper is permitted.

A new Task must pin the current immutable TeamPolicy selected under the Team lock. The current policy is the row with the greatest `version` for that Team, matching the repository's existing Task-creation selection convention. TeamPolicy versions are immutable and unique per Team/version. If no policy exists, or the greatest-version row is malformed, unsupported, or lacks a valid `rules["sources"]` allowlist, fail closed; do not fall back to an older version. On replay, validate the Task's original pinned version and request Event; do not silently substitute the newest policy or compare the original pin to a newly advanced version.

The repository has no production TeamPolicy publisher. The creator uses the same canonical RW-5 helper as decay and triage; it does not invent a second lock protocol. The helper exposes two paths inside the caller-owned active Session/transaction:

- **First-creation path:** after deriving the canonical Task ID and a non-locking existence probe, if no Task is present, acquire Team `FOR NO KEY UPDATE` first within the caller's transaction. Under that lock, re-read the Task by canonical ID and revalidate that Team state is exactly `active`, Team/Signal domain and source eligibility, current greatest-version immutable TeamPolicy, and matching pins. If it remains absent, capture `as_of` with PostgreSQL `SELECT clock_timestamp()`, capture the Team revision watermark, then atomically insert the Task and its one request Event. A triage-only PostgreSQL `BEFORE INSERT` trigger also acquires this same Team lock for every triage Task INSERT, including direct SQL writers that omit the application helper; it is a lock guard, not a second application helper or an authorization boundary. No Thread/Hypothesis locks are taken because creation does not mutate those rows.
- **Existing-Task replay path:** if the preflight probe finds a Task, acquire Task `FOR UPDATE` first, then Team `FOR NO KEY UPDATE`, through the canonical helper within the caller's transaction. Reload both rows and require Team state exactly `active` before disclosing/resolving the Task; missing or non-active Team fails closed. Validate the Task and request Event, including the original Task/Event policy pin rather than substituting a newer TeamPolicy version. Replay is read-only; it does not rewrite the Task, Event, or first-writer cutoff.

A concurrent creator can pass the initial absent probe while another transaction wins. If, after acquiring Team on the first-creation path, the fresh Task lookup finds that winner, the current transaction must not acquire Task after Team. This post-lock recheck is the only retryable race outcome: the outer transaction owner rolls back the entire caller-owned transaction and retries in a fresh transaction through the existing-Task path (Task `FOR UPDATE` → Team `FOR NO KEY UPDATE`). The winner is disclosed only after the retry reauthorizes the caller and validates the Task/Event under the replay locks, including the current `active` Team requirement. The outer transaction owner permits at most three total invocations for the request (initial call plus at most two fresh-transaction retries); a third retry-required result becomes a typed terminal retry-exhausted failure. The retry is bounded to the single canonical identity and cannot create a replacement Task/Event. The triage-only BEFORE INSERT trigger ensures that a direct SQL writer cannot insert a triage Task without participating in the same Team lock; do not infer lock participation from row/Event shape or watermark metadata. A final Task-PK conflict after the protected recheck found no Task is a terminal protocol/integrity failure, not a retry: do not perform an unlocked lookup, start a fresh replay, or append a request Event. The Task lock fences existing-Task replay in the accepted RW-5 order. Every caller is independently authorized before the replay result is disclosed.

The creator is a lock-protected writer for serialization purposes, although it does not mutate world-memory records. A Control Room operation must never start or finish its own transaction; only the post-Team-lock recheck outcome is surfaced to the outer transaction owner for rollback and bounded reinvocation. A final PK conflict is terminal. The database trigger is a narrow lock guard and does not replace the canonical RW-5 application helper. The implementation must ensure the runtime database role cannot disable the trigger, own the table, or inherit table-owner/superuser privileges. The same canonical helper is shared by decay and triage under RW-5 §4.6. The absence of a production TeamPolicy publisher does not remove the lock requirement: any future publisher or same-Team protected writer must serialize against this creator. RW4-3 still reacquires the canonical lock chain and revalidates current eligibility immediately before matching/commit.

### 4.10 Replay, requester provenance, and re-triage — ACCEPTED (2026-11-24)

**Status: ACCEPTED — combined Options A and C.** Every caller is independently authorized before creation or replay; an unauthorized caller must not learn whether a canonical Task exists. A later authorized caller for the same Team/Signal pair and same immutable request pins replays the canonical Task, even if the requester differs. The original requester remains immutable provenance and is excluded from semantic request equivalence. Changed policy, matcher, embedding-space, or chunking pins conflict; they never create a second Task or silently reuse the Task under changed assumptions. A terminally failed or superseded v1 Task continues to occupy `triage_identity_v1`. No automatic retry/re-triage creates another identity. Any future `triage_identity_v2` requires a separate Operator decision and documented transition.

### 4.11 Immutable creation watermark — ACCEPTED (2026-11-24)

**Status: ACCEPTED — Option B.** First creation captures PostgreSQL `clock_timestamp()` as `as_of` and the Team `world_memory_revision` under the canonical Team lock. Both are immutable first-writer cutoff metadata stored in the request Event, validated on replay, and returned unchanged. They are excluded from semantic request-fingerprint equivalence, so elapsed time or Team revision advancement alone does not make an otherwise identical replay conflict. Their stored values and integrity remain validated. RW4-3 must independently revalidate current Team eligibility, Signal/source scope, policy, and candidate state under the accepted lock chain immediately before matching/commit; it must not execute blindly against stale cutoff state.

## 7. Matching-pin shape, source, and stale-Task fate

Freeze the pin object's **shape** and D4a ownership rule in RW4-2; D4b supplies and accepts the actual values. Version 1 is a strict object with these required fields:

```json
{
  "schema_version": 1,
  "matcher_id": "<D4-defined stable identifier>",
  "matcher_version": "<D4-defined immutable version>",
  "embedding_space_key": "<D4-defined immutable space key>",
  "chunking_version": "<D4-defined immutable version>"
}
```

All four fields are required, non-empty where strings, type-checked, and immutable once the request Event commits. Unknown fields are rejected under schema version 1; adding fields requires an explicit schema-version change. This makes the object extensible without changing Task identity. Serialize it as canonical compact UTF-8 JSON with sorted keys and fixed separators; store the object and its SHA-256 content hash in the immutable request Event. Recompute and compare the hash on every replay/load. The request fingerprint binds this object/hash.

**D4a — pin ownership rule (ACCEPTED 2026-11-24; Option A for v1):** TeamPolicy is not the matching-pin source in the first release and remains unchanged. `matcher_id` and `matcher_version` are code-owned by the single first-release matcher implementation/registry. `embedding_space_key` and `chunking_version` are also code-owned for the first release; the repository has per-projection metadata, but this audit did not establish a single authoritative source-index configuration record that the Task creator can safely pin. Do not infer that per-row metadata is a canonical configuration owner. The creator reads one code-owned, immutable matching-pin declaration while holding the canonical Team lock; execution verifies that the live Signal and candidate projections match those pins and fails closed on mismatch. No generic provider interface, plugin registry, TeamPolicy schema change, or new configuration subsystem is needed for this single implementation. Tests use fixed pin values and pin the canonical object/hash. No move to index ownership is implied or authorized. Any future ownership change requires a separate Operator decision.

**D4b — actual values:** still open. The actual four code-owned pin values must be selected and measured with the D4.2 fixture/query-plan evidence before RW4-3 implementation. No placeholder, mutable alias, or `latest` resolution is permitted. Experiment A may require a new matching-pin schema version if it changes the pinned representation or field semantics; that does not change Task identity version by itself. Any reprocessing of stale v1 work still requires the separately approved `triage_identity_v2` transition above.

**Queued Task after pin change:** a Task whose recorded pins no longer match the currently accepted execution configuration must not run and must not remain pending/retried forever. RW4-3 must terminally supersede it through TaskRuntime-owned finalization, with a distinct durable superseded reason/outcome. If TaskRuntime does not yet support that terminal category, RW4-3 must define and test it before enabling triage execution; RW4-2 does not add a parallel lifecycle writer. This is a residual implementation dependency, not permission to mutate Task status directly.

The Team revision watermark is separate from this creation-time matching pin object. The Task creator captures it under the canonical Team lock and stores it in the immutable request basis. RW4-3 reacquires the same lock chain and captures/revalidates the current watermark for its execution manifest; it does not overwrite the Task's original cutoff. It is not part of Task identity or semantic replay equivalence.

## 7.5 D3 — Signal eligibility, Task terminality, and terminal-deferred behavior (ACCEPTED 2026-11-25)

**Decision status: D3-A, D3-B, and D3-C are accepted.** This section defines lifecycle semantics only. It does not authorize RW4-1 persistence, RW4-2 creator implementation, a Signal/Task schema change, or a new dispatcher/runtime.

### D3-A — Signal eligibility

A Signal has no lifecycle/status field in the current canonical model. Do not add a speculative Signal state such as pending, processed, or deferred. Eligibility is derived from canonical Signal integrity and provenance plus Team/source authorization:

- The Signal and its referenced immutable Snapshot must exist and pass integrity checks; the Signal's canonical provenance must be attributable to the selected Team and its source/domain policy.
- The persisted Team state must be exactly `active`; the caller must be independently authorized, and the applicable source/domain/policy checks must pass. Creation and replay retain the accepted D1 fail-closed behavior.
- A pre-existing SignalDisposition for the same Team/Signal pair means the first-release decision has already been recorded; do not create another triage decision or replacement Task to reconsider it. An authorized request may still resolve the canonical D2 Task as a replay, but it must return the recorded result without re-execution or disposition mutation.
- If a disposition exists but its canonical D2 Task or exactly-one valid `triage_signal_requested` Event is missing, duplicated, malformed, or inconsistent, fail closed as an integrity/provenance error. Do not create a replacement Task/Event, synthesize missing history, or mutate the disposition. Replay must recompute and validate canonical Task identity and the complete immutable request Event before returning the recorded result.
- Eligibility is revalidated at the execution/commit boundary under the accepted lock protocol. Creation-time watermark is evidence of the original request basis, not a substitute for current-state validation.
- D4.1/D4.1a/D4.2/D4.3, D5.1–D5.4, and D6.1–D6.6 are accepted separately; D4 evidence/persistence parameters remain open. D6 implementation remains a separate RW4-5 authorization and proof gate.

### D3-B — Task terminality and identity occupancy

TaskRuntime remains the sole authority for Task admission, attempt transitions, retry, interruption recovery, and finalization.

| Persisted Task status | D3 behavior |
|---|---|
| `pending` | Eligible for normal TaskRuntime admission only when the supported dispatcher/worker path exists and all current admission checks pass. |
| `running` | Owned by its current TaskRuntime attempt; never independently start a second execution. Recovery/retry follows existing TaskRuntime rules. |
| `done` | Terminal; return the recorded result on authorized replay; never execute again. |
| `failed` | Terminal; return the recorded failure on authorized replay; never create a replacement under `triage_identity_v1`. |

A retryable attempt failure may return a nonterminal Task to `pending` only through existing TaskRuntime behavior. Exhaustion or a non-retryable technical failure may finalize it as `failed`. A terminal `done` or `failed` Task permanently occupies its D2 `triage_identity_v1` identity. Ordinary retry/replay cannot create a replacement Task or Event. A future identity generation requires a separate Operator decision and documented transition. This does not add a new Task status or terminal category.

A queued Task whose immutable matching pins are no longer supported must be terminally superseded by TaskRuntime, never left pending or retried indefinitely. Use the existing terminal non-success path: Task status `failed`, result category `terminal_failure`, and a distinct stable reason `matching_pins_superseded` in the Task-attributed terminal Outcome/Event. This reason identifies a deliberate business supersession, not a technical execution fault or retryable attempt failure. Do not add a Task status or result category. RW4-3 must define and test this exact mapping, replay behavior, and the no-retry/no-replacement invariant before enabling triage execution; RW4-2 does not implement it.

### D3-C — terminal deferred business outcome

When the accepted first-release decision logic reaches a valid business conclusion that it cannot safely make a stronger disposition, it may record a terminal `deferred` disposition with a durable, validated reason. The exact allowed disposition vocabulary and reference combinations are frozen by accepted D5.1–D5.4; this section also preserves D3's lifecycle and atomicity requirements.

- The deferred disposition is immutable and terminal in v1. No ordinary triage replay, `update_thread`, `operator_update`, or background process may refine, reopen, overwrite, or replace it.
- The business decision is successful execution: the triage Task finalizes through TaskRuntime as `done`, not `failed`. The durable Task-attributed terminal evidence must distinguish the deferred business disposition and reason from a technical failure.
- The disposition row, its Task attribution and validated reason, the TaskRuntime `task_execution` Outcome, Task status/`completed_at`, and `task_completed` Event form one database transaction. TaskRuntime owns that transaction and remains the sole writer of Task lifecycle state and terminal Events; the Kernel disposition-persistence operation receives the active Session and participates in that transaction without beginning, committing, or rolling it back independently. Any validation, persistence, or finalization failure rolls back the entire bundle. A separately committed disposition or a `done` Task without its disposition is forbidden.
- Technical failures (for example corrupt/missing provenance, database/provider/runtime failure, or interrupted execution) are not deferred business decisions. They follow existing TaskRuntime retry/recovery rules and may ultimately produce terminal `failed`.
- A future reconsideration requires a separately authorized operation with its own identity/replay contract, actor attribution, immutable provenance, and explicit transition rules. It is not an automatic retry, a v1 identity replacement, or a mutable deferred row.

### D3 write-scope and persistence boundary

RW4-1 owns SignalDisposition persistence and must implement the accepted immutable/terminal semantics, with Task-attributed provenance. For a terminal deferred result, RW4-1's Kernel persistence operation must use the active Session supplied by TaskRuntime finalization; the disposition, Task-attributed reason, `task_execution` Outcome, terminal Task status, and `task_completed` Event must commit or roll back together. It must not open or commit a separate transaction. TaskRuntime owns the transaction and remains the only Task lifecycle writer. D3 acceptance does not authorize RW4-1 code/schema/migration. D5.1–D5.4 are accepted; RW4-1 still requires a reviewed physical persistence design, proof subset, and explicit authorization. RW4-2 creator remains a later separately authorized slice.

## 7.6 D4 — Duplicate identity, existing-Thread matching, and no automatic Thread creation (ACCEPTED 2026-11-25)

**Decision status:** D4.1 duplicate detection, D4.1a canonical duplicate winner, D4.2 existing-Thread matching shape, D4.3 no automatic Thread creation, D5.1–D5.4 disposition contract, and D6.1–D6.6 dormant-Thread reactivation are accepted. This section freezes decision boundaries, not implementation details or numeric matcher parameters. It does not authorize RW4-3 code, schema, migration, or database changes. D6 implementation remains separately gated as RW4-5.

### D4.1 — Exact duplicate Signal detection (ACCEPTED; Option A)

- Duplicate detection compares exact raw content_hash equality within the same Team's intake history.
- Origin does not have to match. Equal raw hashes from different origins in the same Team are duplicates.
- Equal hashes in different Teams are not duplicates; the same Signal may have separate Team-scoped decisions.
- Near-duplicate, syndicated-copy, semantic, and similarity-based duplicate classification are excluded.
- Duplicate detection selects a canonical Signal only. It does not select, create, or mutate a Thread.

### D4.1a — Canonical duplicate winner (ACCEPTED)

The canonical duplicate is the first Signal successfully committed into that Team's intake history for the exact content hash. PostgreSQL must arbitrate concurrent first arrivals, and the winning Team/hash association must remain stable. Do not choose a winner by caller-supplied fetched_at, application timestamps, random UUID order, or origin ordering.

This is an accepted identity rule, not an implemented persistence design. Signals are not Team-owned in the current model; Team association is represented through ingestion Events. Existing ingestion uniqueness for origin_url + content_hash does not establish the accepted Team-wide, cross-origin identity. Before RW4-3, design and review the smallest persistence mechanism that can represent the Team/hash canonical association, arbitrate concurrent first commits, preserve the winner, and recover/replay it. Prove the actual uniqueness and two-session first-arrival race on disposable PostgreSQL. Do not claim the current ingestion path already provides this behavior, and do not add a schema or migration in this decision-reconciliation PR.

### D4.2 — Existing-Thread matching (ACCEPTED; Option A shape)

Use a narrow deterministic application matcher over existing canonical data:

- Build candidate Thread evidence profiles at read time through the Team-scoped EvidenceLink → Hypothesis → Thread relationship. Do not add Thread embeddings, summaries, entity/alias tables, a Domain subsystem, a model call, or re-embedding.
- Candidate evaluation may inspect same-Team/same-Domain Threads whose status is active or dormant; exclude resolved. A Thread may be referenced by a matched disposition only when it is `active` at the serialized disposition-commit point. A dormant candidate qualifies only through the accepted D6 same-transaction reactivation path, which changes it to active before the matched disposition is inserted. Until RW4-5 is separately authorized, implemented, and proven, dormant would-be winners defer.
- Only supports and challenges EvidenceLinks are eligible matching evidence. Mentions alone is insufficient.
- Validate same-Team ingestion provenance for the incoming Signal and every evidence Signal. Validate each canonical Signal/Snapshot/hash association and each EvidenceLink Snapshot/hash pair. An absent legacy provenance pair is excluded from matching; a partial, conflicting, or mismatched pair is an integrity/technical failure, not a deferred business disposition.
- Use existing Signal-backed KnowledgeChunk projections only when their embedding-space and chunking identities are compatible with the immutable Task pins. No fallback to another space/version is allowed. The current `KnowledgeIndexService.index_signal()` writer locks the parent Signal `FOR UPDATE` before replacing chunks. **Operator decision accepted 2026-12-04: Option A.** In both D4.2 assessment-receipt and business-finalization transactions, acquire the complete parent-Signal lock set individually in ascending Signal ID order using `FOR SHARE`, after the canonical Task → Team → individually sorted Thread → individually sorted Hypothesis locks, and hold those locks through commit. The set is the distinct IDs of every parent Signal whose KnowledgeChunk projection is consulted to build the matcher input or whose rows/absence contribute to the receipt's projection fingerprint, including incoming and evidence Signals; do not define it merely as the parents of non-empty chunk rows. The receipt must persist this exact sorted Signal-ID set as part of its immutable projection manifest/fingerprint. Before acquiring any parent-Signal lock or reading any KnowledgeChunk projection, finalization must re-derive the current candidate/evidence parent-Signal membership from the locked domain inputs (without reading projections for newly discovered IDs), compare the complete sorted set with the exact set recorded in the receipt, and fail closed immediately if the sets differ. Only when the sets match may finalization acquire the receipt-recorded Signal rows individually in ascending ID order using `FOR SHARE`; after those locks are held, it re-reads the KnowledgeChunk projections and fails closed if projection membership or fingerprint differs from the receipt. Receipt construction must derive the complete set from the locked candidate/evidence inputs before reading the corresponding KnowledgeChunk projections. This D4.2-specific extension does not change or extend the RW-5 canonical helper order.
- Maximum pairwise chunk cosine similarity is the accepted experimental baseline, not a proven production score. It is vulnerable to high-scoring outliers and evidence-profile-size bias. A minimum score threshold and (when a runner-up exists) a winner margin must be calibrated against independently labeled positives and hard negatives. One candidate needs to pass the minimum threshold; a runner-up invokes the margin rule. Equal/ambiguous candidates do not receive a UUID or incidental-order tie-break.
- No recency bonus is allowed. Do not treat Thread.last_updated_at as evidence recency or authority.
- Bound candidate Threads, evidence Signals, and evidence chunks separately. Measure eligible cardinalities, detect overflow before ranking, and inspect query plans/cost on a disposable PostgreSQL fixture database. Never rank a truncated candidate/evidence set as complete. Do not add ANN indexes or other infrastructure speculatively.
- Insufficient, incompatible, tied, or ambiguous otherwise-valid evidence resolves to the deferred business path, not a guessed match. Missing, partial, mismatched, or corrupt provenance is an integrity failure and follows TaskRuntime technical-failure handling, not a deferred disposition.

Under accepted D6, a dormant Thread may receive a `matched` disposition only when it is the deterministic unambiguous winner and no active candidate wins; the same TaskRuntime-owned commit must reactivate it before inserting the disposition. Thus the Thread is active at the decision commit point. Until the separately authorized RW4-5 implementation is complete and proven, a dormant would-be winner with no active winner still defers with `dormant_thread_requires_reactivation`. No standalone or model-directed reactivation is permitted, and `last_updated_at` is not changed by reactivation.

**Accepted Thread identity/lifecycle separation (2026-11-26):** `Thread.status` is a historical eligibility fact checked at the serialized matched-disposition commit point. A later valid transition to `dormant` or `resolved` does not invalidate or rewrite the matched disposition. Replay validates the immutable D4.2 receipt, disposition, Task attribution, and terminal evidence; it must not require the Thread to remain active. `Thread.domain` must equal `Team.domain` at decision time and is immutable once a matched disposition references the Thread; a database guard rejects subsequent domain changes. No `thread_status_snapshot` or `thread_domain_snapshot` columns are added to SignalDisposition.

**D4.2 Signal-lock decision (Operator accepted 2026-12-04 — Option A):** the trailing sorted Signal `FOR SHARE` lock is required in both receipt and business-finalization transactions. The complete lock set is the distinct parent Signal IDs for every KnowledgeChunk projection consulted to build matcher input or whose rows/absence contribute to the receipt fingerprint, including incoming and evidence Signals; it is not limited to Signals with non-empty chunk rows. Receipt construction derives this complete set from the locked candidate/evidence inputs before reading those projections, acquires each parent Signal individually in ascending ID order after the sorted Hypothesis locks, and holds the locks through commit. The immutable receipt projection manifest/fingerprint records the exact sorted Signal-ID set. Before acquiring any Signal lock or reading KnowledgeChunk projections, finalization re-derives current candidate/evidence Signal-ID membership from the locked domain inputs, compares the complete sorted set with the exact receipt-recorded set, and fails closed immediately on any difference. Only after equality is established does it acquire the receipt-recorded Signal rows individually in ascending ID order using `FOR SHARE`, then re-read their projections and fail closed if projection membership or fingerprint differs. This is not part of the RW-5 helper. The existing `KnowledgeIndexService.index_signal()` path takes Signal `FOR UPDATE` before replacing the projection, so the parent-row lock serializes its projection replacement against receipt/finalizer validation. Required PostgreSQL interleavings remain proof obligations: indexer-before-receipt; receipt→indexer→finalizer, where finalization detects a changed fingerprint and fails closed; and finalizer-before-indexer, where the indexer waits. Also prove direct KnowledgeChunk INSERT/UPDATE/DELETE cannot bypass the parent Signal lock. Do not infer that the parent lock protects arbitrary direct KnowledgeChunk writers until that guard is proven.

**Still open under D4 evidence closure:** actual matcher pin values (matcher_id, matcher_version, embedding_space_key, chunking_version); numeric minimum threshold and winner margin; score and vector-fingerprint serialization/rounding; candidate/evidence/payload bounds; canonical assessment receipt Event schema/identity/uniqueness and recovery between its separate commit and business finalization; candidate-profile and Signal-projection fingerprint fields; KnowledgeChunk parent-Signal DML lock guard and runtime no-TRUNCATE proof; implementation and replay proof for the accepted `assessment_receipt_stale` TaskRuntime terminal-failure mapping and permanent `triage_identity_v1` occupancy; fixture labels/results and acceptable false-positive tolerance; measured matcher and finalizer revalidation query plans/costs. These must be established from the required fixtures and disposable PostgreSQL measurements, not intuition. The accepted algorithm shape and stale-receipt failure disposition do not make these values or implementation details implementation-ready.

Required fixtures include: same-origin replay; cross-origin exact bytes within one Team; same hash across Teams; near-duplicate syndicated copy as a negative; clear match; broad-topic hard negative; multiple candidates and exact ties; active/dormant/resolved Threads; mentions-only and no-evidence Threads; active/superseded/rejected Hypotheses; supporting/challenging stances; missing/absent versus partial/mismatched/corrupt provenance; same-Domain cross-Team evidence; incompatible embedding/chunking pins; high-scoring outlier chunks; multiple Hypotheses/subtopics; differently sized evidence profiles; threshold and margin boundaries; and candidate/evidence overflow.

Labels must be independent of the matcher. Report false positives and false negatives by case, lifecycle state, and profile size. Include two-session `KnowledgeIndexService` interleavings: indexer-before-receipt, receipt→indexer→finalizer (changed stable projection fails closed), and finalizer-before-indexer (indexer waits); prove direct KnowledgeChunk INSERT/UPDATE/DELETE cannot bypass the parent Signal lock. Measure the finalizer's candidate-profile and vector-projection revalidation cost as well as initial matching. If the acceptable false-positive tolerance or bounded query cost cannot be demonstrated, keep the affected cases deferred or narrow the first slice; do not tune by intuition.

### D4.3 — No automatic Thread creation in v1 (ACCEPTED; Option A)

- RW4-3 does not create a new Thread automatically.
- A duplicate Signal is handled by the D4.1 canonical-duplicate rule and never creates or mutates a Thread.
- A non-duplicate Signal with no qualifying existing Thread match resolves to terminal deferred.
- Ambiguous, insufficient, or incomplete but otherwise-valid matching evidence resolves to terminal deferred, with a validated durable reason from the accepted D5.3 vocabulary. Missing, partial, mismatched, or corrupt provenance is a technical/integrity failure and is not recorded as deferred.
- Do not derive a title from a URL or generate one with a model. No title-extraction fallback is authorized.
- Any future automatic Thread creation requires a separate source-backed design and Operator decision.

D4 and accepted D6 together bound the eventual decision shape to duplicate, qualifying active-Thread match, qualifying dormant-Thread match with same-transaction reactivation, or deferred. Until RW4-5 is separately authorized and proven, dormant candidates continue to defer. D4 excludes new-Thread creation, near-duplicate detection, and automatic noise classification. The disposition/reference matrix and durable reason vocabulary are frozen by accepted D5. Decision acceptance does not authorize RW4-3 implementation, RW4-1 persistence, RW4-2 Stage B, or RW4-5 implementation.

### D5 — Disposition vocabulary, references, reasons, and terminal evidence (ACCEPTED 2026-11-25)

**Decision status: D5.1–D5.4 ACCEPTED by the Operator on 2026-11-25.** The accepted v1 vocabulary, reference matrix, deferred reason codes, and Task-attributed terminal semantics are recorded in [issue #193](https://github.com/abtn/Watch-Architecture-Rev2/issues/193). This freezes the business contract; it does not approve a physical schema, migration, or implementation.

#### D5.1 — Exactly three v1 disposition values

- `matched`: the Signal is associated with one existing eligible active Thread.
- `duplicate`: the Signal is an exact raw-content-hash duplicate of the canonical Signal for the same Team.
- `deferred`: no safe, sufficiently supported business decision can be made.

`new_thread` and `noise` are excluded. Execution states such as `pending`, `processing`, and `failed` belong to TaskRuntime and are not disposition values. Deferred is a successful terminal business result, not a Task failure.

#### D5.2 — Required reference matrix

| Field | `matched` | `duplicate` | `deferred` |
|---|---|---|---|
| `thread_id` | Required | NULL | NULL |
| `duplicate_of_signal_id` | NULL | Required | NULL |
| `reason_code` | NULL | NULL | Required |
| `decided_by_task_id` | Required | Required | Required |

- A matched Thread must be same-Team and same-Domain and `active` at the serialized disposition-commit point. An already-active winner may be matched without a lifecycle transition. Under accepted D6, a dormant winner may be referenced only when the same TaskRuntime-owned transaction changes it from `dormant` to `active` before inserting the matched disposition, records one immutable Task-attributed `thread_reactivated` Event, and terminalizes the Task. Until separately authorized RW4-5 implementation and proof, the dormant candidate is evaluated only for the deferred reason `dormant_thread_requires_reactivation`. Later valid transitions to dormant/resolved do not invalidate the historical disposition or its replay. The referenced Thread's domain cannot change after the matched disposition exists; this is database-enforced. Reactivation does not mutate `last_updated_at`.
- A duplicate reference must identify the canonical Signal for the same Team and exact raw content hash; it cannot reference itself. Team association is established through ingestion history, not a Signal.team_id column.
- Deferred carries neither a Thread nor a duplicate reference.
- Every disposition references exactly one canonical `triage_signal` Task for the same Team and Signal. References are validated against persisted records, never caller/model assertions.
- One immutable disposition per `(signal_id, team_id)`; `created_at` is immutable and database-assigned; there is no `updated_at`.
- Database constraints must enforce row-local nullability, uniqueness, and available foreign keys. Same-Team/domain, canonical Team/hash association, and Task/Signal/Team cross-record consistency require a reviewed enforceable relational design and transaction validation; a simple FK must not be claimed to prove them.

#### D5.3 — Stable deferred reason codes

Allowed values:
- `no_eligible_thread`
- `ambiguous_thread_match`
- `insufficient_evidence`
- `no_compatible_evidence`
- `evidence_limit_exceeded`
- `dormant_thread_requires_reactivation`

Human-readable explanation is separate from the stable code and is retained in Task-attributed evidence. Corrupt or inconsistent provenance is a technical/integrity failure, not deferred. Superseded Task pins use TaskRuntime's existing terminal non-success path with status `failed`, result category `terminal_failure`, and reason `matching_pins_superseded`; they do not create a disposition. Database/provider/runtime failures follow TaskRuntime retry/recovery and may ultimately fail.

#### D5.4 — Task attribution and terminal Event semantics

Every disposition references exactly one canonical `triage_signal` Task with the same Team and Signal. The immutable request Event retains the original request and requester provenance. A successful decision produces one TaskRuntime `task_execution` Outcome and one terminal `task_completed` Event. The Outcome records the disposition, the deferred reason code when applicable, and the relevant reference.

The disposition, Task-attributed evidence, Outcome, terminal Task status, and completion Event commit or roll back together in one TaskRuntime-owned transaction. Kernel persistence participates in the active Session and cannot commit independently. Deferred completes successfully with Task status `done`, never `failed`. Replay validates the existing canonical Task, request Event, and disposition; it never creates replacement history.

No disposition may mutate Hypothesis, EvidenceLink, ConfidenceChange, TeamPolicy, or enqueue follow-up Tasks. D5 acceptance does not authorize RW4-1 persistence or any production code/schema/migration. A `matched` disposition may reference a dormant Thread only under the accepted D6 same-transaction reactivation contract; until RW4-5 is separately authorized, implemented, and proven, dormant candidates defer under the accepted D4.3 precedence. RW4-1 still requires a reviewed physical design, proof subset, and explicit implementation authorization. D4 evidence closure remains required for RW4-3; D6 remains separate for dormant-Thread reactivation.

## 8. TaskRuntime boundary

The adapter creates or resolves a pending Task only. It does not call TaskRuntime admission or write Task lifecycle Events beyond the one request Event.

When execution is separately implemented, TaskRuntime remains the sole authority for admission, attempts, retry, interruption, recovery, and finalization. The RW4-2 implementation must not add a second scheduler/dispatcher or direct lifecycle mutation. A Task type string or Event allow-list entry alone does not constitute a worker implementation.

## 9. Requirement-to-test matrix

Exact test node IDs are to be added after the implementation plan is reviewed. The minimum proof obligations are:

**Frozen first-release test subset:** isolation-level gate rejects REPEATABLE READ and SERIALIZABLE before any application data access; a two-session READ COMMITTED race where the losing session performs its initial absent probe before the winner commits, then observes the winner on the post-Team-lock recheck and follows the fresh-transaction replay path; forged/payload-supplied authority rejection; every-caller authorization including replay; replay after Team becomes non-active is rejected without disclosing/resolving the Task; concurrent creation yielding one Task and one request Event; a separate fabricated-different-UUID/same-logical-tuple insertion proving the composite `(team_id, signal_id, identity_version)` constraint itself rejects the row; a separate duplicate `triage_signal_requested` Event insert proving the partial unique index rejects it; exhaustive all-Event/all-triage-Task operator preflight plus an in-migration zero-history assertion under ACCESS EXCLUSIVE locks on tasks then events, with transactional abort/no-schema-change proof and two-session writer-blocking test; separate reviewed historical repair policy; missing/duplicate/malformed request-Event replay rejection; different-requester replay preserving original provenance; watermark preservation across replay despite clock/Team-revision advancement; pin-mismatch conflict; golden UUID; recompute-on-load; dispatcher ignores unsupported `triage_signal` without admission/failure/retry/crash; migration tests for both accepted uniqueness constraints; the triage-only Team-lock trigger is installed/enabled, the runtime role cannot disable it, and a direct SQL triage `INSERT ... ON CONFLICT DO NOTHING` without an explicit Team lock still fires the BEFORE trigger and blocks behind a creator-held Team lock; a reverse-order direct-SQL-wins-first test demonstrates that the trigger does not attest Control Room origin and records that such writers are outside the supported trust boundary; a final PK conflict is terminal (no fresh retry, replay, or second request Event). The tested Alembic head must equal the reviewed migration set; do not assert an unchanged head. The existing dispatcher already filters `find_eligible_task()` to `ingest_source` and rejects unsupported types before `TaskRuntime.admit()`; RW4-2 must add a focused regression test proving the complete queued-Task behavior rather than relying on source inspection alone.

| ID | Requirement | Required proof |
|---|---|---|
| RW42-TX-01 | Supported transaction isolation | Before any application data access, `SHOW transaction_isolation` must return `read committed`; REPEATABLE READ and SERIALIZABLE are rejected. Two-session READ COMMITTED test has the loser probe absence before the winner commits, then block on Team and see the winner on its next statement snapshot. Every retry uses a fresh READ COMMITTED transaction. |
| RW42-TRUST-01 | Control Room is the sole supported application writer | Source/test audit proves all supported Task producers delegate to named Control Room operations. PostgreSQL trigger tests prove lock participation only. Reverse-order direct-SQL-wins-first test documents that SQL writes outside Control Room are unsupported and cannot be distinguished by the current shared DB role; no DB-level authorization claim is made. |
| RW42-AUTH-01 | Typed trusted principal required | Missing, wrong-type, malformed issuer/subject rejected with no Task/Event |
| RW42-AUTH-02 | Exact Team/action grant required | Missing, wrong-Team, wrong-action, ambiguous grant rejected |
| RW42-AUTH-03 | Caller cannot establish Team authority from request body | Request has no authoritative Team field; grant and canonical DB state determine Team |
| RW42-AUTH-04 | Every replay caller independently authorized | Unauthorized caller cannot learn/resolve existing Task |
| RW42-SCOPE-01 | Canonical Signal/Team/source scope | Missing Signal/Team, inactive Team, domain mismatch, missing source allowlist entry, or any non-exact persisted `origin_url`/`source_type` pair fail closed; exact match passes, while scheme, host-case, path-case, and trailing-slash variants do not match |
| RW42-TEAM-01 | Active-Team eligibility on replay | After a valid Task exists, transition Team to a non-active state under the canonical Team lock; an otherwise authorized replay must fail closed before disclosing/resolving the Task. Also prove missing Team fails closed. Replay retains the original Task/Event policy pin rather than substituting a newer policy version. |
| RW42-ID-01 | Canonical Task identity | Stable UUIDv5 across process restart; Team/Signal/task type/identity-version separation; golden UUID for fixed inputs; recompute-and-compare on every Task load/replay |
| RW42-ID-02 | Canonical UUID primary-key uniqueness | Two conforming writers derive the same canonical UUIDv5 for the same Team/Signal/operation/generation; PostgreSQL primary-key conflict rejects the duplicate canonical UUID |
| RW42-REQ-01 | Atomic Task/request Event | Commit both or neither; exactly one request Event |
| RW42-REQ-02 | Replay integrity | Exact one valid Event; verify all immutable fields and fingerprint |
| RW42-REQ-03 | Requester provenance | Different authorized requester replays without rewriting first requester |
| RW42-REQ-04 | Immutable pin conflict | Changed policy/matcher/embedding/chunking pin conflicts |
| RW42-RACE-01 | Concurrent same-pair requests | Two independent PostgreSQL sessions/connections race the same canonical pair using the canonical UUID; assert one Task and exactly one request Event, with the loser validating the winner. Separately attempt a second Task row with a fabricated, different UUID but the same persisted `(team_id, signal_id, identity_version)` tuple; assert that the composite unique constraint itself rejects it. Do not count the primary-key conflict as proof of the composite constraint. |
| RW42-RACE-02 | Different pairs | Different Team/Signal pairs produce distinct Task IDs |
| RW42-LOCK-01 | Every triage insert participates in Team serialization | A PostgreSQL BEFORE INSERT trigger for triage_signal acquires Team `FOR NO KEY UPDATE`; a direct SQL `INSERT ... ON CONFLICT DO NOTHING` that omits the application lock still runs the BEFORE trigger and blocks behind a creator-held Team lock. Verify trigger rollback/error behavior for missing Team, non-triage inserts unaffected, the runtime role cannot alter/disable the trigger, own the table, or inherit table-owner/superuser privileges, and the function obtains the Team lock without broadening runtime Team mutation privileges; if SECURITY DEFINER is used, verify owner, safe fixed `search_path`, schema-qualified references, and grants. This trigger enforces lock participation only; it does not grant Control Room authority or replace application validation. |
| RW42-RACE-03 | Final Task-PK conflict is terminal | Force the final `ON CONFLICT DO NOTHING RETURNING` no-row path after the protected recheck; assert terminal protocol/integrity failure, no retry-required result, no fresh-transaction replay, and no request Event from the losing transaction. The ordinary post-Team-lock recheck remains the only retry-required path. |
| RW42-RUNTIME-01 | Lifecycle ownership | Creator leaves Task pending; no direct start/finalization/Outcome |
| RW42-D3-01 | Signal eligibility without invented lifecycle state | Signal has no status column; valid canonical Signal/Snapshot/provenance, active Team, caller authorization, and source/domain/policy scope are required. Existing same-Team/Signal disposition excludes another first-release Task/decision. Revalidate at execution/commit. |
| RW42-D3-02 | Task terminality and identity occupancy | Prove pending admission and running-attempt ownership through TaskRuntime; done/failed replay returns recorded terminal result without re-execution; retryable attempt failure returns to pending only through TaskRuntime; terminal failure does not create a replacement Task/Event under triage_identity_v1. A stale-pin Task is terminally superseded through TaskRuntime as status failed with result category terminal_failure and stable reason matching_pins_superseded; prove no retry, replay execution, or replacement. |
| RW42-D3-03 | Terminal deferred is a successful business result | Persist one immutable deferred disposition with durable reason and Task-attributed terminal evidence; TaskRuntime finalizes Task as done. Replay does not rewrite it. Technical failure follows ordinary retry/recovery and may end failed; it is never represented as deferred. |
| RW42-D3-04 | No v1 deferred refinement | Attempt ordinary triage replay, update_thread, operator_update, and background refinement against a deferred disposition; all must leave disposition/provenance unchanged and create no replacement Task/Event. Future reconsideration is rejected absent a separately authorized operation/identity contract. |
| RW42-D3-05 | Deferred disposition and Task finalization are atomic | On PostgreSQL, prove one TaskRuntime-owned transaction commits the SignalDisposition row, Task attribution/reason, task_execution Outcome, Task status=done, and task_completed Event together. Inject failures before commit and prove none of the bundle is durable; prove no independent disposition commit/session/transaction is opened. |
| RW42-D3-06 | Existing disposition without canonical Task history fails closed | Seed an existing Team/Signal disposition with a missing canonical Task, missing request Event, duplicate/malformed Event, or identity/fingerprint mismatch. An authorized request returns an integrity/provenance failure without creating/replacing Task/Event, synthesizing history, or mutating the disposition. |
| RW42-DISPATCH-01 | Unsupported Task kind remains queued and ignored | With only a pending `triage_signal` Task, `find_eligible_task()` returns `None`; direct dispatch raises `TaskNotDispatchable` before admission; Task remains pending with zero attempts and no lifecycle Events; dispatcher does not crash or loop |
| RW42-CR-01 | D1 single Task-creation authority and transaction ownership | All ten inventoried production Task writers delegate to named Control Room operations; each receives the caller's active Session, preserves existing authorization/transaction semantics, and never commits/rolls back independently. TaskRuntime follow-on creation uses its existing Session. Only the protected post-Team-lock recheck is surfaced as a typed retry-required outcome to the outer transaction owner, which rolls back and reinvokes in a fresh Session/transaction; at most three total invocations are permitted, then a typed retry-exhausted failure is terminal. A final Task-PK conflict is a separate terminal integrity failure and is never retried. |
| RW42-DB-01 | Logical-pair composite uniqueness | The Task-schema migration adds persisted `signal_id` and `identity_version` columns, a check requiring both for triage_signal and both NULL for every other Task type, plus the unique constraint on `(team_id, signal_id, identity_version)`. In a separate PostgreSQL proof, insert a row with a fabricated, different Task UUID but the same logical tuple and verify this composite constraint rejects it; demonstrate the composite constraint is responsible, independently of the Task primary key. Migration is required on the current audited schema. |
| RW42-DB-02 | Request Event partial uniqueness | The Event migration adds a PostgreSQL partial unique index on `events(task_id)` restricted to `type = 'triage_signal_requested'`; duplicate-history preflight detects and blocks ambiguous legacy history; real PostgreSQL proof demonstrates a second request Event for one Task is rejected by this index, independently of Event ID uniqueness |
| RW42-DB-03 | Exactly-one request Event | Creation commits Task and one well-formed request Event atomically; replay validates exactly one matching Event and rejects missing, duplicate, malformed, cross-Task, or inconsistent evidence. The unique index alone proves at-most-one, not existence |
| RW42-DB-04 | Migration preflight race protection | The migration acquires ACCESS EXCLUSIVE locks on tasks then events, reruns the exhaustive zero-history assertion after both locks are held, and performs DDL in the same transactional migration. A two-session PostgreSQL test proves earlier writers finish before the guard, later writers block until transaction end, and a non-zero assertion abort leaves schema/data unchanged |
| RW42-REPLAY-01 | Semantic replay equivalence | Requester identity and first-writer `as_of`/Team revision are excluded from the semantic fingerprint; original provenance/watermarks are immutable, validated, and returned unchanged. Advancing clock/revision alone does not conflict |
| RW42-SCOPE-02 | No adjacent feature expansion | No dispatcher, scheduler, model worker/provider, disposition persistence, or Thread mutation in RW4-2. Schema scope is limited to the two accepted uniqueness constraints plus the narrow triage-only Team-lock trigger required to make the concurrency protocol enforceable for every INSERT. No unrelated schema or runtime expansion |

Tests must include tampered/missing/duplicate Event evidence and rollback/crash-safe transaction outcomes. SQLite-only tests are insufficient for uniqueness-race and PostgreSQL lock claims. The two-session creator-race and migration-lock/guard tests are required, non-optional CI checks in the implementation PR, not an optional/manual job or a path-filtered/skipped job. It must use two real PostgreSQL sessions/connections against the supported PostgreSQL version. The implementation PR must record the exact tested head SHA, workflow run ID, required check name, and successful result. A green docs-only CI run, a local-only test, or a test present but not gating CI does not satisfy this requirement. Repository branch protection must require that check before merge. The current draft CI is documentation-only and does not claim to have executed this future concurrency proof.

## 10. Implementation sequence after decision acceptance

1. D1, all six D2 decisions, and D3-A/B/C are accepted. D1 ten-writer delegation and D2 migration `0020_rw4_task_identity` are implemented and merged. Reconcile and review the exact request Event v1 schema/fingerprint, creator lock/retry contract, and proof subset before Stage A closure. Historical repair remains unsupported; creator runtime validation, replay, and concurrency proof are Stage B obligations.
2. Keep this PR documentation-only. Do not implement or enable the Task creator in this stage.
3. Proceed to RW4-1 persistence only after its reviewed physical design (including cross-record integrity enforcement), requirement-to-test proof subset, and explicit authorization; D3 and D5 are accepted and reconciled.
4. Proceed to the separately authorized RW-5 canonical lock-helper/Team-revision/writer retrofit and prove the helper on real PostgreSQL.
5. Return to RW4-2 creator implementation only after RW4-1 and the RW-5 helper/retrofit have landed; freeze the exact adapter/request/principal types and Task/Event schema, then obtain separate implementation authorization.
6. Implement the narrow creator/replay path test-first, using the canonical helper paths in §6; no new framework or bespoke lock implementation.
7. Run focused tests, Ruff, Mypy, full suite, and disposable PostgreSQL migration/concurrency/rollback tests on the exact tested head.
8. Obtain one named independent review from someone other than the implementation author.
9. Reconcile `PLAN.md` and the authoritative Task/architecture documents only after implementation and evidence are accepted.

## 11. Decision record — D1–D6 accepted

| Decision | Accepted contract | Status |
|---|---|---|
| D1 Task-creation authority and trusted invocation | Control Room is the sole application Task-creation authority; typed principal and exact Team/`triage_signal` grant; only `active` Teams; host authentication required before production use and scheduled after R8 test; URL normalization deferred until after R8 test (exact matching meanwhile); greatest-version TeamPolicy under Team lock, fail closed | Accepted 2026-11-24 |
| D2 canonical UUIDv5 Task identity | Use UUIDv5 directly as `Task.id`; identity version `triage_identity_v1`; namespace `383bbdde-37be-4895-8fb7-1afa196b5cf7`; canonical name `triage_identity_v1|triage_signal|team:<team-uuid>|signal:<signal-uuid>`; accepted golden vector Team `00000000-0000-4000-8000-000000000001` + Signal `00000000-0000-4000-8000-000000000002` → Task `5b45ed53-a50f-51e8-ba81-ce52512aa922` | **Accepted — 2026-11-24** |
| D2 Task-schema uniqueness migration | Persist `signal_id` and `identity_version` on triage Tasks; require them for `triage_signal`; database unique constraint on `(team_id, signal_id, identity_version)` | **Accepted — 2026-11-24** |
| D2 requester/replay semantics | Independently authorize every caller; same immutable pins replay one Task; preserve original requester provenance outside semantic equivalence; changed pins conflict | **Accepted — 2026-11-24** |
| D2 disposition uniqueness | Separate unique `(signal_id, team_id)` constraint in RW4-1 | Deferred to RW4-1; not a D2 acceptance |
| D2 matching-pin ownership / D4a | Strict schema-v1 object; all four values code-owned and immutable for v1; TeamPolicy unchanged | **Accepted — 2026-11-24; actual values deferred to D4b** |
| D2 re-triage | Terminal v1 Task continues to occupy identity; changed pins conflict; v2 requires separate Operator decision and documented transition | **Accepted — 2026-11-24** |
| D2 creation watermark | Immutable first-writer `as_of` and Team revision stored in request Event; validated/returned unchanged on replay, excluded from semantic fingerprint; RW4-3 revalidates current state | **Accepted — 2026-11-24** |
| D2 request Event cardinality | Partial unique index on `events(task_id)` for `triage_signal_requested`, plus atomic Task/Event creation and replay validation; index enforces at-most-one | **Accepted — 2026-11-24; migration/proof still gated** |
| D3-A Signal eligibility | No Signal lifecycle/status column; eligibility derives from canonical Signal/Snapshot integrity and provenance plus active-Team, caller-authorization, and source/domain/policy checks; existing Team/Signal disposition excludes another v1 decision | **Accepted — 2026-11-25** |
| D3-B Task terminality | TaskRuntime owns lifecycle; pending/running follow runtime admission/recovery; done/failed are terminal; terminal v1 identity remains occupied | **Accepted — 2026-11-25** |
| D3-C terminal deferred | Deferred disposition is immutable/terminal in v1; its Task completes `done`; technical failures remain TaskRuntime retry/recovery and may end `failed`; no ordinary refinement | **Accepted — 2026-11-25** |
| D4.1 exact duplicate detection | Exact raw content-hash equality within one Team's intake history regardless of origin; cross-Team and near-duplicate matches excluded | **Accepted — 2026-11-25; persistence design/proof open** |
| D4.1a canonical duplicate winner | First successfully committed Signal for a Team + exact content hash; database arbitrates concurrent first arrivals; association remains stable | **Accepted — 2026-11-25; no persistence implementation authorized** |
| D4.2 existing-Thread matcher shape | Same-Team/domain active or dormant Threads, resolved excluded; supports/challenges evidence only; same-Team ingestion and Snapshot/hash provenance; compatible pinned projections; deterministic score/unique winner or defer. D4.2 matching alone does not authorize reactivation; the narrow dormant-winner exception is governed by accepted D6 and remains gated on RW4-5 implementation/proof. | **Accepted — 2026-11-25; thresholds, margin, bounds, score serialization, pins and query cost open** |
| D4.3 new-Thread eligibility | Disable automatic Thread creation in v1; no qualifying match or ambiguous/insufficient evidence becomes terminal deferred; no URL/model title fallback | **Accepted — 2026-11-25** |
| D5.1–D5.4 disposition contract | Exactly matched/duplicate/deferred; accepted reference matrix; six stable deferred reasons; technical-failure exclusions; Task-attributed Outcome and terminal Event atomically committed with disposition by TaskRuntime | **Accepted — 2026-11-25; physical persistence design and implementation remain gated** |
| D6.1–D6.6 dormant Thread reactivation | Matched-only reactivation of an unambiguous dormant winner with no active winner; preserve `last_updated_at`; atomic TaskRuntime commit and immutable `thread_reactivated` Event; increment Team revision; canonical RW-5 locks; DB-enforced replay/recovery | **Accepted — 2026-11-25; RW4-5 implementation/proof separately gated** |
| Risk acceptance — canonical Task identity uniqueness migration | Persisted `signal_id`/`identity_version` and database unique constraint on `(team_id, signal_id, identity_version)`; audited schema requires Task migration | **Accepted — 2026-11-24; implementation still gated** |
| RW4-2 implementation | Requires accepted D1/D2, reviewed proof subset, lock-order compatibility, and explicit authorization | Not authorized |

**No implementation authorization is requested or implied by this draft or this reconciliation PR.**


## 12. Accepted D6 — dormant Thread reactivation (2026-11-25)

D6.1–D6.6 are accepted (issue #195). This is a decision contract, not implementation authorization.

1. **D6.1 — matched-only trigger (Option A).** A dormant Thread is eligible for reactivation only when a valid `triage_signal` deterministic matcher selects it as the unambiguous winner and no active candidate wins. Reactivation is part of that triage Task's Kernel commit. There is no standalone Operator, background, `update_thread`, `operator_update`, decay, or model-directed reactivation path.
2. **D6.2 — timestamp (Option A).** Preserve `Thread.last_updated_at`; do not mutate it on reactivation or add a dedicated reactivation timestamp projection. An immutable DB-timestamped `thread_reactivated` Event is the authoritative history record.
3. **D6.3 — atomic transition.** In one TaskRuntime-owned transaction, revalidate the dormant target and matcher decision, transition `dormant → active`, write exactly one Task-attributed reactivation Event, write the matched SignalDisposition, and commit TaskRuntime's terminal Outcome, Task status/completion time, and `task_completed` Event. All commit or roll back together. Kernel persistence uses the active Session and does not own transaction boundaries.
4. **D6.4 — revision/stale fencing.** Use the frozen RW-5 PostgreSQL clock and Team revision protocol. Increment Team `world_memory_revision` for this lifecycle transition because it changes the candidate set. Revalidate Team eligibility, Thread Team/domain/status, matcher winner, and relevant Hypothesis/evidence watermarks under the canonical locks. A stale assessment receipt cannot authorize the transition.
5. **D6.5 — lock/race protocol.** Use only the canonical RW-5 helper and order: Task `FOR UPDATE` → Team `FOR NO KEY UPDATE` → sorted Thread `FOR NO KEY UPDATE` → sorted Hypothesis `FOR NO KEY UPDATE`. No bespoke helper or alternate lock order. Prove decay-first and triage-first interleavings on disposable PostgreSQL, including revision and Hypothesis-watermark observations. RW-5 first-release decay remains confidence-only and gains no Thread lifecycle ownership.
6. **D6.6 — replay/recovery.** A committed replay returns the canonical disposition and Task result without another Thread transition/Event. Enforce at-most-one reactivation Event at the DB boundary. Lost responses resolve to the committed result; pre-commit failures leave no partial bundle; inconsistent status/Event/Task history fails closed without repair or synthesized history. TaskRuntime alone owns retry, interruption recovery, and terminalization.

**Still required before implementation:** exact Event schema/identity and DB uniqueness; cross-record Team/domain/Task/Signal integrity; stale-receipt fencing; complete lock-row set; both two-session PostgreSQL race proofs; commit/rollback/lost-response/replay/interruption/inconsistency proofs; review of any RW3.4 residuals touched; independent requirement-to-test review; exact-head hosted CI and disposable-PostgreSQL local verification; and separate explicit RW4-5 implementation authorization. Any future transition that makes a Thread unavailable to triage must define its own durable recovery/reconsideration path before shipping. D6 does not authorize a dormancy writer.


## Stage A delivery reconciliation (2026-11-27)

D1 existing-writer centralization is implemented by PR #207/#208: ten production producers delegate to eight named Control Room operations. D2 canonical Task identity schema is implemented by PR #203 and migration `0020_rw4_task_identity.py`. These are delivered prerequisites, not the triage creator. The exact immutable request Event v1 payload, canonical JSON/hash rules, semantic replay equivalence, and transaction/lock/retry ownership are frozen in [RW4-2 Stage A contract closure](rw4-2-stage-a-contract-closure.md). Stage B remains unimplemented and unauthorized until RW4-1 and the separately authorized RW-5 canonical helper/Team-revision/writer retrofit have landed with real PostgreSQL proofs.
