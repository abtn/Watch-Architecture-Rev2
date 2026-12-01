from pathlib import Path


def test_c01_evidence_wrapper_captures_manifest_before_validating_it() -> None:
    wrapper = Path(
        "scripts/verification/C-01-one-source-evidence-on-demand.ps1"
    ).read_text(encoding="utf-8")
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
    wrapper = Path(
        "scripts/verification/C-01-one-source-evidence-on-demand.ps1"
    ).read_text(encoding="utf-8")
    assert "if ($entry -match '^worktree (.+)$')" in wrapper
    assert "$candidate = [IO.Path]::GetFullPath($Matches[1])" in wrapper
    assert "$originPath.EndsWith('.git'" in wrapper
    assert "$uri.IsDefaultPort" in wrapper
