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
