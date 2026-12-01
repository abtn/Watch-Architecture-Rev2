# C-01 evidence-capture preparation

**Status:** D1 source audit and D2 bounded wrapper/test development prepared for review. No C-01 scenario was invoked, no Run ID was allocated, and no database or production state was changed.

**Preparation baseline:** `main` at `8a48d090d823336e53e3f9d2aacdeb5036622ccd` (PR #265 merge).

## 1. D1 — current-source audit

The current one-source integration remains the frozen test-only scenario in `tests/test_c01_intake_to_operator_update.py` (blob `54ed867cc9ef4fd35c4193cbd061269d23645044`).

Observed source contracts:

- The test emits exactly one `R8_IDENTITY_MANIFEST=` JSON line after its assertions and before its fixture cleanup. Its identity object includes Team/Policy/Objective, Strategy, Plan/PlanAction, source Task, evaluation follow-on Task, Thread, Signal/Snapshot, Operator request/Task, Hypothesis, EvidenceLink, and Outcome identities.
- Its observations expose the one fake fetch, exact synthetic origin and `rss` source type, intake and Task-completion cardinalities, Operator request/commit/completion cardinalities, EvidenceLink/Outcome counts, replay identity, zero ConfidenceChanges, and zero TeamExperienceChunk counts at four checkpoints.
- The disposable PostgreSQL runner emits the migration, test, and app-test database role observations; verifies Alembic current/head; runs Ruff/Mypy unless skipped; runs the selected pytest node; restores its tracked environment variables; and removes the container and anonymous volumes.
- The historical C-01 record in `docs/testing.md` records a passing behavioral test but an INCONCLUSIVE evidence disposition because the required manifest was not found in the retained raw transcript and no sanitized excerpt was supplied.

The integration itself does not need another implementation. The gap is the outer evidence-capture contract: the manifest and role observations must be demonstrably present in the retained raw artifact, and the excerpt and metadata must be produced from that same immutable raw artifact.

## 2. D2 — minimal correction

The proposed `scripts/verification/C-01-one-source-evidence-on-demand.ps1` wrapper captures every output stream from the existing disposable runner and writes each emitted line directly to the raw evidence transcript while also displaying it. It then validates the manifest from the raw file itself, not from separately pasted console output.

The wrapper pins the exact source commit, scenario freeze, preparation audit, C-01 test blob, disposable runner blob, and its own explicitly authorized blob. It verifies clean `main`, exact live `origin/main`, repository origin, detached source checkout, and local presence of the immutable PostgreSQL image before allocating a formal Run ID. A Run ID is allocated only after preflight and is consumed as soon as the runner invocation begins. No retry path exists.

Evidence validation requires one manifest line, well-formed identity UUIDs, the frozen synthetic HTTPS source, one fake fetch, expected terminal/event/evidence cardinalities, exact replay identity, zero ConfidenceChanges and TeamExperienceChunk counts, role-observation records, runner success markers, environment restoration, and container/volume cleanup. The wrapper writes a separate selected-line excerpt and metadata containing SHA-256 hashes for both files.

The wrapper does not change the integration test, runner, production code, schema, migrations, grants, or database roles. It does not invoke C-01 during preflight or verification.

## 3. Verification boundary and remaining review

The new regression test is a static contract test for the wrapper's key ordering and capture/validation markers. Exact-head hosted CI is required before merge. This preparation PR's CI must not be described as a C-01 execution or as proof of the local Docker/Windows execution path.

Before any future scenario run, prepare a separate authorization packet against the merged wrapper blob and current exact source pins. That authorization must specify the exact command, image, test node, identity observations, evidence directory, and cleanup contract. This PR itself authorizes no scenario execution.

## 4. Explicit exclusions

- No C-01 or CG-01 invocation; no Run ID allocation or evidence directory creation.
- No live network, publisher material, provider/model call, or production credential.
- No persistent database, production runtime, schema/migration, grant, role, or Task-authority change.
- No retrieval/Context, Team Experience, SignalDisposition, triage, cross-origin canonicalization, treatment/scoring, or R8-ready transition.
