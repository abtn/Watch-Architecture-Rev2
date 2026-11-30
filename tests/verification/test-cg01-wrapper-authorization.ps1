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
            $node.Name -eq 'Assert-CG01WrapperBlobAuthorization'
    },
    $true
)
if ($null -eq $functionAst) {
    throw 'Could not locate the production wrapper blob authorization function.'
}

$functionScript = [scriptblock]::Create($functionAst.Extent.Text)
. $functionScript

$authorized = '0123456789abcdef0123456789abcdef01234567'
Assert-CG01WrapperBlobAuthorization -AuthorizedSha $authorized -ObservedSha $authorized

$mismatchRejected = $false
try {
    Assert-CG01WrapperBlobAuthorization -AuthorizedSha $authorized -ObservedSha '89abcdef0123456789abcdef0123456789abcdef'
}
catch {
    $mismatchRejected = $_.Exception.Message -like '*is not authorized*'
}
if (-not $mismatchRejected) {
    throw 'A mismatching wrapper blob SHA was not rejected.'
}

$malformedRejected = $false
try {
    Assert-CG01WrapperBlobAuthorization -AuthorizedSha 'NOT-A-GIT-BLOB-SHA' -ObservedSha $authorized
}
catch {
    $malformedRejected = $_.Exception.Message -like '*exactly 40 lowercase hexadecimal characters*'
}
if (-not $malformedRejected) {
    throw 'A malformed authorized wrapper SHA was not rejected.'
}

Write-Host 'CG01_WRAPPER_BLOB_AUTHORIZATION_TEST=PASS'
