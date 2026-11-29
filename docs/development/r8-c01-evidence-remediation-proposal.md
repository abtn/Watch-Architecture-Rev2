# C-01 evidence remediation run proposal

**Status:** Proposal only — not execution-authorized.
**Development state:** Pre-R8-ready.
**Historical record:** Run `R8IT-C01-20261129T080231Z-01` remains behavioral-test PASS but overall recording-protocol **INCONCLUSIVE — EVIDENCE / OBSERVABILITY**. This proposal does not amend, reconstruct, or replace that record.
**Authority:** Accepted R8 scope/proof freeze and [result-recording protocol](r8-internal-test-result-recording-protocol.md).

## 1. Purpose and boundary

This proposal describes one possible new, bounded C-01 technical run using the corrected native-output capture path. It is not a retroactive repair of the historical transcript. The new attempt would receive a new Run ID and be linked to the historical attempt using `retry_of: R8IT-C01-20261129T080231Z-01`.

The historical run remains immutable and INCONCLUSIVE. A new passing attempt would stand as a separate result and would not rewrite the prior disposition.

No live network/provider, production runtime, persistent database, schema/migration/grant/role change, retrieval/Context, retained-experience use, cross-origin canonicalization, triage/disposition, scoring, treatment, or R8-ready transition is in scope.

## 2. Proposed frozen execution

- Scenario: `C-01`.
- Test node: `tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update`.
- Run ID: assign a new unique `R8IT-C01-<UTC timestamp>-<sequence>` only in the separately authorized execution packet.
- Retry link: `retry_of: R8IT-C01-20261129T080231Z-01`.
- Source SHA: `66e88ce09f6851af9bf04e9eeca9843c7c19ea60` (PR #236 squash merge; exact executable baseline). Do not execute against this proposal branch or an unpinned `main`.
- PostgreSQL image: `pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f`.
- Frozen synthetic content: `b"Market report: supply increased by 5 percent."`, SHA-256 `3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7`; quote `"supply increased by 5 percent"`; source type `rss`; generated FakeFetcher origin under `https://news.example.test/feed/<uuid>`. No network request is permitted.
- Exact PowerShell command, from repository root:

```powershell
.\scripts\test-disposable-postgres.ps1 `
  -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" `
  -PytestArgs @(
    "tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update",
    "-s"
  )
```

This is one selected test node, one fresh disposable PostgreSQL instance, and one attempt. Static checks remain enabled.

## 3. Evidence package required

**Precondition:** the non-scenario Windows/PowerShell native-output capture probe in §8.1 of the accepted [result-recording protocol](r8-internal-test-result-recording-protocol.md) was completed successfully on 2026-11-29. Its transcript checksum is `68C39EF6AE0F521FEF5A5B08D7FAAB8C289E7B38F7440973D4B1168D6682620B`; the protocol records the host/version, transcript size, marker observations, and corrected whole-line validation. This preflight does not replace per-run transcript verification. If the target PowerShell host or runner output path changes materially, repeat the non-scenario probe before execution.

Before execution, create a non-repository evidence directory and start a PowerShell transcript whose filename contains the new Run ID. Record the exact source SHA, clean detached checkout, command, UTC start/end timestamps, OS/PowerShell/Python/uv/Docker versions, immutable image digest, PostgreSQL version, Alembic head/current, and all relevant connection observations.

The corrected runner must relay checked native stdout/stderr through PowerShell `Write-Host`. After the run, verify the raw transcript contains:

- Exactly one `R8_IDENTITY_MANIFEST=` line with `"scenario":"C-01"`; parse a copy of the JSON suffix and verify its syntax.
- Exactly one `MIGRATION_DATABASE_ROLE_OBSERVATION=` line and one `TEST_DATABASE_ROLE_OBSERVATION=` line, preserving observed `session_user`, `current_user`, and PostgreSQL version.
- `ALEMBIC_HEAD` and `ALEMBIC_CURRENT`, with equal values.
- Native exit-code markers, pytest result, exact cleanup confirmation, and exact environment-restoration confirmation.

The C-01 manifest must preserve the FakeFetcher count/origin/source type, intake Event count, source Task terminal/completion evidence, Operator Task request/commit/completion counts, one EvidenceLink, zero ConfidenceChanges before/after replay, exact replay Task/Outcome identity, and zero TeamExperienceChunk at every required checkpoint. Also preserve the frozen input hash and source metadata in the run record.

Stop and checksum the untouched raw transcript before extracting a separate human-readable excerpt. Checksum the excerpt and all other retained artifacts separately. If any required marker is absent or duplicated, stop classification at INCONCLUSIVE — EVIDENCE / OBSERVABILITY. Do not synthesize missing output.

## 4. Acceptance and stop conditions

A candidate PASS requires the behavioral test to pass, every frozen assertion/evidence row to be supported, all required transcript markers to be present exactly once, manifest JSON to parse, environment/database/Alembic observations to be recorded, raw and sanitized artifacts to be checksummed, and disposable container/volume/environment cleanup to be verified.

Any test failure is recorded as FAIL only when the evidence is complete enough to establish the failed assertion. Missing output, missing transcript, ambiguous source identity, or incomplete cleanup is INCONCLUSIVE or ABORTED as appropriate.

The run must stop if it requires a live provider, persistent database, production credential, new test/capability, or any gated retrieval/Context, triage/disposition, scoring, treatment, or R8-ready work.

## 5. Authorization boundary

This document is a proposal, not authorization. Execution requires a separate explicit Operator decision that names the new Run ID, exact merged source SHA, command, image digest, evidence directory, and cleanup plan. Authorization for CG-01 does not authorize C-01, and vice versa.

**Current decision:** no C-01 execution is authorized. The historical C-01 evidence package remains unchanged and INCONCLUSIVE.
