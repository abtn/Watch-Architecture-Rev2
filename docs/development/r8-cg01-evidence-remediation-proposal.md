# CG-01 evidence remediation execution record and specification

**Status:** Executed once; evidence disposition recorded. No further execution is authorized by this document.
**Development state:** Pre-R8-ready.
**Historical record:** Run `R8IT-CG01-20261128T1812Z-01` remains **INCONCLUSIVE**. This execution record does not amend, reconstruct, or replace that record.
**Authority:** Accepted R8 scope/proof freeze and [result-recording protocol](r8-internal-test-result-recording-protocol.md).

## 1. Purpose and boundary

This document preserves the bounded CG-01 remediation specification and records the one corrected-baseline attempt performed against it on 2026-11-29. That attempt passed its selected behavioral test but remains INCONCLUSIVE at the result-recording protocol level because required transcript and run-metadata artifacts were not supplied. This document does not authorize another execution.

The completed attempt is independently recorded and linked to the historical attempt with `retry_of: R8IT-CG01-20261128T1812Z-01`; its disposition is based only on its own evidence. The historical record remains immutable and INCONCLUSIVE. A successful retry does not retroactively convert the historical attempt to PASS.

No production runtime, schema, migration, grant, role, provider, retrieval/Context, triage, scoring, treatment, or R8-ready capability is in scope.

## 1.1 Intervening Operator-supplied attempt — not a valid proposal execution

On 2026-11-29, the Operator supplied console output for the selected CG-01 test. The actual checkout was clean at `754c49859ffe5ddcb0328b5c8a443cc3e7a5d2bd`, while the frozen execution specification requires `66e88ce09f6851af9bf04e9eeca9843c7c19ea60`. The observed SHA predates PR #236's native-output relay correction. The test passed (1 passed in 1.63s), and the console output includes the identity manifest, both database-role observations, static-check results, and cleanup confirmation. However, the attempt does not establish use of the corrected runner baseline. No formal Run ID, UTC timestamps, raw transcript/checksum, or sanitized excerpt were supplied; whether PowerShell transcription was active is unconfirmed. The attempt is recorded separately in [the CG-01 evidence-remediation attempt record](../testing.md#cg-01-evidence-remediation-attempt--conversation-preserved-record-2026-11-29) as **behavioral PASS; overall INCONCLUSIVE — EXECUTION PROVENANCE / EVIDENCE**. It does not satisfy this proposal, amend the historical 2026-11-28 record, or authorize a further attempt.

## 1.2 Corrected-baseline attempt completed — evidence disposition recorded

On 2026-11-29, the Operator supplied output for one execution of the frozen test node at the exact required source SHA `66e88ce09f6851af9bf04e9eeca9843c7c19ea60`. The checkout was detached and clean; the corrected runner was present. The selected test passed (1 passed in 0.85s), Alembic head/current matched at `0020_rw4_task_identity`, the migration and test DB identities were observed as `watch_migrator` and `watch_test`, Ruff/Mypy passed, native exit-code markers were zero, and cleanup/environment restoration were reported successful. The console output included the exact CG-01 identity manifest and replay/no-TeamExperience observations. The separate attempt record is in [docs/testing.md](../testing.md#cg-01-corrected-runner-remediation-attempt--conversation-preserved-record-2026-11-29).

The supplied record did not include a formal Run ID, UTC timestamps, raw PowerShell transcript/checksum, or sanitized excerpt/checksum. Accordingly, the selected behavioral test is **PASS**, but the overall result-recording protocol disposition is **INCONCLUSIVE — EVIDENCE**. The console output is not represented as a raw transcript, and missing artifacts are not reconstructed. The original 2026-11-28 attempt and the intervening 2026-11-29 baseline-mismatched attempt remain immutable and INCONCLUSIVE.

## 2. Frozen execution specification — executed once

- Scenario: `CG-01`.
- Test node: `tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence`.
- Formal Run ID: **not supplied for the 2026-11-29 execution**. The tracking identifier `CG01-REMEDIATION-20261129-PR236-01` in `docs/testing.md` is a documentation identifier, not a protocol Run ID. Do not retroactively assign a Run ID.
- Retry link: `retry_of: R8IT-CG01-20261128T1812Z-01`.
- Source SHA: `66e88ce09f6851af9bf04e9eeca9843c7c19ea60` (PR #236 squash merge; exact executable baseline). Do not execute against this proposal branch or an unpinned `main`.
- PostgreSQL image: `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`.
- Exact PowerShell command, from repository root:

```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence",
    "-s"
  )
```

This specification describes one selected test node, one fresh disposable PostgreSQL instance, and one attempt. It was executed once on 2026-11-29 at the exact source SHA above. Static checks remained enabled. The test used the existing fixture-seeded Signal/Snapshot and pre-existing active Thread. No live source or network was introduced. The observed execution and its evidence limitations are recorded in `docs/testing.md`.

## 3. Evidence package requirements and observed gap

**Precondition:** the non-scenario Windows/PowerShell native-output capture probe in §8.1 of the accepted [result-recording protocol](r8-internal-test-result-recording-protocol.md) was completed successfully on 2026-11-29. Its transcript checksum is `68C39EF6AE0F521FEF5A5B08D7FAAB8C289E7B38F7440973D4B1168D6682620B`; the protocol records the host/version, transcript size, marker observations, and corrected whole-line validation. This preflight does not replace per-run transcript verification. If the target PowerShell host or runner output path changes materially, repeat the non-scenario probe before execution.

The execution record supplied in chat did not establish a non-repository evidence directory, a PowerShell transcript filename, UTC start/end timestamps, or a complete host/tool version inventory. These remain missing evidence; do not infer that the required transcript was created. For any separately authorized future attempt, create a non-repository evidence directory and start a PowerShell transcript whose filename contains its new Run ID, then record the exact source SHA, clean detached checkout, command, timestamps, host/tool versions, immutable image digest, PostgreSQL version, Alembic head/current, and connection observations.

For a future separately authorized attempt, the corrected runner must relay checked native stdout/stderr through PowerShell `Write-Host`, and the retained raw transcript must be verified to contain:

- Exactly one `R8_IDENTITY_MANIFEST=` line with `"scenario":"CG-01"`; parse a copy of the JSON suffix and verify its syntax.
- Exactly one each of `MIGRATION_DATABASE_ROLE_OBSERVATION=`, `TEST_DATABASE_ROLE_OBSERVATION=`, and `APP_TEST_DATABASE_ROLE_OBSERVATION=`, preserving observed `session_user`, `current_user`, and PostgreSQL version. If a separately authorized CG-01 run uses `watch_test_app`, also require `APPLICATION_SESSION_ROLE_OBSERVATION=` from the actual application Session.
- `ALEMBIC_HEAD` and `ALEMBIC_CURRENT`, with equal values.
- Native exit-code markers, pytest result, exact cleanup confirmation, and exact environment-restoration confirmation.

The supplied console output for this attempt supports the selected behavioral observations summarized in `docs/testing.md`; it does not replace the required artifact matrix. For a future separately authorized attempt, preserve the expected-versus-observed evidence matrix, including the low-confidence Hypothesis assertion, exact Snapshot-backed EvidenceLink, one request/commit/completion Event each, exact replay identity/cardinality, zero ConfidenceChanges, and zero TeamExperienceChunk before/after commit/replay.

For a future attempt, stop and checksum the untouched raw transcript before extracting a separate human-readable excerpt. Checksum the excerpt and all other retained artifacts separately. If any required marker is absent or duplicated, stop classification at INCONCLUSIVE — EVIDENCE / OBSERVABILITY. Do not synthesize missing output.

## 4. Acceptance and stop conditions

A protocol-level PASS requires the behavioral test to pass, every frozen assertion/evidence row to be supported, all required transcript markers to be present exactly once, manifest JSON to parse, environment/database/Alembic observations to be recorded, raw and sanitized artifacts to be checksummed, and disposable container/volume/environment cleanup to be verified.

Any test failure is recorded as FAIL only when the evidence is complete enough to establish the failed assertion. Missing output, missing transcript, ambiguous source identity, or incomplete cleanup is INCONCLUSIVE or ABORTED as appropriate.

The run must stop if it requires a live provider, persistent database, production credential, new test/capability, or any gated retrieval/Context, triage/disposition, scoring, treatment, or R8-ready work.

## 5. Authorization boundary

The recorded execution does not authorize another run. Any future CG-01 attempt requires a separate explicit Operator decision that names a new formal Run ID, exact merged source SHA, command, image digest, evidence directory, and cleanup plan. Authorization for C-01 does not authorize CG-01, and vice versa.

**Current decision:** the corrected-baseline attempt has now been executed once. Its behavioral test passed, but the overall recording-protocol disposition is INCONCLUSIVE — EVIDENCE because the formal Run ID, timestamps, raw transcript/checksum, and sanitized excerpt/checksum were not supplied. The historical 2026-11-28 record and the separate baseline-mismatched 2026-11-29 attempt remain unchanged and INCONCLUSIVE. No further CG-01 execution is authorized; a new attempt would require a new Run ID and separate explicit authorization.
