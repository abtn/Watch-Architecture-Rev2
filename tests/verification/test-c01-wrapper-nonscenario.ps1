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

# Verify the execution-packet authorization contract independently of scenario preflight.
$wrapperTokens = $null
$wrapperParseErrors = $null
$wrapperAst = [System.Management.Automation.Language.Parser]::ParseFile(
    $wrapperPath,
    [ref]$wrapperTokens,
    [ref]$wrapperParseErrors
)
if ($wrapperParseErrors.Count -gt 0) {
    throw "C-01 wrapper contains PowerShell parse errors: $($wrapperParseErrors -join '; ')"
}
$packetParameter = $wrapperAst.ParamBlock.Parameters | Where-Object {
    $_.Name.VariablePath.UserPath -ceq 'AuthorizedExecutionPacketBlobSha'
}
if (@($packetParameter).Count -ne 1 -or
    -not @($packetParameter.Attributes | Where-Object {
        $_ -is [System.Management.Automation.Language.AttributeAst] -and
        $_.TypeName.FullName -ceq 'Parameter' -and
        $_.NamedArguments | Where-Object { $_.ArgumentName -ceq 'Mandatory' -and $_.Argument.Extent.Text -ceq '$true' }
    }).Count) {
    throw 'AuthorizedExecutionPacketBlobSha must be a mandatory wrapper parameter.'
}
$packetCheckCall = @($wrapperAst.EndBlock.Statements | ForEach-Object {
    $_.Find({
        param($node)
        $node -is [System.Management.Automation.Language.CommandAst] -and
            $node.GetCommandName() -ceq 'Assert-AuthorizedExecutionPacket'
    }, $true)
} | Where-Object { $null -ne $_ }) | Select-Object -First 1
$runIdAssignment = $wrapperAst.Find({
    param($node)
    $node -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $node.Left.Extent.Text -ceq '$runId'
}, $true)
if ($null -eq $packetCheckCall -or $null -eq $runIdAssignment -or
    $packetCheckCall.Extent.StartOffset -ge $runIdAssignment.Extent.StartOffset) {
    throw 'Execution-packet blob verification must occur before Run ID allocation.'
}
$blobAssertion = $wrapperAst.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -ceq 'Assert-Blob'
}, $true)
$packetAssertion = $wrapperAst.Find({
    param($node)
    $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
        $node.Name -ceq 'Assert-AuthorizedExecutionPacket'
}, $true)
if ($null -eq $blobAssertion -or $null -eq $packetAssertion) {
    throw 'Could not locate execution-packet blob assertion helpers.'
}
function Get-GitValue {
    param([string[]]$GitArgs)
    return 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
}
Invoke-Expression $blobAssertion.Extent.Text
Invoke-Expression $packetAssertion.Extent.Text
foreach ($case in @(
    @{ Name = 'missing'; Expected = '' },
    @{ Name = 'mismatch'; Expected = 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' }
)) {
    $packetRefused = $false
    try {
        Assert-AuthorizedExecutionPacket -Path 'docs/development/c01-application-identity-execution-packet.md' -Expected $case.Expected
    }
    catch {
        $expectedMessage = if ($case.Name -eq 'missing') { '*exact 40-character lowercase Git blob SHA*' } else { '*Pinned blob mismatch*' }
        if ($_.Exception.Message -notlike $expectedMessage) {
            throw "Execution-packet $($case.Name) hash refused for an unexpected reason: $($_.Exception.Message)"
        }
        $packetRefused = $true
    }
    if (-not $packetRefused) {
        throw "Execution-packet $($case.Name) hash was accepted."
    }
}
Write-Host 'C01_EXECUTION_PACKET_MISSING_HASH_REFUSAL=PASS'
Write-Host 'C01_EXECUTION_PACKET_MISMATCH_HASH_REFUSAL=PASS'
Write-Host 'C01_EXECUTION_PACKET_HASH_CHECK_BEFORE_RUN_ID=PASS'

    Write-Host 'C01_D3_PREFLIGHT_REFUSAL=PASS'
}
finally {
    if (Test-Path -LiteralPath $testRoot) {
        Remove-Item -LiteralPath $testRoot -Recurse -Force -ErrorAction Stop
    }
}
