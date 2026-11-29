# R8 bounded internal technical-run proposal

**Status:** proposed preparation only; not execution-authorized.
**Development state:** Pre-R8-ready.
**Remaining scope:** one independent C-01 technical run, currently **blocked on database-identity observability correction**. The historical CG-01 attempt is recorded separately as INCONCLUSIVE and must not be rerun to reconstruct missing evidence.
**Authority:** the accepted [result-recording protocol](r8-internal-test-result-recording-protocol.md) and [scope/proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md).

## 1. Decision boundary

This proposal now covers only the remaining C-01 bounded technical run. It is not a campaign, product-value experiment, treatment comparison, RWN-01 run, or R8-ready transition.

No scenario may start until the Operator explicitly authorizes that scenario against the final exact source SHA, environment, and command. Authorization for CG-01 does not authorize C-01, and vice versa. Do not execute either scenario as part of PR validation.

## 2. Frozen technical-run baseline

The following revisions are the immutable baseline for preparing the remaining C-01 bounded technical run. The source baseline is the exact current `main` commit after PR #229 merged.

| Baseline element | Exact revision | Meaning |
|---|---|---|
| **Source baseline / main** | `eacb3b3bfe06f1daef8cc78542341719c88803fc` | Exact merged `main` SHA, including the frozen scenario tests, identity manifests, recording protocol, targeted runner, and C-01 observability preflight. |
| **Scenario scope and proof contract** | PR #223 merge commit `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2` | CG-01 + C-01 scope, expected proof, cardinality, limitations, and stop conditions. |
| **Result-recording protocol** | PR #224 merge commit `6c9732b41f3a701ecb11ce2b4bbab7a6e40badc4` | Run identity, authorization, evidence, dispositions, artifacts, checksums, and retry rules. |
| **Disposable PostgreSQL runner** | PR #225 merge commit `b5d6a79c85e30f0dd41ed40b5c86e3fb7a60e001`, extended by PR #229 merge commit `eacb3b3bfe06f1daef8cc78542341719c88803fc` | Targeted pytest-node invocation, static checks, role/migration setup, exact Alembic head/current output, migration-connection-only `session_user`/`current_user`/PostgreSQL version observation (the test-connection identity remains a documented blocker), and verified cleanup behavior. |
| **Scenario identity-manifest instrumentation** | PR #226 merge commit `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4` | Test-only generated-identity and observed-cardinality output for both frozen scenario tests. |

The source baseline was verified against GitHub after PR #229 merged: `main` and `eacb3b3bfe06f1daef8cc78542341719c88803fc` are identical, with zero commits ahead or behind. The exact source SHA above is the required checkout for C-01 unless a later reviewed baseline is explicitly adopted. PR #229 is test/runner-only; it does not change production code, schema, migrations, grants, or roles.

The scenario contract, recording protocol, runner, and test instrumentation revisions are separately identified to make their responsibilities and provenance unambiguous. They are all included in the pinned source tree; the separate revision pins are traceability anchors, not instructions to mix files from different checkouts.

Any change to the source SHA, scenario contract, protocol, runner, test node, or command after authorization requires a fresh authorization decision.

## 3. Separate run definitions

### 3.1 CG-01 — historical attempt; no rerun

- Scenario: `CG-01`.
- Test node: `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence`.
- Historical Run ID: `R8IT-CG01-20261128T1812Z-01`.
- Historical execution source SHA: `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4`.
- Historical record: [CG-01 conversation-preserved execution record](../testing.md#cg-01-bounded-technical-run--conversation-preserved-record-2026-11-28); disposition remains **INCONCLUSIVE** because required independent environment/database/transcript observations were not retained.
- **Do not rerun CG-01 to reconstruct the historical record.** The current source baseline below applies to the remaining C-01 run.

### 3.2 C-01 — remaining bounded run

- Scenario: `C-01`.
- Test node: `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update`.
- Run ID: assign immediately before execution using `R8IT-C01-<UTC timestamp>-01`.
- Command, from repository root in PowerShell:

```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update",
    "-s"
  )
```

Frozen synthetic fetch input from the exact test source: `_CONTENT = b"Market report: supply increased by 5 percent."`; SHA-256 `3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`; `_QUOTE = "supply increased by 5 percent"`; source type `rss`; generated origin `https://news.example.test/feed/<uuid>` (unique per test, never contacted over the network). The test derives quote offsets from these same ingested Snapshot bytes. The immutable PostgreSQL image digest above is required for this packet.

Expected evidence includes the frozen one-Team/one-policy/one-source cardinality; accepted Strategy proposal and Plan/PlanAction; one Plan-materialized `ingest_source` Task; exactly one FakeFetcher request with the fixed synthetic bytes; one Signal/Snapshot with exact source provenance and hash; one source-attributed intake Event and one source Task completion Event; the existing evaluation follow-on; one authenticated Operator update Task; one low-confidence Hypothesis and exact Snapshot-backed EvidenceLink; exactly one request/commit/completion Event for the Operator Task; exact replay preserving Task/Outcome identity and business-write cardinality; zero ConfidenceChanges before and after replay; and zero TeamExperienceChunk at all required checkpoints.

This run does not test live network/provider behavior, Thread creation, retrieval/Context, retained-experience use, cross-origin canonicalization, triage/disposition, treatment, or scoring.

### 3.3 C-01 preflight observability added by PR #229

The exact merged source now emits the following additional observations during the selected test/runner invocation:

- `ALEMBIC_HEAD` and `ALEMBIC_CURRENT`, after asserting exactly one head and equality of current/head.
- `DATABASE_ROLE_OBSERVATION`, queried through `DATABASE_URL`, reports the migration connection identity (`watch_migrator`) and PostgreSQL server version. It does **not** report the C-01 test connection identity.
- The runner assigns `TEST_DATABASE_URL` to the isolated bootstrap administrator, and `tests/conftest.py` resolves its `database_engine` from `TEST_DATABASE_URL` through `core.database_config.resolve_test_database_url`. Therefore, C-01 database operations execute through that test connection, not the `DATABASE_URL` migration connection.
- **Blocking evidence gap:** PR #229 does not emit `session_user`/`current_user` for `TEST_DATABASE_URL`. The accepted recording protocol requires effective identities for relevant connections. Before C-01 execution, a separately reviewed runner correction must emit clearly labeled observations for both migration (`DATABASE_URL`) and test (`TEST_DATABASE_URL`) connections. This is observation only; do not change grants, role assignments, or test behavior to close the gap.
- Manifest fields `fake_fetcher_request_origins`, `fake_fetcher_request_source_types`, `intake_event_count`, `operator_confidence_change_count`, `operator_confidence_change_count_after_replay`, and `team_experience_after_intake`.
- Test assertions require zero TeamExperienceChunk immediately after intake and zero Operator ConfidenceChange both before and after exact replay.

These are test/runner observations and assertions, not a C-01 execution result. The ordinary PR CI run is code validation only.

## 4. Shared environment and execution controls

For the C-01 invocation:

1. Start a new PowerShell transcript at a non-repository evidence location whose filename includes the Run ID. Stop the transcript in a `finally` block.
2. Record OS and PowerShell versions, Python/uv versions, Docker Engine version, PostgreSQL image digest, repository SHA, working directory, exact command, and UTC start/end times.
3. Use the immutable image `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` with `-Image`; record the exact digest in the run manifest. Do not substitute the mutable `pgvector/pgvector:pg16` tag.
4. Let the runner provision roles and apply migrations. Record the sole Alembic head/current revision and separately labeled effective identities for both the migration and test connections. The current merged runner observes only `DATABASE_URL`; C-01 remains blocked until `TEST_DATABASE_URL` identity is also emitted and verified. Do not infer identity from a DSN label.
5. Keep static checks enabled. Each invocation runs Ruff, Mypy, migrations, and only its selected pytest node.
6. Verify the runner's final cleanup output: container absent, every captured anonymous volume absent, and tracked environment variables restored exactly.
7. Preserve the raw transcript, sanitized copy, SHA-256 checksum, and per-scenario expected/observed evidence record. Never put credentials or connection strings in artifacts.

Run only the C-01 selector in this invocation, using a fresh disposable database and a unique Run ID.

## 5. Identity-manifest capture

The frozen C-01 test emits exactly one structured `R8_IDENTITY_MANIFEST=` JSON line after its assertions and replay checks. The line contains generated identifiers and observed cardinalities from that test execution; it is not a precomputed or reconstructed manifest.

The C-01 command in §3.2 includes pytest's `-s` option so the manifest is written to the PowerShell transcript rather than being hidden by pytest output capture. Retain the complete line verbatim in the run record and preserve the raw transcript before producing any sanitized copy.

The manifest supplements, but does not replace, the expected-versus-observed evidence table, durable-state evidence, exact source/environment pins, or verified cleanup required by the accepted recording protocol. Do not infer unreported values or broaden database grants to fill an evidence gap.

## 6. Explicit authorization request

No execution is authorized by this proposal. First close the database-identity observability gap described in §3.3 with a separately reviewed test/runner-only correction. Then re-pin the exact `main` SHA and command in this proposal. Only after that, before C-01, submit and obtain explicit authorization for:

- C-01 specifically (CG-01 is not eligible for rerun under this proposal);
- its assigned Run ID;
- the then-current exact `main` source SHA after the identity-observability correction is merged, plus the scenario-contract revision from §2; the present `eacb3b3bfe06f1daef8cc78542341719c88803fc` is only the pre-correction baseline and must not be used for execution;
- the exact PowerShell command and immutable PostgreSQL image digest;
- the C-01 synthetic bytes/hash/quote and manifest observations in §§3.2 and 5;
- the transcript/artifact location and cleanup procedure.

A correction after a failed run must be reviewed and authorized before a new attempt. Preserve the original run record unchanged.
