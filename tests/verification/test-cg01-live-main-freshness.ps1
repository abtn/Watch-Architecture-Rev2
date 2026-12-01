$ErrorActionPreference = 'Stop'

$repositoryRoot = [System.IO.Path]::GetFullPath(
    [System.IO.Path]::Combine($PSScriptRoot, '..', '..')
)
$wrapperPath = Join-Path $repositoryRoot 'scripts/verification/CG-01-application-identity-on-demand.ps1'

$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $wrapperPath,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -gt 0) {
    throw "Wrapper PowerShell parse failed: $($parseErrors -join '; ')"
}

$functionAst = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq 'Assert-CG01LiveMainFreshness'
    },
    $true
)
if ($null -eq $functionAst) {
    throw 'Could not locate the production live-main freshness assertion function.'
}

$functionScript = [scriptblock]::Create($functionAst.Extent.Text)
. $functionScript

function Assert-Rejected {
    param(
        [scriptblock]$Action,
        [string]$ExpectedMessage
    )

    $rejected = $false
    try {
        & $Action
    }
    catch {
        $rejected = $_.Exception.Message -like "*$ExpectedMessage*"
    }
    if (-not $rejected) {
        throw "Expected live-main freshness rejection was not observed: $ExpectedMessage"
    }
}

$head = '0123456789abcdef0123456789abcdef01234567'
$otherHead = '89abcdef0123456789abcdef0123456789abcdef'
$validRecord = "$head`trefs/heads/main"
$otherRecord = "$otherHead`trefs/heads/main"

Assert-CG01LiveMainFreshness -ExpectedHead $head -ObservedHead $head -RemoteRecords @($validRecord) -RemoteExitCode 0 -Stage 'TEST'

Assert-Rejected {
    Assert-CG01LiveMainFreshness -ExpectedHead $head -ObservedHead $head -RemoteRecords @($otherRecord) -RemoteExitCode 0 -Stage 'TEST'
} 'advanced or differs'

Assert-Rejected {
    Assert-CG01LiveMainFreshness -ExpectedHead $head -ObservedHead $head -RemoteRecords @() -RemoteExitCode 2 -Stage 'TEST'
} 'Could not verify live origin/main'

Assert-Rejected {
    Assert-CG01LiveMainFreshness -ExpectedHead $head -ObservedHead $head -RemoteRecords @('not-a-sha refs/heads/main') -RemoteExitCode 0 -Stage 'TEST'
} 'malformed'

Assert-Rejected {
    Assert-CG01LiveMainFreshness -ExpectedHead $head -ObservedHead $head -RemoteRecords @($validRecord, $otherRecord) -RemoteExitCode 0 -Stage 'TEST'
} 'exactly one live origin/main record'

Assert-Rejected {
    Assert-CG01LiveMainFreshness -ExpectedHead $head -ObservedHead $otherHead -RemoteRecords @($validRecord) -RemoteExitCode 0 -Stage 'TEST'
} 'Local HEAD changed'

Write-Host 'CG01_LIVE_MAIN_FRESHNESS_TEST=PASS'


$cleanupFunctionAst = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq 'Stop-CG01AfterPreRunIdFailure'
    },
    $true
)
if ($null -eq $cleanupFunctionAst) {
    throw 'Could not locate the production pre-Run-ID cleanup failure handler.'
}
. ([scriptblock]::Create($cleanupFunctionAst.Extent.Text))

$script:cleanupCalls = 0
function Remove-CG01OwnedWorktree {
    param($RepositoryRoot, $WorktreePath, $PathWasAbsent)
    $script:cleanupCalls++
}

Assert-Rejected {
    Stop-CG01AfterPreRunIdFailure -Failure 'simulated remote mismatch' -RepositoryRoot 'repo' -WorktreePath 'temp-worktree' -PathWasAbsent $true
} 'temporary worktree cleanup was verified'
if ($script:cleanupCalls -ne 1) {
    throw "Expected one cleanup attempt after freshness refusal; observed $script:cleanupCalls."
}

function Remove-CG01OwnedWorktree {
    param($RepositoryRoot, $WorktreePath, $PathWasAbsent)
    throw 'simulated cleanup failure'
}
Assert-Rejected {
    Stop-CG01AfterPreRunIdFailure -Failure 'simulated remote mismatch' -RepositoryRoot 'repo' -WorktreePath 'temp-worktree' -PathWasAbsent $true
} 'Worktree cleanup also failed'

Write-Host 'CG01_PRE_RUN_ID_CLEANUP_FAILURE_TEST=PASS'
