# C-01 disposable application-identity preparation

**Status:** Prepared for review; no C-01 scenario was invoked.
**Scope:** C1–C4 preparation only. This document does not authorize a scenario run, Run ID allocation, evidence creation, or R8-ready transition.

## C1 — Correct evidence interpretation

The 2026-12-01 C-01 behavioral scenario and its evidence-recording protocol remain PASS for the exact frozen path. That execution used the bootstrap `watch_test` identity for application operations. The wrapper's `APP_TEST_DATABASE_ROLE_OBSERVATION` proves only that the `watch_test_app` credentials can connect; it is not an application-session observation. The historical transcript correctly lacks `APPLICATION_SESSION_ROLE_OBSERVATION` because C-01 did not select the opt-in fixture. No historical transcript, hash, Run ID, or disposition is changed.

## C2 — Application-session dependency audit

The frozen scenario's application service graph is:

| Service | Role in C-01 | Required app-role surfaces |
|---|---|---|
| `TaskRuntime` | Admit/finalize Strategy, Plan, source and follow-on Tasks | Task column INSERT/UPDATE and native Task-row locks; Event/Outcome INSERT; Team/TeamPolicy lock helpers |
| `StateAssessmentBuilder` | Build Strategy context | SELECT-only reads |
| `StrategyService` | Persist accepted Strategy proposal | Event INSERT; native Task-row locks; Team/TeamPolicy/Objective lock helpers |
| `PlanService` | Create Plan and source Task | Plan/PlanAction/Task INSERT; Plan/Task column UPDATE and native Plan-row locks; Team/TeamPolicy/Objective/Event lock helpers |
| `TaskDispatcher` | Execute configured source Task using FakeFetcher | Task UPDATE and native Task-row locks; Signal/Event INSERT; Team/TeamPolicy lock helpers; filesystem SnapshotStore |
| `OperatorApplicationAdapter` | Commit Hypothesis and EvidenceLink; replay idempotently | Task INSERT/UPDATE and native Task-row locks; Event/Outcome/Hypothesis/EvidenceLink INSERT; Team/Thread/TeamPolicy lock helpers |
| `IngestionService` (nested under `TaskDispatcher`) | Persist the fetched source as a Signal | Signal/Event INSERT; native Task-row lock; Team/TeamPolicy lock helpers; SnapshotStore writes content outside PostgreSQL |
| `WorldMemoryCommitService` (nested under `OperatorApplicationAdapter`) | Atomically commit the Operator proposal set | Task native lock; Hypothesis/EvidenceLink/Event INSERT; Team/Thread lock helpers; SELECT on Signal/Snapshot provenance |

The existing disposable `watch_test_app` allow-list covers the listed write columns and fixed lock helpers for Team, TeamPolicy, Thread, Objective, and Event. Task, Plan, and Hypothesis retain native row locks because the role has UPDATE on actual writer columns. The C-01 exercised branch does not invoke the specialized LearningChange/KnowledgeItem lifecycle and review branches in `TaskRuntime`, nor the separate learning-change approval paths in `OperatorApplicationAdapter`; those broader workflows are not claimed as covered by this C-01 identity preparation. The path uses no Team/TeamPolicy/Thread/Objective writes. Test setup, durable-state assertions, manifest construction, and cleanup remain on bootstrap `session_factory`; application service constructors use the selected C-01 factory. SnapshotStore is filesystem-backed and does not use a database session.

This is a source-level dependency/grant alignment audit, not a claim that the full path has already succeeded under `watch_test_app`. CI's default run remains on bootstrap identity.

## C3 — Opt-in application identity wiring

The C-01 test now receives a separate `c01_session_factory`. By default it returns the existing bootstrap `session_factory`. Only when `WATCH_C01_USE_APPLICATION_TEST_IDENTITY=1` does it resolve `application_session_factory`, which authenticates and executes as `watch_test_app` and emits `APPLICATION_SESSION_ROLE_OBSERVATION` on the first actual application Session connection. The six application services listed above receive this selected factory. Fixture setup, assertions, and cleanup remain bootstrap operations.

The opt-in also activates the existing Python loopback-only socket guard. This guard is not an OS firewall or a complete native-code sandbox; the C-01 source path continues to use its synthetic FakeFetcher fixture. The on-demand wrapper now exposes an explicit `-UseApplicationTestIdentity` switch. Before Run ID allocation, that switch verifies that the pinned source test blob is the authorized test blob and that the pinned source actually wires C-01 through `c01_session_factory` and `application_session_factory`; it refuses incompatible source pins before any scenario attempt. It then sets the opt-in only for the selected runner invocation, records the choice in the transcript and metadata, restores the caller's prior environment value/presence, and requires exactly one valid `APPLICATION_SESSION_ROLE_OBSERVATION` when enabled. The default mode removes any inherited opt-in for the invocation and rejects an unexpected application-session observation. The wrapper remains preparation-only. Its revised contract requires the authorizing operator to supply the exact execution-packet Git blob SHA; the wrapper verifies that SHA against the checked-out packet before Run ID allocation and records it separately from the scenario-freeze SHA. The execution packet cannot embed its own final blob SHA, so that value must be supplied externally in the separate authorization. Do not execute C-01 with this preparation branch.

## C4 — Non-scenario regression coverage

Added regression coverage for:

- default selection returns bootstrap factory without resolving the app fixture;
- explicit opt-in resolves only `application_session_factory`;
- all six C-01 application service constructors use the selected factory;
- C-01 opt-in activates the loopback-only network guard.

These tests inspect wiring, fixture selection, and the wrapper's on-demand gate only. The C-01 scenario test is skipped by default, including ordinary CI; only the on-demand wrapper sets `WATCH_C01_ON_DEMAND_EXECUTION=1` for its one selected invocation and restores the caller's prior environment. The contract tests do not connect to PostgreSQL, invoke the C-01 scenario, allocate a Run ID, or create evidence.

## Remaining gates

Before any future C-01 app-identity execution: refresh the wrapper, test, preparation-document, and executable-source pins in a revised execution packet; record the final execution-packet blob SHA in the separate authorization (not inside the packet itself); run ordinary CI; review the final diff and exact head; then obtain a separate explicit authorization for one scenario invocation. PR #267 merged on 2026-12-01; its reconciliation is part of main. The project remains Pre-R8-ready.
