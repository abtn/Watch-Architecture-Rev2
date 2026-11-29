# R8 bounded internal technical-run proposal

**Status:** C-01 bounded technical run executed; behavioral test PASS; overall recording-protocol disposition INCONCLUSIVE — EVIDENCE / OBSERVABILITY. No further scenario execution is authorized by this result.
**Development state:** Pre-R8-ready.
**Execution record:** C-01 was separately authorized and executed once on 2026-11-29 as Run ID `R8IT-C01-20261129T080231Z-01` against the frozen executable baseline. The targeted test and live observations passed, but the raw transcript did not contain the required manifest line and no sanitized human-readable excerpt was supplied; the overall run disposition is INCONCLUSIVE. See [the C-01 execution record](../testing.md#c-01-bounded-technical-run--execution-record-2026-11-29). Historical CG-01 remains INCONCLUSIVE and must not be rerun to reconstruct missing evidence.
**Authority:** the accepted [result-recording protocol](r8-internal-test-result-recording-protocol.md) and [scope/proof freeze](r8-ready-internal-test-scope-and-proof-freeze.md).

## 1. Decision boundary

This proposal records the completed C-01 bounded technical run and its frozen execution contract. It is not a campaign, product-value experiment, treatment comparison, RWN-01 run, or R8-ready transition.

C-01 execution required and received a separate explicit Operator authorization against the exact source SHA, run ID, immutable image digest, command, and evidence location recorded in `docs/testing.md`. This authorization was specific to the single recorded attempt. It does not authorize a retry, another scenario, or a campaign. Authorization for CG-01 does not authorize C-01, and vice versa. Do not execute either scenario as part of PR validation.

## 2. Frozen technical-run baseline

The following revisions identify the immutable baseline used for the recorded C-01 bounded technical run. The executable source baseline is the exact `main` commit immediately after PR #231 merged. PR #232 subsequently changed this proposal only; it did not change the runner, scenario tests, or other executable files. Therefore, pin the C-01 checkout to `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd`, not to the later documentation-only `main` commit.

| Baseline element | Exact revision | Meaning |
|---|---|---|
| **Executable source baseline** | `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` | Exact executable baseline immediately after PR #231 merged, including the frozen scenario tests, identity manifests, recording protocol, targeted runner, and separate migration/test database identity observations. |
| **Scenario scope and proof contract** | PR #223 merge commit `634ffd24fbaaa1ee531c876ca4f529d89e4d49e2` | CG-01 + C-01 scope, expected proof, cardinality, limitations, and stop conditions. |
| **Result-recording protocol** | PR #224 merge commit `6c9732b41f3a701ecb11ce2b4bbab7a6e40badc4` | Run identity, authorization, evidence, dispositions, artifacts, checksums, and retry rules. |
| **Disposable PostgreSQL runner** | PR #225 merge commit `b5d6a79c85e30f0dd41ed40b5c86e3fb7a60e001`, extended by PR #229 merge commit `eacb3b3bfe06f1daef8cc78542341719c88803fc` and PR #231 merge commit `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` | Targeted pytest-node invocation, static checks, role/migration setup, exact Alembic head/current output, separately labeled `session_user`/`current_user`/PostgreSQL version observations for migration (`DATABASE_URL`), bootstrap fixture (`TEST_DATABASE_URL`), and non-superuser application-test (`WATCH_TEST_APP_DATABASE_URL`) connections, and verified cleanup behavior. |
| **Scenario identity-manifest instrumentation** | PR #226 merge commit `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4` | Test-only generated-identity and observed-cardinality output for both frozen scenario tests. |

The executable source baseline was verified against GitHub immediately after PR #231 merged: `main` and `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd` were identical, with zero commits ahead or behind. PR #232 is documentation-only, so the C-01 runner and scenario implementation remain byte-for-byte at that executable baseline. The exact source SHA above is the required checkout for C-01 unless a later reviewed executable baseline is explicitly adopted. PRs #229 and #231 are test/runner-only; they do not change production code, schema, migrations, grants, or roles.

The scenario contract, recording protocol, runner, and test instrumentation revisions are separately identified to make their responsibilities and provenance unambiguous. They are all included in the pinned source tree; the separate revision pins are traceability anchors, not instructions to mix files from different checkouts.

Any change to the source SHA, scenario contract, protocol, runner, test node, or command after authorization requires a fresh authorization decision.

## 3. Separate run definitions

### 3.1 CG-01 — historical attempt; no rerun

- Scenario: `CG-01`.
- Test node: `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence`.
- Historical Run ID: `R8IT-CG01-20261128T1812Z-01`.
- Historical execution source SHA: `19a46fef615c5b4c1d18cd8092d6e70b7dbaa1b4`.
- Historical record: [CG-01 conversation-preserved execution record](../testing.md#cg-01-bounded-technical-run--conversation-preserved-record-2026-11-28); disposition remains **INCONCLUSIVE** because required independent environment/database/transcript observations were not retained.
- **Do not rerun CG-01 to reconstruct the historical record.** The executable source baseline below is the one used for the recorded C-01 attempt.

### 3.2 C-01 — executed bounded run

- Scenario: `C-01`.
- Test node: `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update`.
- Run ID: `R8IT-C01-20261129T080231Z-01` (assigned before execution).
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

### 3.3 C-01 database-identity observability — PRs #229 and #231

The exact merged source emits the following observations during the selected test/runner invocation:

- `ALEMBIC_HEAD` and `ALEMBIC_CURRENT`, after asserting exactly one head and equality of current/head.
- `MIGRATION_DATABASE_ROLE_OBSERVATION`, queried through `DATABASE_URL`, reports `session_user`, `current_user`, and PostgreSQL server version for the migration connection.
- `TEST_DATABASE_ROLE_OBSERVATION`, queried through `TEST_DATABASE_URL`, reports the same fields for the bootstrap connection used by the broad pytest database fixtures and fixture setup/cleanup.
- `APP_TEST_DATABASE_ROLE_OBSERVATION`, queried through `WATCH_TEST_APP_DATABASE_URL`, reports the same fields for the separate non-superuser `watch_test_app` connection. This runner probe proves the app credentials and role, but is not by itself proof that a scenario's application Session used that identity.
- `tests/conftest.py` resolves its `database_engine` from `TEST_DATABASE_URL` through `core.database_config.resolve_test_database_url`. The two observations therefore distinguish the migration connection from the connection used for C-01 test database operations.
- The runner assigns `TEST_DATABASE_URL` to the isolated bootstrap administrator and `WATCH_TEST_APP_DATABASE_URL` to `watch_test_app`. These describe configured connection targets, not substitutes for observed identity: capture all three emitted connection observations verbatim. If a scenario is separately authorized to use `watch_test_app`, its test must additionally emit `APPLICATION_SESSION_ROLE_OBSERVATION` from the actual Session used for application operations. Do not infer or hardcode identity values in advance.
- The two observations emit no DSNs or credentials. PR #231 changes observation only; it does not alter grants, role assignments, migrations, or test behavior.
- Manifest fields `fake_fetcher_request_origins`, `fake_fetcher_request_source_types`, `intake_event_count`, `operator_confidence_change_count`, `operator_confidence_change_count_after_replay`, and `team_experience_after_intake`.
- Test assertions require zero TeamExperienceChunk immediately after intake and zero Operator ConfidenceChange both before and after exact replay.

The identity-observation implementation gap is closed. These runner observations and test assertions are not a C-01 execution result. PR #231 exact-head CI validates the runner change and repository test suite; it is not a C-01 scenario run. No post-merge workflow run or status checks were returned for merge commit `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd`; the exact PR-head CI run completed successfully before merge.

## 4. Shared environment and execution controls

For the C-01 invocation:

1. Start a new PowerShell transcript at a non-repository evidence location whose filename includes the Run ID. Stop the transcript in a `finally` block.
2. Use the reviewed runner's checked-command relay: native stdout/stderr is merged, each line is written through PowerShell `Write-Host`, and the native exit code is emitted as `NATIVE_COMMAND_EXIT_CODE=<integer>`. This is necessary for child-process output to be included in the transcript; it does not replace post-run verification.
3. Record OS and PowerShell versions, Python/uv versions, Docker Engine version, PostgreSQL image digest, repository SHA, working directory, exact command, and UTC start/end times.
4. Use the immutable image `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f` with `-Image`; record the exact digest in the run manifest. Do not substitute the mutable `pgvector/pgvector:pg16` tag.
5. Let the runner provision roles and apply migrations. Record the sole Alembic head/current revision and preserve `MIGRATION_DATABASE_ROLE_OBSERVATION`, `TEST_DATABASE_ROLE_OBSERVATION`, and `APP_TEST_DATABASE_ROLE_OBSERVATION` verbatim. Each must include the observed `session_user`, `current_user`, and PostgreSQL server version. For a scenario using `watch_test_app`, also preserve the actual-session `APPLICATION_SESSION_ROLE_OBSERVATION`. Do not infer identity from a DSN label; the exact values are run evidence and cannot be populated from configuration in advance.
6. Keep static checks enabled. Each invocation runs Ruff, Mypy, migrations, and only its selected pytest node.
7. Verify the raw transcript contains exactly one scenario manifest, exactly one of each database identity observation, the expected native exit-code markers, and final cleanup/environment-restoration messages. Parse a copy of the manifest JSON; do not reconstruct it.
8. Verify the runner's final cleanup output: container absent, every captured anonymous volume absent, and tracked environment variables restored exactly.
9. Stop and checksum the raw transcript before extracting a separate sanitized human-readable excerpt. Record redactions and checksum the excerpt separately. Never put credentials or connection strings in artifacts.

Run only the C-01 selector in this invocation, using a fresh disposable database and a unique Run ID.

## 5. Identity-manifest capture

The frozen C-01 test emits exactly one structured `R8_IDENTITY_MANIFEST=` JSON line after its assertions and replay checks. The line contains generated identifiers and observed cardinalities from that test execution; it is not a precomputed or reconstructed manifest.

The C-01 command in §3.2 includes pytest's `-s` option to disable pytest output capture. The reviewed disposable runner explicitly relays native stdout/stderr through PowerShell `Write-Host` and records each native exit code, making the manifest and database identity observations available to the PowerShell transcript. This fixes the identified output-relay gap; it does not by itself establish transcript completeness. After the run, verify exactly one manifest line and exactly one of each database identity observation in the raw transcript, parse a copy of the manifest JSON, then checksum the untouched transcript before creating and separately checksumming the sanitized excerpt. Retain the complete manifest line verbatim.

The manifest supplements, but does not replace, the expected-versus-observed evidence table, durable-state evidence, exact source/environment pins, or verified cleanup required by the accepted recording protocol. Do not infer unreported values or broaden database grants to fill an evidence gap.

## 6. Authorization and execution disposition

The Operator explicitly authorized the single C-01 attempt recorded in `docs/testing.md`. The authorization covered C-01, Run ID `R8IT-C01-20261129T080231Z-01`, exact executable source baseline SHA `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd`, the scenario-contract revision, exact PowerShell command, immutable PostgreSQL image digest, synthetic input/manifest contract, and evidence location/cleanup procedure. The targeted behavioral test passed, but the overall result-recording protocol disposition is INCONCLUSIVE — EVIDENCE / OBSERVABILITY: the supplementary transcript marker search did not locate the emitted identity-manifest or database-observation values, and no sanitized human-readable excerpt was supplied. Those exact values are preserved from the original execution output pasted into the conversation, separately from the checksummed transcript. Under the accepted protocol, the run cannot be classified PASS while the required manifest-in-raw-log evidence is absent. This is a historical authorization and result record, not standing authorization for any subsequent attempt. A retry or changed source/command requires fresh review and explicit authorization. The historical CG-01 INCONCLUSIVE record remains unchanged. The run record is the canonical evidence source; this proposal preserves the frozen procedure and limitations.
