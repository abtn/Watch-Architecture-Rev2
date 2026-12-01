$ErrorActionPreference = 'Stop'

$repositoryRoot = [System.IO.Path]::GetFullPath(
    [System.IO.Path]::Combine($PSScriptRoot, '..', '..')
)
$runnerPath = Join-Path $repositoryRoot 'scripts/test-disposable-postgres.ps1'

$tokens = $null
$parseErrors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $runnerPath,
    [ref]$tokens,
    [ref]$parseErrors
)
if ($parseErrors.Count -gt 0) {
    throw "Runner PowerShell parse failed: $($parseErrors -join '; ')"
}

$functionAst = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq 'Remove-DisposablePostgresContainer'
    },
    $true
)
if ($null -eq $functionAst) {
    throw 'Could not locate the production disposable-container cleanup function.'
}
. ([scriptblock]::Create($functionAst.Extent.Text))

$script:dockerScenario = 'success'
$script:dockerCalls = @()
$script:containerListCalls = 0

function docker {
    $arguments = @($args)
    $script:dockerCalls += ,($arguments -join ' ')
    $global:LASTEXITCODE = 0

    if ($arguments[0] -eq 'container' -and $arguments[1] -eq 'ls') {
        $script:containerListCalls++
        if ($script:dockerScenario -eq 'absent') { return }
        if ($script:containerListCalls -eq 1) { return 'container-id' }
        return
    }
    if ($arguments[0] -eq 'inspect') {
        if ($script:dockerScenario -eq 'inspect-fails') {
            $global:LASTEXITCODE = 1
            return
        }
        if ($script:dockerScenario -eq 'malformed-mounts') { return '{not-json' }
        return '[{"Type":"volume","Name":"anonymous-volume"}]'
    }
    if ($arguments[0] -eq 'rm') {
        if ($script:dockerScenario -eq 'remove-fails') {
            $global:LASTEXITCODE = 1
            return
        }
        return 'container-id'
    }
    if ($arguments[0] -eq 'volume' -and $arguments[1] -eq 'ls') {
        return
    }
    throw "Unexpected mocked Docker command: $($arguments -join ' ')"
}

function Assert-Rejected {
    param([scriptblock]$Action, [string]$ExpectedMessage)
    $rejected = $false
    try {
        & $Action
    }
    catch {
        $rejected = $_.Exception.Message -like "*$ExpectedMessage*"
    }
    if (-not $rejected) {
        throw "Expected cleanup rejection was not observed: $ExpectedMessage"
    }
}

# A failed or partial docker run may leave no named container; that is a
# successful container-absence check, not a second cleanup failure.
$script:dockerScenario = 'absent'
$script:dockerCalls = @()
$script:containerListCalls = 0
Remove-DisposablePostgresContainer -ContainerName 'watch-test'
if (@($script:dockerCalls | Where-Object { $_ -like 'rm *' }).Count -ne 0) {
    throw 'Cleanup attempted docker rm after confirming the container was absent.'
}

# Normal cleanup verifies the exact container, removal, and anonymous volumes.
$script:dockerScenario = 'success'
$script:dockerCalls = @()
$script:containerListCalls = 0
Remove-DisposablePostgresContainer -ContainerName 'watch-test'
if (@($script:dockerCalls | Where-Object { $_ -eq 'rm -fv container-id' }).Count -ne 1) {
    throw 'Expected exactly one removal attempt for the discovered container ID.'
}
if (@($script:dockerCalls | Where-Object { $_ -eq 'volume ls --format {{.Name}}' }).Count -ne 1) {
    throw 'Expected anonymous-volume cleanup verification.'
}

# A mount-inspection failure still removes the container, then reports that
# volume cleanup could not be independently verified.
$script:dockerScenario = 'inspect-fails'
$script:dockerCalls = @()
$script:containerListCalls = 0
Assert-Rejected {
    Remove-DisposablePostgresContainer -ContainerName 'watch-test'
} 'attached anonymous-volume cleanup could not be verified'
if (@($script:dockerCalls | Where-Object { $_ -eq 'rm -fv container-id' }).Count -ne 1) {
    throw 'Container removal was skipped after mount inspection failed.'
}

# Malformed mount JSON must have the same cleanup-first behavior.
$script:dockerScenario = 'malformed-mounts'
$script:dockerCalls = @()
$script:containerListCalls = 0
Assert-Rejected {
    Remove-DisposablePostgresContainer -ContainerName 'watch-test'
} 'attached anonymous-volume cleanup could not be verified'
if (@($script:dockerCalls | Where-Object { $_ -eq 'rm -fv container-id' }).Count -ne 1) {
    throw 'Container removal was skipped after malformed mount JSON.'
}

# A failed docker rm is reported as a cleanup failure.
$script:dockerScenario = 'remove-fails'
$script:dockerCalls = @()
$script:containerListCalls = 0
Assert-Rejected {
    Remove-DisposablePostgresContainer -ContainerName 'watch-test'
} 'Could not remove disposable container'
if (@($script:dockerCalls | Where-Object { $_ -eq 'rm -fv container-id' }).Count -ne 1) {
    throw 'Expected a removal attempt for the container whose rm operation failed.'
}

$global:LASTEXITCODE = 0
Write-Host 'DISPOSABLE_RUNNER_CLEANUP_TEST=PASS'
