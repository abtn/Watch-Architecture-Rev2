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

$restoreFunctionAst = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $node.Name -eq 'Restore-TrackedProcessEnvironment'
    },
    $true
)
if ($null -eq $restoreFunctionAst) {
    throw 'Could not locate the production process-environment restoration function.'
}
. ([scriptblock]::Create($restoreFunctionAst.Extent.Text))

# Process environment restoration tries every variable and reports failures.
$restoreNames = @(
    'WATCH_CG01_CLEANUP_RESTORE_FAIL_TEST',
    'WATCH_CG01_CLEANUP_RESTORE_OK_TEST',
    'WATCH_CG01_CLEANUP_RESTORE_UNSET_TEST'
)
$initialEnvironment = [System.Environment]::GetEnvironmentVariables('Process')
$initialStates = @{}
foreach ($name in $restoreNames) {
    $wasSet = $initialEnvironment.Contains($name)
    $initialStates[$name] = [pscustomobject]@{
        WasSet = $wasSet
        Value = if ($wasSet) { [string]$initialEnvironment[$name] } else { $null }
    }
}

try {
    Microsoft.PowerShell.Management\Set-Item -LiteralPath 'Env:\WATCH_CG01_CLEANUP_RESTORE_FAIL_TEST' -Value 'temporary-fail'
    Microsoft.PowerShell.Management\Set-Item -LiteralPath 'Env:\WATCH_CG01_CLEANUP_RESTORE_OK_TEST' -Value 'temporary-ok'
    Microsoft.PowerShell.Management\Set-Item -LiteralPath 'Env:\WATCH_CG01_CLEANUP_RESTORE_UNSET_TEST' -Value 'temporary-unset'

    $expectedStates = @{
        WATCH_CG01_CLEANUP_RESTORE_FAIL_TEST = [pscustomobject]@{ WasSet = $true; Value = 'original-fail' }
        WATCH_CG01_CLEANUP_RESTORE_OK_TEST = [pscustomobject]@{ WasSet = $true; Value = 'original-ok' }
        WATCH_CG01_CLEANUP_RESTORE_UNSET_TEST = [pscustomobject]@{ WasSet = $false; Value = $null }
    }
    $script:restoreFailureName = 'WATCH_CG01_CLEANUP_RESTORE_FAIL_TEST'
    function Set-Item {
        [CmdletBinding()]
        param([string]$LiteralPath, [object]$Value)
        if ($LiteralPath -ceq "Env:\$script:restoreFailureName") {
            throw 'Simulated environment restoration failure.'
        }
        Microsoft.PowerShell.Management\Set-Item -LiteralPath $LiteralPath -Value $Value -ErrorAction Stop
    }

    $restoreFailures = @(
        Restore-TrackedProcessEnvironment -Names $restoreNames -OriginalEnvironment $expectedStates
    )
    if (@($restoreFailures | Where-Object { $_ -like '*WATCH_CG01_CLEANUP_RESTORE_FAIL_TEST*' }).Count -eq 0) {
        throw 'A failed environment-variable restoration was not reported.'
    }

    $afterRestore = [System.Environment]::GetEnvironmentVariables('Process')
    if ([string]$afterRestore['WATCH_CG01_CLEANUP_RESTORE_OK_TEST'] -cne 'original-ok') {
        throw 'Restoration stopped after the first variable failed; the next variable was not restored.'
    }
    if ($afterRestore.Contains('WATCH_CG01_CLEANUP_RESTORE_UNSET_TEST')) {
        throw 'The originally unset process variable was not removed.'
    }
}
finally {
    if (Test-Path Function:\Set-Item) {
        Remove-Item Function:\Set-Item -ErrorAction SilentlyContinue
    }
    foreach ($name in $restoreNames) {
        $saved = $initialStates[$name]
        if ($saved.WasSet) {
            Microsoft.PowerShell.Management\Set-Item -LiteralPath "Env:\$name" -Value $saved.Value -ErrorAction Stop
        }
        else {
            Microsoft.PowerShell.Management\Remove-Item -LiteralPath "Env:\$name" -ErrorAction SilentlyContinue
        }
    }
}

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
        if ($script:dockerScenario -eq 'list-fails' -and $script:containerListCalls -eq 1) {
            $global:LASTEXITCODE = 1
            return
        }
        if ($script:dockerScenario -eq 'list-fails') { return }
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

# If initial container enumeration fails, still attempt removal by the
# unique invocation-owned container name before reporting incomplete verification.
$script:dockerScenario = 'list-fails'
$script:dockerCalls = @()
$script:containerListCalls = 0
Assert-Rejected {
    Remove-DisposablePostgresContainer -ContainerName 'watch-test'
} 'attached anonymous-volume cleanup could not be independently verified'
if (@($script:dockerCalls | Where-Object { $_ -eq 'rm -fv watch-test' }).Count -ne 1) {
    throw 'Fallback removal by the unique container name was not attempted after enumeration failed.'
}
if ($script:containerListCalls -ne 2) {
    throw 'Expected container absence verification after fallback removal.'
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
