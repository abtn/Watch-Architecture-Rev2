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

foreach ($functionName in @('Test-C01WorktreeRegistered','Remove-C01Worktree')) {
    $functionAst = $ast.Find(
        {
            param($node)
            $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -ceq $functionName
        },
        $true
    )
    if ($null -eq $functionAst) {
        throw "Could not locate production $functionName helper."
    }
    Invoke-Expression $functionAst.Extent.Text
}

$script:mockGitMode = 'remove'
function git {
    param([Parameter(ValueFromRemainingArguments = $true)][string[]]$GitArgs)
    if ($GitArgs -contains 'list') {
        return
    }
    if ($GitArgs -contains 'remove') {
        $target = $GitArgs[-1]
        if ($script:mockGitMode -eq 'remove' -and (Test-Path -LiteralPath $target)) {
            Remove-Item -LiteralPath $target -Recurse -Force
        }
        $global:LASTEXITCODE = 0
        return
    }
    throw "Unexpected mocked git invocation: $($GitArgs -join ' ')"
}

$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('watch-c01-d3-cleanup-' + [Guid]::NewGuid().ToString('N'))
$successPath = Join-Path $testRoot 'successful-worktree'
$failurePath = Join-Path $testRoot 'retained-worktree'
New-Item -ItemType Directory -Path $successPath -Force | Out-Null
New-Item -ItemType Directory -Path $failurePath -Force | Out-Null

try {
    Remove-C01Worktree -RepositoryRoot $testRoot -WorktreePath $successPath
    if (Test-Path -LiteralPath $successPath) {
        throw 'Production cleanup helper left the successfully removed worktree path behind.'
    }

    $script:mockGitMode = 'retain'
    $cleanupRefused = $false
    try {
        Remove-C01Worktree -RepositoryRoot $testRoot -WorktreePath $failurePath
    }
    catch {
        if ($_.Exception.Message -notlike '*Worktree path remains after cleanup*') {
            throw
        }
        $cleanupRefused = $true
    }
    if (-not $cleanupRefused) {
        throw 'Production cleanup helper accepted a worktree path that remained after removal.'
    }

    Write-Host 'C01_D3_WORKTREE_CLEANUP_SUCCESS=PASS'
    Write-Host 'C01_D3_WORKTREE_CLEANUP_FAILURE_DETECTED=PASS'
}
finally {
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction Stop
    }
}
