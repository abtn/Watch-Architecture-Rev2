$ErrorActionPreference = 'Stop'

$repositoryRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..\..'))
$wrapperPath = Join-Path $repositoryRoot 'scripts/verification/C-01-one-source-evidence-on-demand.ps1'
$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $wrapperPath,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -gt 0) {
    throw "C-01 wrapper contains PowerShell parse errors: $($parseErrors -join '; ')"
}

$writeFunction = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -ceq 'Write-EvidenceLine'
    },
    $true
)
if ($null -eq $writeFunction) {
    throw 'Could not locate the production Write-EvidenceLine helper.'
}
Invoke-Expression $writeFunction.Extent.Text

$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('watch-c01-d3-capture-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $testRoot -ErrorAction Stop | Out-Null
try {
    $RawTranscript = Join-Path $testRoot 'raw-transcript.txt'
    New-Item -ItemType File -Path $RawTranscript -ErrorAction Stop | Out-Null

    $mockRunnerOutput = @(
        'D3_MOCK_RUNNER_STDOUT=retained'
        'D3_MOCK_RUNNER_STDERR=retained'
        'D3_MOCK_RUNNER_WARNING=retained'
    )
    $mockRunnerOutput | ForEach-Object {
        Write-EvidenceLine ([string]$_)
    }

    $captured = @(Get-Content -LiteralPath $RawTranscript)
    foreach ($expected in $mockRunnerOutput) {
        if (@($captured | Where-Object { $_ -ceq $expected }).Count -ne 1) {
            throw "Output-capture helper did not retain exactly one '$expected' line."
        }
    }

    $RawTranscript = $testRoot
    $writeFailed = $false
    try {
        Write-EvidenceLine 'D3_EXPECTED_WRITE_FAILURE'
    }
    catch {
        $writeFailed = $true
    }
    if (-not $writeFailed) {
        throw 'Write-EvidenceLine did not fail when its transcript target was a directory.'
    }

    Write-Host 'C01_D3_OUTPUT_CAPTURE=PASS'
    Write-Host 'C01_D3_TRANSCRIPT_WRITE_FAILURE=PASS'
}
finally {
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction Stop
    }
}
