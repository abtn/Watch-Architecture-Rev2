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

function Get-ProductionFunction {
    param([string]$Name)
    $functionAst = $ast.Find(
        {
            param($node)
            $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -ceq $Name
        },
        $true
    )
    if ($null -eq $functionAst) {
        throw "Could not locate production helper '$Name'."
    }
    return $functionAst.Extent.Text
}

Invoke-Expression (Get-ProductionFunction 'Get-GitValue')
Invoke-Expression (Get-ProductionFunction 'Install-AuthorizedProvisioner')

$provisionerPin = '1e555057c36f0698091667d88c731bdd572ffb32'
$pinAssignment = $ast.Find(
    {
        param($node)
        $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and
            $node.Left.Extent.Text -ceq '$ProvisionerBlobSha'
    },
    $true
)
if ($null -eq $pinAssignment -or
    $pinAssignment.Right.Extent.Text -cne "'$provisionerPin'") {
    throw 'Wrapper does not pin the reviewed mainline provisioner blob.'
}
$installCalls = @(
    $ast.FindAll(
        {
            param($node)
            $node -is [System.Management.Automation.Language.CommandAst] -and
                $node.GetCommandName() -ceq 'Install-AuthorizedProvisioner'
        },
        $true
    )
)
if ($installCalls.Count -ne 2) {
    throw "Expected provisioner staging in both preflight and execution worktrees; found $($installCalls.Count) calls."
}

$testRoot = Join-Path ([IO.Path]::GetTempPath()) ('watch-c01-provisioner-pin-' + [Guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $testRoot -ErrorAction Stop | Out-Null
try {
    $source = Join-Path $testRoot 'authorized.py'
    $destination = Join-Path $testRoot 'worktree\scripts\provision_disposable_test_app.py'
    $destinationDirectory = Split-Path -Parent $destination
    New-Item -ItemType Directory -Path $destinationDirectory -Force -ErrorAction Stop | Out-Null
    Set-Content -LiteralPath $source -Value 'AUTHORIZED_PROVISIONER = True' -NoNewline -Encoding utf8
    $expected = Get-GitValue @('hash-object', $source)

    $staged = Install-AuthorizedProvisioner -SourcePath $source -DestinationPath $destination -ExpectedBlobSha $expected
    if ($staged -cne $expected -or
        (Get-GitValue @('hash-object', $destination)) -cne $expected) {
        throw 'Authorized provisioner was not staged byte-for-byte.'
    }

    $staleSource = Join-Path $testRoot 'stale.py'
    $staleDestination = Join-Path $testRoot 'stale-worktree\scripts\provision_disposable_test_app.py'
    New-Item -ItemType Directory -Path (Split-Path -Parent $staleDestination) -Force -ErrorAction Stop | Out-Null
    Set-Content -LiteralPath $staleSource -Value 'STALE_PROVISIONER = True' -NoNewline -Encoding utf8
    $staleRejected = $false
    try {
        Install-AuthorizedProvisioner -SourcePath $staleSource -DestinationPath $staleDestination -ExpectedBlobSha $expected | Out-Null
    }
    catch {
        $staleRejected = $true
    }
    if (-not $staleRejected) {
        throw 'Stale provisioner source was not rejected.'
    }
    if (Test-Path -LiteralPath $staleDestination) {
        throw 'Stale provisioner was copied despite its blob mismatch.'
    }

    Write-Host 'C01_PROVISIONER_PIN_ACCEPTANCE=PASS'
    Write-Host 'C01_STALE_PROVISIONER_REFUSAL=PASS'
    Write-Host 'C01_PROVISIONER_STAGING_CALLS=2'
}
finally {
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction Stop
    }
}
