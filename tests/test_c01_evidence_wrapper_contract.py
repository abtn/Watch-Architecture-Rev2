from pathlib import Path


def _wrapper() -> str:
    return Path(
        "scripts/verification/C-01-one-source-evidence-on-demand.ps1"
    ).read_text(encoding="utf-8")


def test_c01_evidence_wrapper_captures_manifest_before_validating_it() -> None:
    wrapper = _wrapper()
    runner_invocation = wrapper.index(
        "& .\\scripts\\test-disposable-postgres.ps1"
    )
    manifest_validation = wrapper.index(
        "Expected exactly one R8_IDENTITY_MANIFEST line in raw transcript"
    )
    run_id_allocation = wrapper.index("$runId = 'R8IT-C01-'")
    assert run_id_allocation < runner_invocation < manifest_validation
    assert "ForEach-Object { Write-EvidenceLine ([string]$_) }" in wrapper
    assert "R8_IDENTITY_MANIFEST=" in wrapper
    assert "MIGRATION_DATABASE_ROLE_OBSERVATION=" in wrapper
    assert "TEST_DATABASE_ROLE_OBSERVATION=" in wrapper
    assert "APP_TEST_DATABASE_ROLE_OBSERVATION=" in wrapper
    assert "SANITIZED_EXCERPT_SHA256=" in wrapper
    assert "C01_RUNNER_CLEANUP_VERIFICATION=PASS" in wrapper
    assert "C01_WORKTREE_CLEANUP=PASS" in wrapper
    assert "no retry will be attempted" in wrapper
    assert "production" not in wrapper.lower()


def test_c01_wrapper_preflight_normalizes_git_origin_and_checks_worktree_paths(
) -> None:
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
        'if ($CleanupFailures.Count -gt 0) { $failureParts += "Cleanup failure(s):'
        in wrapper
    )


def test_c01_wrapper_application_identity_opt_in_is_explicit_and_restored() -> None:
    wrapper = _wrapper()
    assert "[switch]$UseApplicationTestIdentity" in wrapper
    assert "C01_APPLICATION_TEST_IDENTITY_OPT_IN=" in wrapper
    assert "WATCH_C01_USE_APPLICATION_TEST_IDENTITY = '1'" in wrapper
    assert "C01_APPLICATION_IDENTITY_ENV_RESTORATION=PASS" in wrapper
    assert "Expected exactly one APPLICATION_SESSION_ROLE_OBSERVATION" in wrapper
    assert (
        "APPLICATION_TEST_IDENTITY_OPT_IN=$([string]$UseApplicationTestIdentity)"
        in wrapper
    )
    assert "APPLICATION_SESSION_ROLE_OBSERVATION|ALEMBIC_HEAD" in wrapper


def test_c01_wrapper_refuses_app_identity_opt_in_before_run_id_when_source_is_unwired() -> None:
    wrapper = _wrapper()
    guard = wrapper.index("if ($UseApplicationTestIdentity) {")
    allocation = wrapper.index("$runId = 'R8IT-C01-'")
    assert guard < allocation
    assert "pinned source test blob does not match the authorized test blob" in wrapper
    assert (
        "pinned executable source does not wire the C-01 scenario "
        "through application_session_factory"
    ) in wrapper
    assert "('{0}:{1}' -f $SourceSha, $TestPath)" in wrapper
