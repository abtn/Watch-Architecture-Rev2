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

$failureFunction = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -ceq 'Get-C01FailureSummary'
    },
    $true
)
if ($null -eq $failureFunction) {
    throw 'Could not locate production Get-C01FailureSummary helper.'
}
Invoke-Expression $failureFunction.Extent.Text

$both = Get-C01FailureSummary -ExecutionFailure 'synthetic runner failure' -CleanupFailures @('synthetic worktree cleanup failure','synthetic environment restoration failure')
if ($both -notlike '*Execution failure: synthetic runner failure*' -or
    $both -notlike '*Cleanup failure(s): synthetic worktree cleanup failure | synthetic environment restoration failure*') {
    throw "Combined failure summary lost a primary or cleanup failure: $both"
}

$executionOnly = Get-C01FailureSummary -ExecutionFailure 'synthetic runner failure' -CleanupFailures @()
if ($executionOnly -cne 'Execution failure: synthetic runner failure') {
    throw "Execution-only failure summary is incorrect: $executionOnly"
}

$cleanupOnly = Get-C01FailureSummary -ExecutionFailure '' -CleanupFailures @('synthetic cleanup failure')
if ($cleanupOnly -cne 'Cleanup failure(s): synthetic cleanup failure') {
    throw "Cleanup-only failure summary is incorrect: $cleanupOnly"
}

$empty = Get-C01FailureSummary -ExecutionFailure '' -CleanupFailures @()
if ($empty) {
    throw "Expected an empty summary when no failures occurred, observed: $empty"
}

Write-Host 'C01_D3_EXECUTION_FAILURE_PRESERVATION=PASS'
Write-Host 'C01_D3_CLEANUP_FAILURE_PRESERVATION=PASS'
