"""Static regression checks for CG-01 PowerShell execution preflight."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = (
    ROOT
    / "scripts"
    / "verification"
    / "CG-01-application-identity-on-demand.ps1"
)
RUNNER = ROOT / "scripts" / "test-disposable-postgres.ps1"


def test_wrapper_normalizes_and_validates_the_github_origin() -> None:
    source = WRAPPER.read_text(encoding="utf-8")
    assert "[System.Uri]::TryCreate(" in source
    assert "$originUri.Scheme -ne 'https'" in source
    assert "$originUri.Host -ne 'github.com'" in source
    assert "EndsWith('.git'" in source
    assert "$ExpectedOriginPath" in source


def test_wrapper_requires_the_executable_source_to_be_on_main() -> None:
    source = WRAPPER.read_text(encoding="utf-8")
    assert "git merge-base --is-ancestor $SourceSha HEAD" in source
    assert "is not an ancestor of current main HEAD" in source


def test_runner_accepts_only_one_dynamic_ipv4_loopback_port() -> None:
    source = RUNNER.read_text(encoding="utf-8")
    assert "Expected exactly one published PostgreSQL port mapping" in source
    assert r"'^127\.0\.0\.1:(\d+)$'" in source
    assert "portMatch.Groups[1].Value" in source
    assert "CultureInfo]::InvariantCulture" in source
    assert "hostPort -eq 5432" in source


def test_wrapper_requires_an_explicit_authorized_blob_before_run_id_allocation(
) -> None:
    source = WRAPPER.read_text(encoding="utf-8")
    assert "[string]$AuthorizedWrapperBlobSha" in source
    assert "An explicitly authorized wrapper blob SHA is required" in source
    assert "Assert-CG01WrapperBlobAuthorization" in source
    assert (
        source.index("Assert-CG01WrapperBlobAuthorization -AuthorizedSha")
        < source.index("$RunId =")
    )


def test_wrapper_checks_live_origin_main_twice_before_run_id_allocation() -> None:
    source = WRAPPER.read_text(encoding="utf-8")
    live_check = "git ls-remote --exit-code origin refs/heads/main"

    assert source.count(live_check) == 2
    assert "refs/remotes/origin/main" not in source
    assert "function Assert-CG01LiveMainFreshness" in source
    assert "Expected exactly one live origin/main record" in source
    assert "RemoteExitCode -ne 0" in source
    assert "RemoteRecords @($originMainOutput)" in source
    assert "RemoteRecords @($preRunIdRemoteOutput)" in source

    final_live_check = source.index("-Stage 'PRE_RUN_ID'")
    run_timestamp = source.index("$runTimestamp =")
    run_id_allocation = source.index("$RunId =")
    assert final_live_check < run_timestamp < run_id_allocation


def test_final_live_main_failure_cleans_preflight_worktree_before_run_id() -> None:
    source = WRAPPER.read_text(encoding="utf-8")
    start = source.index("try {\n    $preRunIdRemoteOutput =")
    end = source.index("$runTimestamp =", start)
    gate = source[start:end]

    assert "git ls-remote --exit-code origin refs/heads/main" in gate
    assert "Get-GitValue @('rev-parse', 'HEAD')" in gate
    assert "Assert-CG01LiveMainFreshness" in gate
    assert "catch {" in gate
    assert "Stop-CG01AfterPreRunIdFailure" in gate
    assert "Remove-CG01OwnedWorktree" in source
    assert "CG01_PRE_RUN_ID_WORKTREE_CLEANUP=PASS" in source
    assert source.index("Stop-CG01AfterPreRunIdFailure") < source.index(
        "$runTimestamp ="
    )


def test_disposable_runner_cleans_up_after_any_docker_run_attempt() -> None:
    source = RUNNER.read_text(encoding="utf-8")
    attempted = source.index("$containerCreationAttempted = $true")
    docker_run = source.index('Invoke-Checked -Command "docker" -Arguments @("run"')
    cleanup_gate = source.index("if ($containerCreationAttempted)")
    cleanup_call = source.index(
        "Remove-DisposablePostgresContainer -ContainerName $containerName"
    )

    assert attempted < docker_run
    assert docker_run < cleanup_gate < cleanup_call
    assert "function Remove-DisposablePostgresContainer" in source
    assert "Could not parse disposable container mounts" in source
    assert "-NoEnumerate" not in source
    assert "StartsWith('[')" in source
    assert "EndsWith(']')" in source


def test_disposable_runner_aggregates_execution_and_cleanup_failures() -> None:
    source = RUNNER.read_text(encoding="utf-8")
    assert "function Restore-TrackedProcessEnvironment" in source
    assert "Environment restoration failed for ${name}" in source
    assert "$runnerFailure = $_" in source
    assert "Disposable container cleanup failed:" in source
    assert "cleanup failures:" in source
    execution_start = source.index("$containerCreationAttempted = $true")
    runner_catch = source.index("catch {", execution_start)
    failure_capture = source.index("$runnerFailure = $_", runner_catch)
    runner_finally = source.index("finally {", failure_capture)
    assert runner_catch < failure_capture < runner_finally


def test_disposable_runner_attempts_name_based_cleanup_when_container_listing_fails(
) -> None:
    source = RUNNER.read_text(encoding="utf-8")
    assert "attempting fallback removal by its unique invocation-owned name" in source
    assert "docker rm -fv $ContainerName" in source
    assert "container absence verification also failed" in source
