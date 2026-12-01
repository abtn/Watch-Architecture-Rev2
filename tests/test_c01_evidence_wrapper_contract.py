from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
WRAPPER_PATH = (
    REPOSITORY_ROOT
    / "scripts"
    / "verification"
    / "C-01-one-source-evidence-on-demand.ps1"
)


def _wrapper() -> str:
    return WRAPPER_PATH.read_text(encoding="utf-8")


def test_wrapper_captures_all_output_streams_before_validation() -> None:
    wrapper = _wrapper()
    assert "*>&1 |" in wrapper
    assert "ForEach-Object { Write-EvidenceLine ([string]$_) }" in wrapper
    assert "$lines = @(Get-Content -LiteralPath $RawTranscript)" in wrapper
    assert wrapper.index("*>&1 |") < wrapper.index("$lines = @(Get-Content -LiteralPath $RawTranscript)")


def test_wrapper_requires_manifest_and_identity_observations_in_raw_transcript() -> None:
    wrapper = _wrapper()
    assert "R8_IDENTITY_MANIFEST=" in wrapper
    assert "MIGRATION_DATABASE_ROLE_OBSERVATION=" in wrapper
    assert "TEST_DATABASE_ROLE_OBSERVATION=" in wrapper
    assert "APP_TEST_DATABASE_ROLE_OBSERVATION=" in wrapper


def test_wrapper_records_raw_and_excerpt_hashes_in_metadata() -> None:
    wrapper = _wrapper()
    assert 'Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256' in wrapper
    assert 'Get-FileHash -LiteralPath $excerptPath -Algorithm SHA256' in wrapper
    assert '"RAW_TRANSCRIPT_SHA256=$rawHash"' in wrapper
    assert '"SANITIZED_EXCERPT_SHA256=$excerptHash"' in wrapper


def test_wrapper_fails_closed_when_required_markers_are_missing() -> None:
    wrapper = _wrapper()
    assert "if ($manifestLines.Count -ne 1)" in wrapper
    assert "if ($validationFailure) { throw" in wrapper
    assert "Preserve artifacts; do not retry this Run ID." in wrapper


def test_wrapper_preflight_pins_all_executable_inputs() -> None:
    wrapper = _wrapper()
    for marker in (
        "$SourceSha",
        "$PacketBlobSha",
        "$PreparationBlobSha",
        "$TestBlobSha",
        "$RunnerBlobSha",
        "$AuthorizedWrapperBlobSha",
    ):
        assert marker in wrapper


def test_wrapper_preflight_requires_live_main_and_clean_checkout() -> None:
    wrapper = _wrapper()
    assert "git status --porcelain" in wrapper
    assert "git ls-remote --exit-code origin refs/heads/main" in wrapper
    assert "Live origin/main does not exactly match" in wrapper


def test_wrapper_preflight_refuses_invalid_authorized_wrapper_blob_without_evidence() -> None:
    wrapper = _wrapper()
    assert "exact 40-character lowercase Git blob SHA" in wrapper
    assert "$EvidenceRoot" in wrapper


def test_wrapper_preflight_normalizes_git_origin_and_checks_worktree_paths() -> None:
    wrapper = _wrapper()
    assert "if ($entry -match '^worktree (.+)$')" in wrapper
    assert "$candidate = [IO.Path]::GetFullPath($Matches[1])" in wrapper
    assert "$originPath.EndsWith('.git'" in wrapper
    assert "$uri.IsDefaultPort" in wrapper


def test_run_id_is_consumed_only_at_the_runner_invocation_boundary() -> None:
    wrapper = _wrapper()
    consumed = wrapper.index("$runConsumed = $true")
    invocation = wrapper.index("& .\\scripts\\test-disposable-postgres.ps1")
    assert wrapper.rfind("Write-EvidenceLine", 0, consumed) < consumed
    assert consumed < invocation
    assert "RUN_ID_STATE=INVOCATION_BOUNDARY_PREPARED" in wrapper
    assert wrapper.index(
        "RUN_ID_STATE=CONSUMED_RUNNER_INVOKED"
    ) > invocation


def test_worktree_cleanup_is_attempted_even_if_registration_inspection_fails() -> None:
    wrapper = _wrapper()
    helper = wrapper.index("function Remove-C01Worktree")
    assert helper < wrapper.index("git worktree add --detach $worktree $SourceSha")
    assert helper < wrapper.index("git worktree add --detach $runWorktree $SourceSha")
    assert wrapper.count("Remove-C01Worktree $root") == 3


def test_execution_and_cleanup_failures_are_both_preserved() -> None:
    wrapper = _wrapper()
    assert "$executionFailure = $_.ToString()" in wrapper
    assert '$cleanupFailures += "Environment restoration:' in wrapper
    assert '$cleanupFailures += "Location restoration:' in wrapper
    assert '$cleanupFailures += "Execution worktree cleanup:' in wrapper
    assert 'if ($executionFailure -or $cleanupFailures.Count -gt 0)' in wrapper
    assert 'if ($ExecutionFailure) { $failureParts += "Execution failure:' in wrapper
    assert (
        'if ($cleanupFailures.Count -gt 0) { $failureParts += "Cleanup failure(s):'
        in wrapper
    )
