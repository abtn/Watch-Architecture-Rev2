$ErrorActionPreference = 'Stop'

$repositoryRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$wrapperPath = Join-Path $repositoryRoot 'scripts/verification/C-01-one-source-evidence-on-demand.ps1'
if (-not (Test-Path -LiteralPath $wrapperPath -PathType Leaf)) {
    throw "C-01 wrapper not found: $wrapperPath"
}

$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('watch-c01-d3-preflight-' + [Guid]::NewGuid().ToString('N'))
$evidenceRoot = Join-Path $testRoot 'evidence'
New-Item -ItemType Directory -Path $testRoot -ErrorAction Stop | Out-Null

try {
    $refused = $false
    try {
        & $wrapperPath -EvidenceRoot $evidenceRoot -AuthorizedWrapperBlobSha 'NOT-A-GIT-BLOB-SHA'
    }
    catch {
        if ($_.Exception.Message -notlike '*exact 40-character lowercase Git blob SHA*') {
            throw "Wrapper refused for an unexpected reason: $($_.Exception.Message)"
        }
        $refused = $true
    }

    if (-not $refused) {
        throw 'Wrapper accepted a malformed authorization blob SHA.'
    }
    if (Test-Path -LiteralPath $evidenceRoot) {
        throw 'Preflight refusal created an evidence directory.'
    }
    $runArtifacts = @(
        Get-ChildItem -LiteralPath $testRoot -Force -Recurse |
            Where-Object { $_.Name -like 'R8IT-C01-*' }
    )
    if ($runArtifacts.Count -ne 0) {
        throw "Preflight refusal created $($runArtifacts.Count) Run ID artifact(s)."
    }

    Write-Host 'C01_D3_PREFLIGHT_REFUSAL=PASS'
}
finally {
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction Stop
    }
}
