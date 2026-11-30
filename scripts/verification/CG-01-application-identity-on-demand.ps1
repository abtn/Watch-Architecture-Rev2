[CmdletBinding()]
param(
    [string]$EvidenceRoot
)

$ErrorActionPreference = 'Stop'

# On-demand CG-01 execution wrapper. No fixed execution date or time.
# EvidenceRoot may be supplied by the Operator; otherwise use the current
# user's standard local application-data location.
if ([string]::IsNullOrWhiteSpace($EvidenceRoot)) {
    $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
    if ([string]::IsNullOrWhiteSpace($localAppData)) {
        throw 'Could not resolve the current user''s Local Application Data directory. Supply -EvidenceRoot explicitly.'
    }
    $EvidenceRoot = Join-Path $localAppData 'Watch-Project\Evidence\CG-01'
}
$EvidenceRoot = [System.IO.Path]::GetFullPath($EvidenceRoot)

$PacketBaseSha = 'f1cdccf66f5ce0a18d4fbb967c1d98cd922b26e2'
$SourceSha = '7a47d0a7a66d898196c5a5499129d27e49eeda02'
$OriginUrl = 'https://github.com/abtn/Watch-Architecture-Rev2'
$Image = 'pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f'
$ExpectedSnapshotHash = '3a2402cdd06ea69a99d6cd7eb0bf258114f73ba8369e38b10e5d665641f4cee7'
$ExpectedQuote = 'supply increased by 5 percent'
$ExpectedQuoteStart = 15
$ExpectedQuoteEnd = 44
function Get-GitValue {
    param([string[]]$GitArgs)
    $value = & git @GitArgs
    if ($LASTEXITCODE -ne 0) { throw "Git command failed: git $($GitArgs -join ' ')" }
    return (($value | Out-String).Trim())
}

function Get-ProcessEnvState {
    param([string]$Name)
    $vars = [System.Environment]::GetEnvironmentVariables('Process')
    $isSet = $vars.Contains($Name)
    [pscustomobject]@{
        WasSet = $isSet
        Value = if ($isSet) { [string]$vars[$Name] } else { $null }
    }
}

function Restore-ProcessEnv {
    param([string]$Name, $State)
    if ($State.WasSet) {
        Set-Item -LiteralPath "Env:\$Name" -Value $State.Value -ErrorAction Stop
    }
    else {
        Remove-Item -LiteralPath "Env:\$Name" -ErrorAction SilentlyContinue
    }
    $now = [System.Environment]::GetEnvironmentVariables('Process')
    $isSet = $now.Contains($Name)
    if ($isSet -ne $State.WasSet) { throw "Environment presence was not restored: $Name" }
    if ($isSet -and [string]$now[$Name] -cne $State.Value) {
        throw "Environment value was not restored: $Name"
    }
}

# ------------------------------------------------------------
# CG-01 PREFLIGHT
# No formal Run ID is allocated until all technical checks pass.
# ------------------------------------------------------------

$scriptDirectory = [System.IO.Path]::GetFullPath($PSScriptRoot)
$root = [System.IO.Path]::GetFullPath((Join-Path $scriptDirectory '..\..'))
$gitRoot = Get-GitValue @('rev-parse', '--show-toplevel')
$normalizedGitRoot = [System.IO.Path]::GetFullPath($gitRoot).TrimEnd([char[]]@('\', '/'))
$normalizedDerivedRoot = $root.TrimEnd([char[]]@('\', '/'))
if ($normalizedGitRoot -ine $normalizedDerivedRoot) {
    throw "Script location does not resolve to the Git repository root. Derived '$root'; Git reports '$gitRoot'."
}
$origin = Get-GitValue @('remote', 'get-url', 'origin')
$branch = Get-GitValue @('branch', '--show-current')
$head = Get-GitValue @('rev-parse', 'HEAD')

$status = & git status --porcelain
if ($LASTEXITCODE -ne 0) {
    throw 'Could not inspect worktree status.'
}

$pathTrimChars = [char[]]@('\', '/')
if ($origin -ne $OriginUrl) {
    throw "Unexpected origin: $origin"
}
if ($branch -ne 'main') {
    throw "Expected main branch, found '$branch'."
}
if (@($status).Count -ne 0) {
    throw 'Worktree is dirty. Stop and preserve local changes.'
}

$originMain = Get-GitValue @('rev-parse', 'refs/remotes/origin/main')

if ($head -ne $originMain) {
    throw "Local main HEAD $head does not equal fetched origin/main $originMain. Sync and review before execution."
}

& git merge-base --is-ancestor $PacketBaseSha HEAD
if ($LASTEXITCODE -ne 0) {
    throw "Current main does not contain packet base $PacketBaseSha."
}

# Pin the exact authorized packet revision, not merely lifecycle keywords.
$PacketPath = 'docs/development/r8-cg01-application-identity-verification-proposal.md'
$resolvedPacketBlob = Get-GitValue @('rev-parse', "HEAD:$PacketPath")
if ($resolvedPacketBlob -cne '3613bf5c3f3e524d3b15ca6322314b53dcd8f4d9') {
    throw "CG-01 packet blob mismatch. Expected 3613bf5c3f3e524d3b15ca6322314b53dcd8f4d9; observed $resolvedPacketBlob. Reconcile and reauthorize the packet before execution."
}
$WrapperPath = 'scripts/verification/CG-01-application-identity-on-demand.ps1'
$resolvedWrapperBlob = Get-GitValue @('rev-parse', "HEAD:$WrapperPath")
if ($resolvedWrapperBlob -notmatch '^[0-9a-f]{40}if ($LASTEXITCODE -ne 0) {
    throw 'Could not read the CG-01 verification packet from current main.'
}

$packetText = $packetContent -join "`n"

if ($packetText -notmatch '\*\*Execution mode:\*\* On demand\.') {
    throw 'The on-demand CG-01 packet is not present on current main.'
}

if ($packetText -notmatch '\*\*Revision:\*\* 6\.') {
    throw 'The exact CG-01 Revision 6 packet is not present on current main.'
}

# Verify the essential lifecycle rules remain documented.
$packetLifecycleChecks = @(
    @{ Name = 'preflight'; Pattern = '(?i)preflight' },
    @{ Name = 'Run ID'; Pattern = '(?i)Run ID' },
    @{ Name = 'explicit authorization'; Pattern = '(?i)explicit authoriz' },
    @{ Name = 'retry restriction'; Pattern = '(?i)no retries|must not be retried|do not retry' }
)

foreach ($check in $packetLifecycleChecks) {
    if ($packetText -notmatch $check.Pattern) {
        throw "Packet lifecycle check failed: $($check.Name)."
    }
}

$resolvedSource = Get-GitValue @('rev-parse', "$SourceSha^{commit}")
if ($resolvedSource -ne $SourceSha) {
    throw 'Executable source SHA did not resolve exactly.'
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker CLI is unavailable.'
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw 'uv is unavailable.'
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Python is unavailable.'
}
if (-not $env:TEMP) {
    throw 'TEMP is not defined.'
}

$dockerInfo = & docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Docker daemon is unavailable.'
}

$imageInfo = & docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageInfo) {
    throw 'Pinned PostgreSQL image is not already present locally. Do not pull it.'
}

# Create the per-user evidence root if needed, then verify writability
# before Run ID allocation. A supplied -EvidenceRoot overrides the default.
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $EvidenceRoot -Force -ErrorAction Stop | Out-Null
}
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    throw "Evidence root is not an available directory: $EvidenceRoot"
}

$evidenceProbe = Join-Path $EvidenceRoot (
    '.cg01-write-probe-' + [Guid]::NewGuid().ToString('N')
)

try {
    New-Item -ItemType File -Path $evidenceProbe -ErrorAction Stop | Out-Null
}
finally {
    if (Test-Path -LiteralPath $evidenceProbe) {
        Remove-Item -LiteralPath $evidenceProbe -Force -ErrorAction Stop
    }
}

# ------------------------------------------------------------
# DETACHED WORKTREE PREFLIGHT
# Uses an independent GUID, not a formal scenario Run ID.
# ------------------------------------------------------------

function Test-CG01WorktreeRegistered {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath
    )

    $entries = & git -C $RepositoryRoot worktree list --porcelain

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not inspect Git worktree registrations.'
    }

    $target = [System.IO.Path]::GetFullPath($WorktreePath).TrimEnd($pathTrimChars)

    foreach ($entry in $entries) {
        if ($entry -match '^worktree (.+)$') {
            $candidate = [System.IO.Path]::GetFullPath(
                $Matches[1]
            ).TrimEnd($pathTrimChars)

            if ($candidate -ieq $target) {
                return $true
            }
        }
    }

    return $false
}

function Remove-CG01OwnedWorktree {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath,
        [bool]$PathWasAbsent
    )

    $registered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $exists = Test-Path -LiteralPath $WorktreePath

    if ($registered) {
        & git -C $RepositoryRoot worktree remove --force $WorktreePath

        if ($LASTEXITCODE -ne 0) {
            throw "Could not remove registered temporary worktree: $WorktreePath"
        }
    }
    elseif ($exists -and $PathWasAbsent) {
        # The path was absent before this invocation and contains a unique GUID.
        Remove-Item -LiteralPath $WorktreePath -Recurse -Force -ErrorAction Stop
    }
    elseif ($exists) {
        throw "Refusing to remove a path not proven to belong to this invocation: $WorktreePath"
    }

    # A successful removal command is not sufficient evidence. Verify both
    # Git's registration and the filesystem postconditions independently.
    $remainingRegistered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $remainingExists = Test-Path -LiteralPath $WorktreePath

    if ($remainingRegistered) {
        throw "Temporary worktree remains registered after cleanup: $WorktreePath"
    }
    if ($remainingExists) {
        throw "Temporary worktree path remains after cleanup: $WorktreePath"
    }
}

$preflightToken = [Guid]::NewGuid().ToString('N')
$worktree = Join-Path $env:TEMP "watch-cg01-preflight-$preflightToken"

if (Test-Path -LiteralPath $worktree) {
    throw "Generated preflight worktree path unexpectedly exists: $worktree"
}

$worktreePathWasAbsent = $true
$worktreeOwned = $false
$checkedOutSha = $null

try {
    & git worktree add --detach $worktree $SourceSha
    $worktreeAddExitCode = $LASTEXITCODE

    # Inspect both registration and filesystem state even when Git fails.
    $worktreeRegistered = Test-CG01WorktreeRegistered $root $worktree
    $worktreePathExists = Test-Path -LiteralPath $worktree

    if ($worktreeRegistered -or $worktreePathExists) {
        $worktreeOwned = $true
    }

    if ($worktreeAddExitCode -ne 0) {
        throw 'Could not create detached executable-baseline worktree.'
    }

    if (-not $worktreeRegistered -or -not $worktreePathExists) {
        throw 'Git reported worktree creation, but the expected registered directory is absent.'
    }

    $checkedOutSha = Get-GitValue @(
        '-C',
        $worktree,
        'rev-parse',
        'HEAD'
    )

    if ($checkedOutSha -cne $SourceSha) {
        throw "Detached worktree SHA mismatch. Expected $SourceSha; observed $checkedOutSha."
    }

    Write-Host "PREFLIGHT_CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'PREFLIGHT_DETACHED_SOURCE_SHA_ASSERTION=PASS'
}
catch {
    $preflightFailure = $_
    $preflightCleanupFailure = $null

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        }
        catch {
            $preflightCleanupFailure = $_
        }
    }

    if ($preflightCleanupFailure) {
        throw "Preflight failed before Run ID allocation: $preflightFailure. Worktree cleanup also failed: $preflightCleanupFailure"
    }

    throw "Preflight failed before Run ID allocation: $preflightFailure"
}

$envNames = @(
    'WATCH_CG01_USE_APPLICATION_TEST_IDENTITY',
    'UV_OFFLINE'
)

$envStates = @{}
try {
    foreach ($name in $envNames) {
        $envStates[$name] = Get-ProcessEnvState $name
    }
}
catch {
    $environmentCaptureFailure = $_
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
    }
    catch {
        $environmentCaptureFailure = "$environmentCaptureFailure; worktree cleanup failed: $($_.ToString())"
    }
    throw "Preflight failed before Run ID allocation while capturing process environment state: $environmentCaptureFailure"
}

# ------------------------------------------------------------
# FORMAL RUN ID ALLOCATION
# All technical preflight checks have passed.
# ------------------------------------------------------------

$runTimestamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$runSuffix = [Guid]::NewGuid().ToString('N').Substring(0, 8)

$RunId = "R8IT-CG01-$runTimestamp-$runSuffix"

$runIdState = 'RESERVED_NOT_INVOKED'
$scenarioAttemptStarted = $false

$EvidenceDir = Join-Path $EvidenceRoot $RunId
$RawTranscript = Join-Path $EvidenceDir "$RunId-raw-transcript.txt"
$SanitizedExcerpt = Join-Path $EvidenceDir "$RunId-sanitized-excerpt.txt"
$MetadataFile = Join-Path $EvidenceDir "$RunId-metadata.txt"

Write-Host "RUN_ID_RESERVED=$RunId"
Write-Host 'RUN_ID_STATE=RESERVED_NOT_INVOKED'

if (Test-Path -LiteralPath $EvidenceDir) {
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        Write-Host "PRE_RUN_WORKTREE_CLEANUP_FAILURE=$($_.ToString())"
    }

    throw "Run ID $RunId is reserved but its evidence directory already exists. No scenario attempt occurred. Do not reuse this ID."
}

try {
    New-Item -ItemType Directory -Path $EvidenceDir -ErrorAction Stop | Out-Null
}
catch {
    $evidenceInitFailure = $_

    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        $evidenceInitFailure = "$evidenceInitFailure; worktree cleanup failed: $($_.ToString())"
    }

    throw "Run ID $RunId is reserved but evidence initialization failed before runner invocation. Do not reuse this ID. $evidenceInitFailure"
}

$transcriptStarted = $false
$locationPushed = $false
$runnerExitCode = $null
$failure = $null
$cleanupFailures = @()
$startUtc = [DateTime]::UtcNow.ToString('o')

# ------------------------------------------------------------
# EXECUTION
# ------------------------------------------------------------

try {
    Start-Transcript -LiteralPath $RawTranscript -NoClobber -ErrorAction Stop | Out-Null
    $transcriptStarted = $true

    Write-Host "RUN_ID=$RunId"
    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=NO'
    Write-Host 'EXECUTION_MODE=ON_DEMAND'
    Write-Host "UTC_START=$startUtc"
    Write-Host "REPOSITORY_ROOT=$root"
    Write-Host "ORIGIN=$origin"
    Write-Host "MAIN_HEAD=$head"
    Write-Host "PACKET_BLOB_SHA=$resolvedPacketBlob"
    Write-Host "WRAPPER_BLOB_SHA=$resolvedWrapperBlob"
    Write-Host "EXECUTABLE_SOURCE_SHA=$SourceSha"
    Write-Host "POSTGRES_IMAGE=$Image"
    Write-Host "WINDOWS_VERSION=$([Environment]::OSVersion.Version)"
    Write-Host "POWERSHELL_VERSION=$($PSVersionTable.PSVersion)"
    Write-Host "PYTHON_VERSION=$((& python --version 2>&1 | Out-String).Trim())"
    Write-Host "UV_VERSION=$((& uv --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_CLIENT_VERSION=$((& docker --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_SERVER_VERSION=$dockerInfo"
    Write-Host "PINNED_IMAGE_LOCAL_ID=$imageInfo"
    Write-Host "CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'DETACHED_SOURCE_SHA_ASSERTION=PASS'

    Push-Location $worktree
    $locationPushed = $true

    $env:WATCH_CG01_USE_APPLICATION_TEST_IDENTITY = '1'
    $env:UV_OFFLINE = '1'

    Write-Host 'CG01_APPLICATION_IDENTITY_OPT_IN=1'
    Write-Host 'UV_OFFLINE=1'

    Write-Host 'RUNNER_COMMAND= .\scripts\test-disposable-postgres.ps1 -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" -PytestArgs @("tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence", "-s")'

    Write-Host 'Invoking the exact packet-pinned runner command once; no retry will be attempted.'

    # Formal attempt boundary. Once invocation begins, this Run ID is consumed.
    $runIdState = 'CONSUMED_RUNNER_INVOKED'
    $scenarioAttemptStarted = $true

    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=YES'

    & .\scripts\test-disposable-postgres.ps1 `
        -Image 'pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f' `
        -PytestArgs @(
            'tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence',
            '-s'
        )

    $runnerExitCode = $LASTEXITCODE
    Write-Host "CG01_RUNNER_EXIT_CODE=$runnerExitCode"

    if ($runnerExitCode -ne 0) {
        throw "CG-01 runner returned exit code $runnerExitCode."
    }

    # Independently verify container removal using exact-name comparison.
    $runnerTranscriptLines = Get-Content -LiteralPath $RawTranscript
    $runnerContainerLines = @(
        $runnerTranscriptLines |
            Where-Object { $_ -match '^Disposable container: ' }
    )

    if ($runnerContainerLines.Count -ne 1) {
        throw "Expected exactly one disposable container identity; found $($runnerContainerLines.Count)."
    }

    $runnerContainerName = $runnerContainerLines[0].Substring(
        'Disposable container: '.Length
    ).Trim()

    if (-not $runnerContainerName) {
        throw 'Disposable container name is empty.'
    }

    $remainingContainerNames = & docker container ls -a --format '{{.Names}}'

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not independently verify disposable container absence.'
    }

    if (@(
        $remainingContainerNames |
            Where-Object { $_.Trim() -ceq $runnerContainerName }
    ).Count -ne 0) {
        throw "Disposable container remains after runner cleanup: $runnerContainerName"
    }

    Write-Host "CG01_RUNNER_CONTAINER_NAME=$runnerContainerName"
    Write-Host 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS'
}
catch {
    $failure = $_

    if ($transcriptStarted) {
        Write-Host "CG01_EXECUTION_ERROR=$($_.ToString())"
    }
}
finally {
    if ($locationPushed) {
        foreach ($name in $envNames) {
            try {
                Restore-ProcessEnv $name $envStates[$name]
            }
            catch {
                $cleanupFailures += "Environment restoration failed for ${name}: $($_.ToString())"
            }
        }

        if (@(
            $cleanupFailures |
                Where-Object { $_ -like 'Environment restoration failed*' }
        ).Count -eq 0) {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=PASS'
        }
        else {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=FAIL'
        }

        try {
            Pop-Location
        }
        catch {
            $cleanupFailures += "Pop-Location failed: $($_.ToString())"
        }
    }

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
            Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
        }
        catch {
            $cleanupFailures += "Worktree cleanup failed: $($_.ToString())"

            if ($transcriptStarted) {
                Write-Host "WORKTREE_CLEANUP_ERROR=$($_.ToString())"
            }
        }
    }

    if ($cleanupFailures.Count -gt 0) {
        $cleanupText = $cleanupFailures -join ' | '

        if ($failure) {
            $failure = "$failure; cleanup failures: $cleanupText"
        }
        else {
            $failure = "Cleanup failures: $cleanupText"
        }
    }

    if ($transcriptStarted) {
        Write-Host "UTC_END=$([DateTime]::UtcNow.ToString('o'))"

        try {
            Stop-Transcript | Out-Null
        }
        catch {
            if ($failure) {
                $failure = "$failure; Stop-Transcript failed: $($_.ToString())"
            }
            else {
                $failure = "Stop-Transcript failed: $($_.ToString())"
            }
        }
    }
}

# If transcript initialization failed, preserve the reserved-but-uninvoked
# classification. Never reuse this Run ID.
if (-not $transcriptStarted -or -not (Test-Path -LiteralPath $RawTranscript)) {
    $initializationMetadata = @(
        "RUN_ID=$RunId",
        "RUN_ID_STATE=$runIdState",
        "SCENARIO_ATTEMPT_STARTED=$([string]$scenarioAttemptStarted)",
        "EXECUTABLE_SOURCE_SHA=$SourceSha",
        "PACKET_BLOB_SHA=$resolvedPacketBlob",
        "WRAPPER_BLOB_SHA=$resolvedWrapperBlob",
        'VALIDATION=NOT_RUN',
        "INITIALIZATION_FAILURE=$failure",
        "CLEANUP_FAILURES=$($cleanupFailures -join ' | ')",
        'CLASSIFICATION=RESERVED_BUT_UNINVOKED'
    )

    try {
        Set-Content -LiteralPath $MetadataFile `
            -Value $initializationMetadata `
            -Encoding utf8 `
            -ErrorAction Stop
    }
    catch {
        Write-Host "Could not persist initialization metadata: $($_.ToString())"
    }

    throw "Run ID $RunId was reserved but transcript initialization failed. Scenario runner was not invoked; do not reuse this ID. $failure"
}

$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript

function Get-ExactlyOneLine {
    param([string]$Prefix)
    $matches = @($lines | Where-Object { $_ -match ("^" + [regex]::Escape($Prefix)) })
    if ($matches.Count -ne 1) { throw "Expected exactly one '$Prefix' marker; found $($matches.Count)." }
    return [string]$matches[0]
}

function Assert-RoleObservation {
    param([string]$Prefix, [string]$ExpectedRole)
    $line = Get-ExactlyOneLine $Prefix
    $jsonText = $line.Substring($Prefix.Length)
    $observation = @($jsonText | ConvertFrom-Json)
    if ($observation.Count -ne 3) { throw "$Prefix must contain session_user, current_user, and server version." }
    if ($observation[0] -ne $ExpectedRole -or $observation[1] -ne $ExpectedRole) {
        throw "$Prefix expected both identities to be '$ExpectedRole'; observed '$($observation[0])'/'$($observation[1])'."
    }
    if ([string]$observation[2] -notmatch 'PostgreSQL') { throw "$Prefix lacks a PostgreSQL server version." }
    return $line
}

function Assert-ManifestGuid {
    param([object]$Value, [string]$Field)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse([string]$Value, [ref]$parsed)) {
        throw "Manifest identity '$Field' is not a valid GUID."
    }
}

$validationFailure = $null
$manifest = $null
$containerName = $null
try {
    if ($failure) { throw "Execution wrapper failed: $failure" }
    if ($runnerExitCode -ne 0) { throw "Runner exit code was not zero: $runnerExitCode" }

    $null = Assert-RoleObservation 'MIGRATION_DATABASE_ROLE_OBSERVATION=' 'watch_migrator'
    $null = Assert-RoleObservation 'TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test'
    $null = Assert-RoleObservation 'APP_TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test_app'
    $null = Assert-RoleObservation 'APPLICATION_SESSION_ROLE_OBSERVATION=' 'watch_test_app'

    foreach ($prefix in @('ALEMBIC_HEAD=', 'ALEMBIC_CURRENT=')) {
        $line = Get-ExactlyOneLine $prefix
        if ($line.Substring($prefix.Length) -ne '0020_rw4_task_identity') {
            throw "$prefix did not equal 0020_rw4_task_identity."
        }
    }

    foreach ($pin in @(@{ Prefix = 'PACKET_BLOB_SHA='; Value = $resolvedPacketBlob }, @{ Prefix = 'WRAPPER_BLOB_SHA='; Value = $resolvedWrapperBlob })) {
        $pinLine = Get-ExactlyOneLine $pin.Prefix
        if ($pinLine.Substring($pin.Prefix.Length) -cne $pin.Value) {
            throw "$($pin.Prefix) does not match the preflight-resolved Git blob."
        }
    }

    $manifestLine = Get-ExactlyOneLine 'R8_IDENTITY_MANIFEST='
    $manifestJson = $manifestLine.Substring('R8_IDENTITY_MANIFEST='.Length)
    $manifest = $manifestJson | ConvertFrom-Json
    if ($manifest.scenario -cne 'CG-01') { throw 'Manifest scenario must be CG-01.' }

    $identityFields = @(
        'team_id', 'team_policy_id', 'preexisting_thread_id', 'source_task_id',
        'signal_id', 'operator_request_idempotency_key', 'operator_task_id',
        'hypothesis_id', 'evidence_link_id', 'outcome_id'
    )
    foreach ($field in $identityFields) {
        if (-not $manifest.identities.$field) { throw "Manifest identity '$field' is missing." }
        Assert-ManifestGuid $manifest.identities.$field $field
    }
    $expectedSnapshotRef = "snap://sha256/$ExpectedSnapshotHash"
    $expectedCanonicalSnapshotHash = "sha256:$ExpectedSnapshotHash"
    if ($manifest.identities.snapshot_ref -cne $expectedSnapshotRef) {
        throw 'Manifest snapshot_ref does not match the packet-pinned fixture hash.'
    }
    if ($manifest.identities.snapshot_hash -cne $expectedCanonicalSnapshotHash) {
        throw 'Manifest snapshot_hash does not match the packet-pinned fixture hash.'
    }

    $evidenceLink = $manifest.identities.evidence_link
    if ($null -eq $evidenceLink) { throw 'Manifest persisted EvidenceLink object is missing.' }
    if ($evidenceLink.source_kind -cne 'signal') { throw 'Persisted EvidenceLink source_kind must equal signal.' }
    Assert-ManifestGuid $evidenceLink.signal_id 'evidence_link.signal_id'
    if ($evidenceLink.signal_id -cne $manifest.identities.signal_id) {
        throw 'Persisted EvidenceLink Signal identity differs from the fixture Signal identity.'
    }
    if ($evidenceLink.snapshot_ref -cne $expectedSnapshotRef) {
        throw 'Persisted EvidenceLink snapshot_ref does not match the packet-pinned fixture.'
    }
    if ($evidenceLink.snapshot_hash -cne $expectedCanonicalSnapshotHash) {
        throw 'Persisted EvidenceLink snapshot_hash does not match the packet-pinned fixture.'
    }
    if ($evidenceLink.quote_text -cne $ExpectedQuote) {
        throw 'Persisted EvidenceLink quote_text does not match the packet-pinned quote.'
    }
    if ([int]$evidenceLink.quote_start -ne $ExpectedQuoteStart -or
        [int]$evidenceLink.quote_end -ne $ExpectedQuoteEnd) {
        throw 'Persisted EvidenceLink quote offsets do not match the exact Snapshot byte-content offsets.'
    }

    foreach ($field in @('request_event_ids', 'commit_event_ids', 'completion_event_ids', 'durable_outcome_ids')) {
        $values = @($manifest.identities.$field)
        if ($values.Count -ne 1) { throw "Manifest identities.$field must contain exactly one ID." }
        Assert-ManifestGuid $values[0] "identities.$field"
    }
    if ($manifest.identities.outcome_id -cne $manifest.identities.durable_outcome_ids[0]) {
        throw 'Manifest outcome_id does not match its durable outcome identity.'
    }

    $obs = $manifest.observations
    $requiredObservationFields = @(
        'first_result_status',
        'first_result_committed_count',
        'rejected_count',
        'attempt_count'
    )
    foreach ($field in $requiredObservationFields) {
        if ($obs.PSObject.Properties.Name -notcontains $field) {
            throw "Manifest observation '$field' is missing."
        }
    }
    if ([string]$obs.first_result_status -cne 'done') {
        throw 'Manifest first_result_status must equal done.'
    }
    if ([int]$obs.first_result_committed_count -ne 2) {
        throw 'Manifest committed count must equal 2.'
    }
    if ([int]$obs.rejected_count -ne 0) { throw 'Manifest rejected_count must equal zero.' }
    if ([int]$obs.attempt_count -ne 1) { throw 'Manifest attempt_count must equal one.' }
    if ($obs.replay -ne $true) { throw 'Manifest must record replay=true.' }
    if ($obs.replay_task_id -cne $manifest.identities.operator_task_id) { throw 'Replay Task identity differs from first result.' }
    if ($obs.replay_outcome_id -cne $manifest.identities.outcome_id) { throw 'Replay Outcome identity differs from first result.' }
    foreach ($field in @('request_event_count', 'commit_event_count', 'completion_event_count', 'evidence_link_count')) {
        if ([int]$obs.$field -ne 1) { throw "Manifest observation '$field' must equal 1." }
    }
    if ([int]$obs.confidence_change_count -ne 0) { throw 'Manifest confidence_change_count must equal zero.' }
    foreach ($field in @('team_experience_before', 'team_experience_after_commit', 'team_experience_after_replay')) {
        if ([int]$obs.$field -ne 0) { throw "Manifest observation '$field' must equal zero." }
    }

    foreach ($marker in @(
        'Disposable PostgreSQL verification completed successfully.',
        'All tracked database and role-bootstrap environment variables restored exactly.',
        'Verified disposable container and all attached anonymous volumes are removed.'
    )) {
        if (@($lines | Where-Object { $_ -ceq $marker }).Count -ne 1) {
            throw "Required runner completion marker missing or duplicated: $marker"
        }
    }

    $wrapperEnvMarker = Get-ExactlyOneLine 'CG01_WRAPPER_ENV_RESTORATION='
    if ($wrapperEnvMarker -cne 'CG01_WRAPPER_ENV_RESTORATION=PASS') {
        throw 'Wrapper process-environment restoration was not verified.'
    }
    $sourceMarker = Get-ExactlyOneLine 'DETACHED_SOURCE_SHA_ASSERTION='
    if ($sourceMarker -cne 'DETACHED_SOURCE_SHA_ASSERTION=PASS') {
        throw 'Detached source SHA assertion did not pass.'
    }
    $worktreeMarker = Get-ExactlyOneLine 'CG01_WORKTREE_CLEANUP='
    if ($worktreeMarker -cne 'CG01_WORKTREE_CLEANUP=PASS') {
        throw 'Temporary worktree cleanup did not pass.'
    }

    $containerLines = @($lines | Where-Object { $_ -match '^Disposable container: ' })
    if ($containerLines.Count -ne 1) { throw "Expected exactly one disposable container identity; found $($containerLines.Count)." }
    $containerName = $containerLines[0].Substring('Disposable container: '.Length).Trim()
    if (-not $containerName) { throw 'Disposable container name is empty.' }
    $containerMarker = Get-ExactlyOneLine 'CG01_RUNNER_CONTAINER_NAME='
    if ($containerMarker.Substring('CG01_RUNNER_CONTAINER_NAME='.Length) -cne $containerName) {
        throw 'Structured runner container marker does not match the runner output.'
    }
    $cleanupMarker = Get-ExactlyOneLine 'CG01_RUNNER_CLEANUP_VERIFICATION='
    if ($cleanupMarker -cne 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS') {
        throw 'Wrapper-level container cleanup verification did not pass.'
    }
    $nativeLines = @($lines | Where-Object { $_ -match '^NATIVE_COMMAND_EXIT_CODE=' })
    if ($nativeLines.Count -lt 7) { throw "Expected at least seven native command exit markers; found $($nativeLines.Count)." }
    if (@($nativeLines | Where-Object { $_ -cne 'NATIVE_COMMAND_EXIT_CODE=0' }).Count -gt 0) {
        throw 'At least one native command exit marker was nonzero.'
    }
    if (@($lines | Where-Object { $_ -match '1 passed in ' }).Count -ne 1) {
        throw 'Expected exactly one pytest summary showing 1 passed.'
    }
    $runnerMarker = Get-ExactlyOneLine 'CG01_RUNNER_EXIT_CODE='
    if ($runnerMarker -cne 'CG01_RUNNER_EXIT_CODE=0') { throw "Runner exit marker was not zero: $runnerMarker" }
}
catch {
    $validationFailure = $_
}

# Hash the untouched raw transcript before creating the separate excerpt.
$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript
$excerptPatterns = @(
    '^(RUN_ID|RUN_ID_STATE|SCENARIO_ATTEMPT_STARTED|EXECUTION_MODE|UTC_START|UTC_END|REPOSITORY_ROOT|ORIGIN|MAIN_HEAD|EXECUTABLE_SOURCE_SHA|POSTGRES_IMAGE|WINDOWS_VERSION|POWERSHELL_VERSION|PYTHON_VERSION|UV_VERSION|DOCKER_CLIENT_VERSION|DOCKER_SERVER_VERSION|PINNED_IMAGE_LOCAL_ID|CHECKED_OUT_SOURCE_SHA|DETACHED_SOURCE_SHA_ASSERTION|CG01_APPLICATION_IDENTITY_OPT_IN|UV_OFFLINE|CG01_RUNNER_EXIT_CODE|CG01_WRAPPER_ENV_RESTORATION|CG01_WORKTREE_CLEANUP|CG01_RUNNER_CONTAINER_NAME|CG01_RUNNER_CLEANUP_VERIFICATION)=',
    '^(MIGRATION_DATABASE_ROLE_OBSERVATION|TEST_DATABASE_ROLE_OBSERVATION|APP_TEST_DATABASE_ROLE_OBSERVATION|APPLICATION_SESSION_ROLE_OBSERVATION|ALEMBIC_HEAD|ALEMBIC_CURRENT|R8_IDENTITY_MANIFEST|NATIVE_COMMAND_EXIT_CODE)=',
    '^Disposable container:',
    '^Running targeted pytest selection:',
    '1 passed in ',
    '^Disposable PostgreSQL verification completed successfully\.$',
    '^All tracked database and role-bootstrap environment variables restored exactly\.$',
    '^Removing disposable container and its anonymous volumes\.\.\.$',
    '^Verified disposable container and all attached anonymous volumes are removed\.$'
)
$excerptLines = @($lines | Where-Object {
    $line = $_
    @($excerptPatterns | Where-Object { $line -match $_ }).Count -gt 0
})
Set-Content -LiteralPath $SanitizedExcerpt -Value $excerptLines -Encoding utf8
$excerptHash = (Get-FileHash -LiteralPath $SanitizedExcerpt -Algorithm SHA256).Hash

$metadata = @(
    "RUN_ID=$RunId",
    "EXECUTABLE_SOURCE_SHA=$SourceSha",
    "PACKET_BLOB_SHA=$resolvedPacketBlob",
    "WRAPPER_BLOB_SHA=$resolvedWrapperBlob",
    "RAW_TRANSCRIPT=$RawTranscript",
    "RAW_TRANSCRIPT_SHA256=$rawHash",
    "SANITIZED_EXCERPT=$SanitizedExcerpt",
    "SANITIZED_EXCERPT_SHA256=$excerptHash",
    'REDACTIONS=none; excerpt contains selected verification lines only',
    "RUNNER_EXIT_CODE=$runnerExitCode",
    "VALIDATION=$([string](-not $validationFailure))",
    "VALIDATION_ERROR=$validationFailure"
)
Set-Content -LiteralPath $MetadataFile -Value $metadata -Encoding utf8

Write-Host "RAW_TRANSCRIPT_SHA256=$rawHash"
Write-Host "SANITIZED_EXCERPT_SHA256=$excerptHash"
Write-Host "EVIDENCE_METADATA=$MetadataFile"

if ($validationFailure) {
    throw "CG-01 evidence validation failed. Preserve all artifacts; classify the attempt INCONCLUSIVE/BLOCKED/ABORTED as appropriate. Do not retry. $validationFailure"
}

Write-Host 'CG-01 execution and evidence validation completed. Preserve the evidence directory unchanged.'
) {
    throw 'Could not resolve the exact CG-01 wrapper blob SHA.'
}
$packetContent = & git show 'HEAD:docs/development/r8-cg01-application-identity-verification-proposal.md'
if ($LASTEXITCODE -ne 0) {
    throw 'Could not read the CG-01 verification packet from current main.'
}

$packetText = $packetContent -join "`n"

if ($packetText -notmatch '\*\*Execution mode:\*\* On demand\.') {
    throw 'The on-demand CG-01 packet is not present on current main.'
}

if ($packetText -notmatch '\*\*Revision:\*\* 5\.') {
    throw 'The exact CG-01 Revision 5 packet is not present on current main.'
}

# Verify the essential lifecycle rules remain documented.
$packetLifecycleChecks = @(
    @{ Name = 'preflight'; Pattern = '(?i)preflight' },
    @{ Name = 'Run ID'; Pattern = '(?i)Run ID' },
    @{ Name = 'explicit authorization'; Pattern = '(?i)explicit authoriz' },
    @{ Name = 'retry restriction'; Pattern = '(?i)no retries|must not be retried|do not retry' }
)

foreach ($check in $packetLifecycleChecks) {
    if ($packetText -notmatch $check.Pattern) {
        throw "Packet lifecycle check failed: $($check.Name)."
    }
}

$resolvedSource = Get-GitValue @('rev-parse', "$SourceSha^{commit}")
if ($resolvedSource -ne $SourceSha) {
    throw 'Executable source SHA did not resolve exactly.'
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker CLI is unavailable.'
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw 'uv is unavailable.'
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Python is unavailable.'
}
if (-not $env:TEMP) {
    throw 'TEMP is not defined.'
}

$dockerInfo = & docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Docker daemon is unavailable.'
}

$imageInfo = & docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageInfo) {
    throw 'Pinned PostgreSQL image is not already present locally. Do not pull it.'
}

# Create the per-user evidence root if needed, then verify writability
# before Run ID allocation. A supplied -EvidenceRoot overrides the default.
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $EvidenceRoot -Force -ErrorAction Stop | Out-Null
}
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    throw "Evidence root is not an available directory: $EvidenceRoot"
}

$evidenceProbe = Join-Path $EvidenceRoot (
    '.cg01-write-probe-' + [Guid]::NewGuid().ToString('N')
)

try {
    New-Item -ItemType File -Path $evidenceProbe -ErrorAction Stop | Out-Null
}
finally {
    if (Test-Path -LiteralPath $evidenceProbe) {
        Remove-Item -LiteralPath $evidenceProbe -Force -ErrorAction Stop
    }
}

# ------------------------------------------------------------
# DETACHED WORKTREE PREFLIGHT
# Uses an independent GUID, not a formal scenario Run ID.
# ------------------------------------------------------------

function Test-CG01WorktreeRegistered {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath
    )

    $entries = & git -C $RepositoryRoot worktree list --porcelain

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not inspect Git worktree registrations.'
    }

    $target = [System.IO.Path]::GetFullPath($WorktreePath).TrimEnd($pathTrimChars)

    foreach ($entry in $entries) {
        if ($entry -match '^worktree (.+)$') {
            $candidate = [System.IO.Path]::GetFullPath(
                $Matches[1]
            ).TrimEnd($pathTrimChars)

            if ($candidate -ieq $target) {
                return $true
            }
        }
    }

    return $false
}

function Remove-CG01OwnedWorktree {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath,
        [bool]$PathWasAbsent
    )

    $registered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $exists = Test-Path -LiteralPath $WorktreePath

    if ($registered) {
        & git -C $RepositoryRoot worktree remove --force $WorktreePath

        if ($LASTEXITCODE -ne 0) {
            throw "Could not remove registered temporary worktree: $WorktreePath"
        }
    }
    elseif ($exists -and $PathWasAbsent) {
        # The path was absent before this invocation and contains a unique GUID.
        Remove-Item -LiteralPath $WorktreePath -Recurse -Force -ErrorAction Stop
    }
    elseif ($exists) {
        throw "Refusing to remove a path not proven to belong to this invocation: $WorktreePath"
    }

    # A successful removal command is not sufficient evidence. Verify both
    # Git's registration and the filesystem postconditions independently.
    $remainingRegistered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $remainingExists = Test-Path -LiteralPath $WorktreePath

    if ($remainingRegistered) {
        throw "Temporary worktree remains registered after cleanup: $WorktreePath"
    }
    if ($remainingExists) {
        throw "Temporary worktree path remains after cleanup: $WorktreePath"
    }
}

$preflightToken = [Guid]::NewGuid().ToString('N')
$worktree = Join-Path $env:TEMP "watch-cg01-preflight-$preflightToken"

if (Test-Path -LiteralPath $worktree) {
    throw "Generated preflight worktree path unexpectedly exists: $worktree"
}

$worktreePathWasAbsent = $true
$worktreeOwned = $false
$checkedOutSha = $null

try {
    & git worktree add --detach $worktree $SourceSha
    $worktreeAddExitCode = $LASTEXITCODE

    # Inspect both registration and filesystem state even when Git fails.
    $worktreeRegistered = Test-CG01WorktreeRegistered $root $worktree
    $worktreePathExists = Test-Path -LiteralPath $worktree

    if ($worktreeRegistered -or $worktreePathExists) {
        $worktreeOwned = $true
    }

    if ($worktreeAddExitCode -ne 0) {
        throw 'Could not create detached executable-baseline worktree.'
    }

    if (-not $worktreeRegistered -or -not $worktreePathExists) {
        throw 'Git reported worktree creation, but the expected registered directory is absent.'
    }

    $checkedOutSha = Get-GitValue @(
        '-C',
        $worktree,
        'rev-parse',
        'HEAD'
    )

    if ($checkedOutSha -cne $SourceSha) {
        throw "Detached worktree SHA mismatch. Expected $SourceSha; observed $checkedOutSha."
    }

    Write-Host "PREFLIGHT_CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'PREFLIGHT_DETACHED_SOURCE_SHA_ASSERTION=PASS'
}
catch {
    $preflightFailure = $_
    $preflightCleanupFailure = $null

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        }
        catch {
            $preflightCleanupFailure = $_
        }
    }

    if ($preflightCleanupFailure) {
        throw "Preflight failed before Run ID allocation: $preflightFailure. Worktree cleanup also failed: $preflightCleanupFailure"
    }

    throw "Preflight failed before Run ID allocation: $preflightFailure"
}

$envNames = @(
    'WATCH_CG01_USE_APPLICATION_TEST_IDENTITY',
    'UV_OFFLINE'
)

$envStates = @{}
try {
    foreach ($name in $envNames) {
        $envStates[$name] = Get-ProcessEnvState $name
    }
}
catch {
    $environmentCaptureFailure = $_
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
    }
    catch {
        $environmentCaptureFailure = "$environmentCaptureFailure; worktree cleanup failed: $($_.ToString())"
    }
    throw "Preflight failed before Run ID allocation while capturing process environment state: $environmentCaptureFailure"
}

# ------------------------------------------------------------
# FORMAL RUN ID ALLOCATION
# All technical preflight checks have passed.
# ------------------------------------------------------------

$runTimestamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$runSuffix = [Guid]::NewGuid().ToString('N').Substring(0, 8)

$RunId = "R8IT-CG01-$runTimestamp-$runSuffix"

$runIdState = 'RESERVED_NOT_INVOKED'
$scenarioAttemptStarted = $false

$EvidenceDir = Join-Path $EvidenceRoot $RunId
$RawTranscript = Join-Path $EvidenceDir "$RunId-raw-transcript.txt"
$SanitizedExcerpt = Join-Path $EvidenceDir "$RunId-sanitized-excerpt.txt"
$MetadataFile = Join-Path $EvidenceDir "$RunId-metadata.txt"

Write-Host "RUN_ID_RESERVED=$RunId"
Write-Host 'RUN_ID_STATE=RESERVED_NOT_INVOKED'

if (Test-Path -LiteralPath $EvidenceDir) {
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        Write-Host "PRE_RUN_WORKTREE_CLEANUP_FAILURE=$($_.ToString())"
    }

    throw "Run ID $RunId is reserved but its evidence directory already exists. No scenario attempt occurred. Do not reuse this ID."
}

try {
    New-Item -ItemType Directory -Path $EvidenceDir -ErrorAction Stop | Out-Null
}
catch {
    $evidenceInitFailure = $_

    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        $evidenceInitFailure = "$evidenceInitFailure; worktree cleanup failed: $($_.ToString())"
    }

    throw "Run ID $RunId is reserved but evidence initialization failed before runner invocation. Do not reuse this ID. $evidenceInitFailure"
}

$transcriptStarted = $false
$locationPushed = $false
$runnerExitCode = $null
$failure = $null
$cleanupFailures = @()
$startUtc = [DateTime]::UtcNow.ToString('o')

# ------------------------------------------------------------
# EXECUTION
# ------------------------------------------------------------

try {
    Start-Transcript -LiteralPath $RawTranscript -NoClobber -ErrorAction Stop | Out-Null
    $transcriptStarted = $true

    Write-Host "RUN_ID=$RunId"
    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=NO'
    Write-Host 'EXECUTION_MODE=ON_DEMAND'
    Write-Host "UTC_START=$startUtc"
    Write-Host "REPOSITORY_ROOT=$root"
    Write-Host "ORIGIN=$origin"
    Write-Host "MAIN_HEAD=$head"
    Write-Host "EXECUTABLE_SOURCE_SHA=$SourceSha"
    Write-Host "POSTGRES_IMAGE=$Image"
    Write-Host "WINDOWS_VERSION=$([Environment]::OSVersion.Version)"
    Write-Host "POWERSHELL_VERSION=$($PSVersionTable.PSVersion)"
    Write-Host "PYTHON_VERSION=$((& python --version 2>&1 | Out-String).Trim())"
    Write-Host "UV_VERSION=$((& uv --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_CLIENT_VERSION=$((& docker --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_SERVER_VERSION=$dockerInfo"
    Write-Host "PINNED_IMAGE_LOCAL_ID=$imageInfo"
    Write-Host "CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'DETACHED_SOURCE_SHA_ASSERTION=PASS'

    Push-Location $worktree
    $locationPushed = $true

    $env:WATCH_CG01_USE_APPLICATION_TEST_IDENTITY = '1'
    $env:UV_OFFLINE = '1'

    Write-Host 'CG01_APPLICATION_IDENTITY_OPT_IN=1'
    Write-Host 'UV_OFFLINE=1'

    Write-Host 'RUNNER_COMMAND= .\scripts\test-disposable-postgres.ps1 -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" -PytestArgs @("tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence", "-s")'

    Write-Host 'Invoking the exact packet-pinned runner command once; no retry will be attempted.'

    # Formal attempt boundary. Once invocation begins, this Run ID is consumed.
    $runIdState = 'CONSUMED_RUNNER_INVOKED'
    $scenarioAttemptStarted = $true

    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=YES'

    & .\scripts\test-disposable-postgres.ps1 `
        -Image 'pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f' `
        -PytestArgs @(
            'tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence',
            '-s'
        )

    $runnerExitCode = $LASTEXITCODE
    Write-Host "CG01_RUNNER_EXIT_CODE=$runnerExitCode"

    if ($runnerExitCode -ne 0) {
        throw "CG-01 runner returned exit code $runnerExitCode."
    }

    # Independently verify container removal using exact-name comparison.
    $runnerTranscriptLines = Get-Content -LiteralPath $RawTranscript
    $runnerContainerLines = @(
        $runnerTranscriptLines |
            Where-Object { $_ -match '^Disposable container: ' }
    )

    if ($runnerContainerLines.Count -ne 1) {
        throw "Expected exactly one disposable container identity; found $($runnerContainerLines.Count)."
    }

    $runnerContainerName = $runnerContainerLines[0].Substring(
        'Disposable container: '.Length
    ).Trim()

    if (-not $runnerContainerName) {
        throw 'Disposable container name is empty.'
    }

    $remainingContainerNames = & docker container ls -a --format '{{.Names}}'

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not independently verify disposable container absence.'
    }

    if (@(
        $remainingContainerNames |
            Where-Object { $_.Trim() -ceq $runnerContainerName }
    ).Count -ne 0) {
        throw "Disposable container remains after runner cleanup: $runnerContainerName"
    }

    Write-Host "CG01_RUNNER_CONTAINER_NAME=$runnerContainerName"
    Write-Host 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS'
}
catch {
    $failure = $_

    if ($transcriptStarted) {
        Write-Host "CG01_EXECUTION_ERROR=$($_.ToString())"
    }
}
finally {
    if ($locationPushed) {
        foreach ($name in $envNames) {
            try {
                Restore-ProcessEnv $name $envStates[$name]
            }
            catch {
                $cleanupFailures += "Environment restoration failed for ${name}: $($_.ToString())"
            }
        }

        if (@(
            $cleanupFailures |
                Where-Object { $_ -like 'Environment restoration failed*' }
        ).Count -eq 0) {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=PASS'
        }
        else {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=FAIL'
        }

        try {
            Pop-Location
        }
        catch {
            $cleanupFailures += "Pop-Location failed: $($_.ToString())"
        }
    }

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
            Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
        }
        catch {
            $cleanupFailures += "Worktree cleanup failed: $($_.ToString())"

            if ($transcriptStarted) {
                Write-Host "WORKTREE_CLEANUP_ERROR=$($_.ToString())"
            }
        }
    }

    if ($cleanupFailures.Count -gt 0) {
        $cleanupText = $cleanupFailures -join ' | '

        if ($failure) {
            $failure = "$failure; cleanup failures: $cleanupText"
        }
        else {
            $failure = "Cleanup failures: $cleanupText"
        }
    }

    if ($transcriptStarted) {
        Write-Host "UTC_END=$([DateTime]::UtcNow.ToString('o'))"

        try {
            Stop-Transcript | Out-Null
        }
        catch {
            if ($failure) {
                $failure = "$failure; Stop-Transcript failed: $($_.ToString())"
            }
            else {
                $failure = "Stop-Transcript failed: $($_.ToString())"
            }
        }
    }
}

# If transcript initialization failed, preserve the reserved-but-uninvoked
# classification. Never reuse this Run ID.
if (-not $transcriptStarted -or -not (Test-Path -LiteralPath $RawTranscript)) {
    $initializationMetadata = @(
        "RUN_ID=$RunId",
        "RUN_ID_STATE=$runIdState",
        "SCENARIO_ATTEMPT_STARTED=$([string]$scenarioAttemptStarted)",
        "EXECUTABLE_SOURCE_SHA=$SourceSha",
        'VALIDATION=NOT_RUN',
        "INITIALIZATION_FAILURE=$failure",
        "CLEANUP_FAILURES=$($cleanupFailures -join ' | ')",
        'CLASSIFICATION=RESERVED_BUT_UNINVOKED'
    )

    try {
        Set-Content -LiteralPath $MetadataFile `
            -Value $initializationMetadata `
            -Encoding utf8 `
            -ErrorAction Stop
    }
    catch {
        Write-Host "Could not persist initialization metadata: $($_.ToString())"
    }

    throw "Run ID $RunId was reserved but transcript initialization failed. Scenario runner was not invoked; do not reuse this ID. $failure"
}

$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript

function Get-ExactlyOneLine {
    param([string]$Prefix)
    $matches = @($lines | Where-Object { $_ -match ("^" + [regex]::Escape($Prefix)) })
    if ($matches.Count -ne 1) { throw "Expected exactly one '$Prefix' marker; found $($matches.Count)." }
    return [string]$matches[0]
}

function Assert-RoleObservation {
    param([string]$Prefix, [string]$ExpectedRole)
    $line = Get-ExactlyOneLine $Prefix
    $jsonText = $line.Substring($Prefix.Length)
    $observation = @($jsonText | ConvertFrom-Json)
    if ($observation.Count -ne 3) { throw "$Prefix must contain session_user, current_user, and server version." }
    if ($observation[0] -ne $ExpectedRole -or $observation[1] -ne $ExpectedRole) {
        throw "$Prefix expected both identities to be '$ExpectedRole'; observed '$($observation[0])'/'$($observation[1])'."
    }
    if ([string]$observation[2] -notmatch 'PostgreSQL') { throw "$Prefix lacks a PostgreSQL server version." }
    return $line
}

function Assert-ManifestGuid {
    param([object]$Value, [string]$Field)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse([string]$Value, [ref]$parsed)) {
        throw "Manifest identity '$Field' is not a valid GUID."
    }
}

$validationFailure = $null
$manifest = $null
$containerName = $null
try {
    if ($failure) { throw "Execution wrapper failed: $failure" }
    if ($runnerExitCode -ne 0) { throw "Runner exit code was not zero: $runnerExitCode" }

    $null = Assert-RoleObservation 'MIGRATION_DATABASE_ROLE_OBSERVATION=' 'watch_migrator'
    $null = Assert-RoleObservation 'TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test'
    $null = Assert-RoleObservation 'APP_TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test_app'
    $null = Assert-RoleObservation 'APPLICATION_SESSION_ROLE_OBSERVATION=' 'watch_test_app'

    foreach ($prefix in @('ALEMBIC_HEAD=', 'ALEMBIC_CURRENT=')) {
        $line = Get-ExactlyOneLine $prefix
        if ($line.Substring($prefix.Length) -ne '0020_rw4_task_identity') {
            throw "$prefix did not equal 0020_rw4_task_identity."
        }
    }

    $manifestLine = Get-ExactlyOneLine 'R8_IDENTITY_MANIFEST='
    $manifestJson = $manifestLine.Substring('R8_IDENTITY_MANIFEST='.Length)
    $manifest = $manifestJson | ConvertFrom-Json
    if ($manifest.scenario -cne 'CG-01') { throw 'Manifest scenario must be CG-01.' }

    $identityFields = @(
        'team_id', 'team_policy_id', 'preexisting_thread_id', 'source_task_id',
        'signal_id', 'operator_request_idempotency_key', 'operator_task_id',
        'hypothesis_id', 'evidence_link_id', 'outcome_id'
    )
    foreach ($field in $identityFields) {
        if (-not $manifest.identities.$field) { throw "Manifest identity '$field' is missing." }
        Assert-ManifestGuid $manifest.identities.$field $field
    }
    $expectedSnapshotRef = "snap://sha256/$ExpectedSnapshotHash"
    $expectedCanonicalSnapshotHash = "sha256:$ExpectedSnapshotHash"
    if ($manifest.identities.snapshot_ref -cne $expectedSnapshotRef) {
        throw 'Manifest snapshot_ref does not match the packet-pinned fixture hash.'
    }
    if ($manifest.identities.snapshot_hash -cne $expectedCanonicalSnapshotHash) {
        throw 'Manifest snapshot_hash does not match the packet-pinned fixture hash.'
    }

    foreach ($field in @('request_event_ids', 'commit_event_ids', 'completion_event_ids', 'durable_outcome_ids')) {
        $values = @($manifest.identities.$field)
        if ($values.Count -ne 1) { throw "Manifest identities.$field must contain exactly one ID." }
        Assert-ManifestGuid $values[0] "identities.$field"
    }
    if ($manifest.identities.outcome_id -cne $manifest.identities.durable_outcome_ids[0]) {
        throw 'Manifest outcome_id does not match its durable outcome identity.'
    }

    $obs = $manifest.observations
    $requiredObservationFields = @(
        'first_result_status',
        'first_result_committed_count'
    )
    foreach ($field in $requiredObservationFields) {
        if ($obs.PSObject.Properties.Name -notcontains $field) {
            throw "Manifest observation '$field' is missing."
        }
    }
    if ([string]$obs.first_result_status -cne 'done') {
        throw 'Manifest first_result_status must equal done.'
    }
    if ([int]$obs.first_result_committed_count -ne 2) {
        throw 'Manifest committed count must equal 2.'
    }
    # rejected_count == 0 and attempt_count == 1 are asserted by the pinned
    # test itself; its current JSON manifest does not emit those two fields.
    if ($obs.replay -ne $true) { throw 'Manifest must record replay=true.' }
    if ($obs.replay_task_id -cne $manifest.identities.operator_task_id) { throw 'Replay Task identity differs from first result.' }
    if ($obs.replay_outcome_id -cne $manifest.identities.outcome_id) { throw 'Replay Outcome identity differs from first result.' }
    foreach ($field in @('request_event_count', 'commit_event_count', 'completion_event_count', 'evidence_link_count')) {
        if ([int]$obs.$field -ne 1) { throw "Manifest observation '$field' must equal 1." }
    }
    if ([int]$obs.confidence_change_count -ne 0) { throw 'Manifest confidence_change_count must equal zero.' }
    foreach ($field in @('team_experience_before', 'team_experience_after_commit', 'team_experience_after_replay')) {
        if ([int]$obs.$field -ne 0) { throw "Manifest observation '$field' must equal zero." }
    }

    foreach ($marker in @(
        'Disposable PostgreSQL verification completed successfully.',
        'All tracked database and role-bootstrap environment variables restored exactly.',
        'Verified disposable container and all attached anonymous volumes are removed.'
    )) {
        if (@($lines | Where-Object { $_ -ceq $marker }).Count -ne 1) {
            throw "Required runner completion marker missing or duplicated: $marker"
        }
    }

    $wrapperEnvMarker = Get-ExactlyOneLine 'CG01_WRAPPER_ENV_RESTORATION='
    if ($wrapperEnvMarker -cne 'CG01_WRAPPER_ENV_RESTORATION=PASS') {
        throw 'Wrapper process-environment restoration was not verified.'
    }
    $sourceMarker = Get-ExactlyOneLine 'DETACHED_SOURCE_SHA_ASSERTION='
    if ($sourceMarker -cne 'DETACHED_SOURCE_SHA_ASSERTION=PASS') {
        throw 'Detached source SHA assertion did not pass.'
    }
    $worktreeMarker = Get-ExactlyOneLine 'CG01_WORKTREE_CLEANUP='
    if ($worktreeMarker -cne 'CG01_WORKTREE_CLEANUP=PASS') {
        throw 'Temporary worktree cleanup did not pass.'
    }

    $containerLines = @($lines | Where-Object { $_ -match '^Disposable container: ' })
    if ($containerLines.Count -ne 1) { throw "Expected exactly one disposable container identity; found $($containerLines.Count)." }
    $containerName = $containerLines[0].Substring('Disposable container: '.Length).Trim()
    if (-not $containerName) { throw 'Disposable container name is empty.' }
    $containerMarker = Get-ExactlyOneLine 'CG01_RUNNER_CONTAINER_NAME='
    if ($containerMarker.Substring('CG01_RUNNER_CONTAINER_NAME='.Length) -cne $containerName) {
        throw 'Structured runner container marker does not match the runner output.'
    }
    $cleanupMarker = Get-ExactlyOneLine 'CG01_RUNNER_CLEANUP_VERIFICATION='
    if ($cleanupMarker -cne 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS') {
        throw 'Wrapper-level container cleanup verification did not pass.'
    }
    $nativeLines = @($lines | Where-Object { $_ -match '^NATIVE_COMMAND_EXIT_CODE=' })
    if ($nativeLines.Count -lt 7) { throw "Expected at least seven native command exit markers; found $($nativeLines.Count)." }
    if (@($nativeLines | Where-Object { $_ -cne 'NATIVE_COMMAND_EXIT_CODE=0' }).Count -gt 0) {
        throw 'At least one native command exit marker was nonzero.'
    }
    if (@($lines | Where-Object { $_ -match '1 passed in ' }).Count -ne 1) {
        throw 'Expected exactly one pytest summary showing 1 passed.'
    }
    $runnerMarker = Get-ExactlyOneLine 'CG01_RUNNER_EXIT_CODE='
    if ($runnerMarker -cne 'CG01_RUNNER_EXIT_CODE=0') { throw "Runner exit marker was not zero: $runnerMarker" }
}
catch {
    $validationFailure = $_
}

# Hash the untouched raw transcript before creating the separate excerpt.
$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript
$excerptPatterns = @(
    '^(RUN_ID|RUN_ID_STATE|SCENARIO_ATTEMPT_STARTED|EXECUTION_MODE|UTC_START|UTC_END|REPOSITORY_ROOT|ORIGIN|MAIN_HEAD|EXECUTABLE_SOURCE_SHA|POSTGRES_IMAGE|WINDOWS_VERSION|POWERSHELL_VERSION|PYTHON_VERSION|UV_VERSION|DOCKER_CLIENT_VERSION|DOCKER_SERVER_VERSION|PINNED_IMAGE_LOCAL_ID|CHECKED_OUT_SOURCE_SHA|DETACHED_SOURCE_SHA_ASSERTION|CG01_APPLICATION_IDENTITY_OPT_IN|UV_OFFLINE|CG01_RUNNER_EXIT_CODE|CG01_WRAPPER_ENV_RESTORATION|CG01_WORKTREE_CLEANUP|CG01_RUNNER_CONTAINER_NAME|CG01_RUNNER_CLEANUP_VERIFICATION)=',
    '^(MIGRATION_DATABASE_ROLE_OBSERVATION|TEST_DATABASE_ROLE_OBSERVATION|APP_TEST_DATABASE_ROLE_OBSERVATION|APPLICATION_SESSION_ROLE_OBSERVATION|ALEMBIC_HEAD|ALEMBIC_CURRENT|R8_IDENTITY_MANIFEST|NATIVE_COMMAND_EXIT_CODE)=',
    '^Disposable container:',
    '^Running targeted pytest selection:',
    '1 passed in ',
    '^Disposable PostgreSQL verification completed successfully\.$',
    '^All tracked database and role-bootstrap environment variables restored exactly\.$',
    '^Removing disposable container and its anonymous volumes\.\.\.$',
    '^Verified disposable container and all attached anonymous volumes are removed\.$'
)
$excerptLines = @($lines | Where-Object {
    $line = $_
    @($excerptPatterns | Where-Object { $line -match $_ }).Count -gt 0
})
Set-Content -LiteralPath $SanitizedExcerpt -Value $excerptLines -Encoding utf8
$excerptHash = (Get-FileHash -LiteralPath $SanitizedExcerpt -Algorithm SHA256).Hash

$metadata = @(
    "RUN_ID=$RunId",
    "EXECUTABLE_SOURCE_SHA=$SourceSha",
    "RAW_TRANSCRIPT=$RawTranscript",
    "RAW_TRANSCRIPT_SHA256=$rawHash",
    "SANITIZED_EXCERPT=$SanitizedExcerpt",
    "SANITIZED_EXCERPT_SHA256=$excerptHash",
    'REDACTIONS=none; excerpt contains selected verification lines only',
    "RUNNER_EXIT_CODE=$runnerExitCode",
    "VALIDATION=$([string](-not $validationFailure))",
    "VALIDATION_ERROR=$validationFailure"
)
Set-Content -LiteralPath $MetadataFile -Value $metadata -Encoding utf8

Write-Host "RAW_TRANSCRIPT_SHA256=$rawHash"
Write-Host "SANITIZED_EXCERPT_SHA256=$excerptHash"
Write-Host "EVIDENCE_METADATA=$MetadataFile"

if ($validationFailure) {
    throw "CG-01 evidence validation failed. Preserve all artifacts; classify the attempt INCONCLUSIVE/BLOCKED/ABORTED as appropriate. Do not retry. $validationFailure"
}

Write-Host 'CG-01 execution and evidence validation completed. Preserve the evidence directory unchanged.'
) {
    throw 'Could not resolve the exact CG-01 wrapper blob SHA.'
}
$packetContent = & git show 'HEAD:docs/development/r8-cg01-application-identity-verification-proposal.md'
if ($LASTEXITCODE -ne 0) {
    throw 'Could not read the CG-01 verification packet from current main.'
}

$packetText = $packetContent -join "`n"

if ($packetText -notmatch '\*\*Execution mode:\*\* On demand\.') {
    throw 'The on-demand CG-01 packet is not present on current main.'
}

if ($packetText -notmatch '\*\*Revision:\*\* 6\.') {
    throw 'The exact CG-01 Revision 6 packet is not present on current main.'
}

# Verify the essential lifecycle rules remain documented.
$packetLifecycleChecks = @(
    @{ Name = 'preflight'; Pattern = '(?i)preflight' },
    @{ Name = 'Run ID'; Pattern = '(?i)Run ID' },
    @{ Name = 'explicit authorization'; Pattern = '(?i)explicit authoriz' },
    @{ Name = 'retry restriction'; Pattern = '(?i)no retries|must not be retried|do not retry' }
)

foreach ($check in $packetLifecycleChecks) {
    if ($packetText -notmatch $check.Pattern) {
        throw "Packet lifecycle check failed: $($check.Name)."
    }
}

$resolvedSource = Get-GitValue @('rev-parse', "$SourceSha^{commit}")
if ($resolvedSource -ne $SourceSha) {
    throw 'Executable source SHA did not resolve exactly.'
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker CLI is unavailable.'
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw 'uv is unavailable.'
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Python is unavailable.'
}
if (-not $env:TEMP) {
    throw 'TEMP is not defined.'
}

$dockerInfo = & docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Docker daemon is unavailable.'
}

$imageInfo = & docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageInfo) {
    throw 'Pinned PostgreSQL image is not already present locally. Do not pull it.'
}

# Create the per-user evidence root if needed, then verify writability
# before Run ID allocation. A supplied -EvidenceRoot overrides the default.
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $EvidenceRoot -Force -ErrorAction Stop | Out-Null
}
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    throw "Evidence root is not an available directory: $EvidenceRoot"
}

$evidenceProbe = Join-Path $EvidenceRoot (
    '.cg01-write-probe-' + [Guid]::NewGuid().ToString('N')
)

try {
    New-Item -ItemType File -Path $evidenceProbe -ErrorAction Stop | Out-Null
}
finally {
    if (Test-Path -LiteralPath $evidenceProbe) {
        Remove-Item -LiteralPath $evidenceProbe -Force -ErrorAction Stop
    }
}

# ------------------------------------------------------------
# DETACHED WORKTREE PREFLIGHT
# Uses an independent GUID, not a formal scenario Run ID.
# ------------------------------------------------------------

function Test-CG01WorktreeRegistered {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath
    )

    $entries = & git -C $RepositoryRoot worktree list --porcelain

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not inspect Git worktree registrations.'
    }

    $target = [System.IO.Path]::GetFullPath($WorktreePath).TrimEnd($pathTrimChars)

    foreach ($entry in $entries) {
        if ($entry -match '^worktree (.+)$') {
            $candidate = [System.IO.Path]::GetFullPath(
                $Matches[1]
            ).TrimEnd($pathTrimChars)

            if ($candidate -ieq $target) {
                return $true
            }
        }
    }

    return $false
}

function Remove-CG01OwnedWorktree {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath,
        [bool]$PathWasAbsent
    )

    $registered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $exists = Test-Path -LiteralPath $WorktreePath

    if ($registered) {
        & git -C $RepositoryRoot worktree remove --force $WorktreePath

        if ($LASTEXITCODE -ne 0) {
            throw "Could not remove registered temporary worktree: $WorktreePath"
        }
    }
    elseif ($exists -and $PathWasAbsent) {
        # The path was absent before this invocation and contains a unique GUID.
        Remove-Item -LiteralPath $WorktreePath -Recurse -Force -ErrorAction Stop
    }
    elseif ($exists) {
        throw "Refusing to remove a path not proven to belong to this invocation: $WorktreePath"
    }

    # A successful removal command is not sufficient evidence. Verify both
    # Git's registration and the filesystem postconditions independently.
    $remainingRegistered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $remainingExists = Test-Path -LiteralPath $WorktreePath

    if ($remainingRegistered) {
        throw "Temporary worktree remains registered after cleanup: $WorktreePath"
    }
    if ($remainingExists) {
        throw "Temporary worktree path remains after cleanup: $WorktreePath"
    }
}

$preflightToken = [Guid]::NewGuid().ToString('N')
$worktree = Join-Path $env:TEMP "watch-cg01-preflight-$preflightToken"

if (Test-Path -LiteralPath $worktree) {
    throw "Generated preflight worktree path unexpectedly exists: $worktree"
}

$worktreePathWasAbsent = $true
$worktreeOwned = $false
$checkedOutSha = $null

try {
    & git worktree add --detach $worktree $SourceSha
    $worktreeAddExitCode = $LASTEXITCODE

    # Inspect both registration and filesystem state even when Git fails.
    $worktreeRegistered = Test-CG01WorktreeRegistered $root $worktree
    $worktreePathExists = Test-Path -LiteralPath $worktree

    if ($worktreeRegistered -or $worktreePathExists) {
        $worktreeOwned = $true
    }

    if ($worktreeAddExitCode -ne 0) {
        throw 'Could not create detached executable-baseline worktree.'
    }

    if (-not $worktreeRegistered -or -not $worktreePathExists) {
        throw 'Git reported worktree creation, but the expected registered directory is absent.'
    }

    $checkedOutSha = Get-GitValue @(
        '-C',
        $worktree,
        'rev-parse',
        'HEAD'
    )

    if ($checkedOutSha -cne $SourceSha) {
        throw "Detached worktree SHA mismatch. Expected $SourceSha; observed $checkedOutSha."
    }

    Write-Host "PREFLIGHT_CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'PREFLIGHT_DETACHED_SOURCE_SHA_ASSERTION=PASS'
}
catch {
    $preflightFailure = $_
    $preflightCleanupFailure = $null

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        }
        catch {
            $preflightCleanupFailure = $_
        }
    }

    if ($preflightCleanupFailure) {
        throw "Preflight failed before Run ID allocation: $preflightFailure. Worktree cleanup also failed: $preflightCleanupFailure"
    }

    throw "Preflight failed before Run ID allocation: $preflightFailure"
}

$envNames = @(
    'WATCH_CG01_USE_APPLICATION_TEST_IDENTITY',
    'UV_OFFLINE'
)

$envStates = @{}
try {
    foreach ($name in $envNames) {
        $envStates[$name] = Get-ProcessEnvState $name
    }
}
catch {
    $environmentCaptureFailure = $_
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
    }
    catch {
        $environmentCaptureFailure = "$environmentCaptureFailure; worktree cleanup failed: $($_.ToString())"
    }
    throw "Preflight failed before Run ID allocation while capturing process environment state: $environmentCaptureFailure"
}

# ------------------------------------------------------------
# FORMAL RUN ID ALLOCATION
# All technical preflight checks have passed.
# ------------------------------------------------------------

$runTimestamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$runSuffix = [Guid]::NewGuid().ToString('N').Substring(0, 8)

$RunId = "R8IT-CG01-$runTimestamp-$runSuffix"

$runIdState = 'RESERVED_NOT_INVOKED'
$scenarioAttemptStarted = $false

$EvidenceDir = Join-Path $EvidenceRoot $RunId
$RawTranscript = Join-Path $EvidenceDir "$RunId-raw-transcript.txt"
$SanitizedExcerpt = Join-Path $EvidenceDir "$RunId-sanitized-excerpt.txt"
$MetadataFile = Join-Path $EvidenceDir "$RunId-metadata.txt"

Write-Host "RUN_ID_RESERVED=$RunId"
Write-Host 'RUN_ID_STATE=RESERVED_NOT_INVOKED'

if (Test-Path -LiteralPath $EvidenceDir) {
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        Write-Host "PRE_RUN_WORKTREE_CLEANUP_FAILURE=$($_.ToString())"
    }

    throw "Run ID $RunId is reserved but its evidence directory already exists. No scenario attempt occurred. Do not reuse this ID."
}

try {
    New-Item -ItemType Directory -Path $EvidenceDir -ErrorAction Stop | Out-Null
}
catch {
    $evidenceInitFailure = $_

    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        $evidenceInitFailure = "$evidenceInitFailure; worktree cleanup failed: $($_.ToString())"
    }

    throw "Run ID $RunId is reserved but evidence initialization failed before runner invocation. Do not reuse this ID. $evidenceInitFailure"
}

$transcriptStarted = $false
$locationPushed = $false
$runnerExitCode = $null
$failure = $null
$cleanupFailures = @()
$startUtc = [DateTime]::UtcNow.ToString('o')

# ------------------------------------------------------------
# EXECUTION
# ------------------------------------------------------------

try {
    Start-Transcript -LiteralPath $RawTranscript -NoClobber -ErrorAction Stop | Out-Null
    $transcriptStarted = $true

    Write-Host "RUN_ID=$RunId"
    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=NO'
    Write-Host 'EXECUTION_MODE=ON_DEMAND'
    Write-Host "UTC_START=$startUtc"
    Write-Host "REPOSITORY_ROOT=$root"
    Write-Host "ORIGIN=$origin"
    Write-Host "MAIN_HEAD=$head"
    Write-Host "PACKET_BLOB_SHA=$resolvedPacketBlob"
    Write-Host "WRAPPER_BLOB_SHA=$resolvedWrapperBlob"
    Write-Host "EXECUTABLE_SOURCE_SHA=$SourceSha"
    Write-Host "POSTGRES_IMAGE=$Image"
    Write-Host "WINDOWS_VERSION=$([Environment]::OSVersion.Version)"
    Write-Host "POWERSHELL_VERSION=$($PSVersionTable.PSVersion)"
    Write-Host "PYTHON_VERSION=$((& python --version 2>&1 | Out-String).Trim())"
    Write-Host "UV_VERSION=$((& uv --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_CLIENT_VERSION=$((& docker --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_SERVER_VERSION=$dockerInfo"
    Write-Host "PINNED_IMAGE_LOCAL_ID=$imageInfo"
    Write-Host "CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'DETACHED_SOURCE_SHA_ASSERTION=PASS'

    Push-Location $worktree
    $locationPushed = $true

    $env:WATCH_CG01_USE_APPLICATION_TEST_IDENTITY = '1'
    $env:UV_OFFLINE = '1'

    Write-Host 'CG01_APPLICATION_IDENTITY_OPT_IN=1'
    Write-Host 'UV_OFFLINE=1'

    Write-Host 'RUNNER_COMMAND= .\scripts\test-disposable-postgres.ps1 -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" -PytestArgs @("tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence", "-s")'

    Write-Host 'Invoking the exact packet-pinned runner command once; no retry will be attempted.'

    # Formal attempt boundary. Once invocation begins, this Run ID is consumed.
    $runIdState = 'CONSUMED_RUNNER_INVOKED'
    $scenarioAttemptStarted = $true

    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=YES'

    & .\scripts\test-disposable-postgres.ps1 `
        -Image 'pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f' `
        -PytestArgs @(
            'tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence',
            '-s'
        )

    $runnerExitCode = $LASTEXITCODE
    Write-Host "CG01_RUNNER_EXIT_CODE=$runnerExitCode"

    if ($runnerExitCode -ne 0) {
        throw "CG-01 runner returned exit code $runnerExitCode."
    }

    # Independently verify container removal using exact-name comparison.
    $runnerTranscriptLines = Get-Content -LiteralPath $RawTranscript
    $runnerContainerLines = @(
        $runnerTranscriptLines |
            Where-Object { $_ -match '^Disposable container: ' }
    )

    if ($runnerContainerLines.Count -ne 1) {
        throw "Expected exactly one disposable container identity; found $($runnerContainerLines.Count)."
    }

    $runnerContainerName = $runnerContainerLines[0].Substring(
        'Disposable container: '.Length
    ).Trim()

    if (-not $runnerContainerName) {
        throw 'Disposable container name is empty.'
    }

    $remainingContainerNames = & docker container ls -a --format '{{.Names}}'

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not independently verify disposable container absence.'
    }

    if (@(
        $remainingContainerNames |
            Where-Object { $_.Trim() -ceq $runnerContainerName }
    ).Count -ne 0) {
        throw "Disposable container remains after runner cleanup: $runnerContainerName"
    }

    Write-Host "CG01_RUNNER_CONTAINER_NAME=$runnerContainerName"
    Write-Host 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS'
}
catch {
    $failure = $_

    if ($transcriptStarted) {
        Write-Host "CG01_EXECUTION_ERROR=$($_.ToString())"
    }
}
finally {
    if ($locationPushed) {
        foreach ($name in $envNames) {
            try {
                Restore-ProcessEnv $name $envStates[$name]
            }
            catch {
                $cleanupFailures += "Environment restoration failed for ${name}: $($_.ToString())"
            }
        }

        if (@(
            $cleanupFailures |
                Where-Object { $_ -like 'Environment restoration failed*' }
        ).Count -eq 0) {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=PASS'
        }
        else {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=FAIL'
        }

        try {
            Pop-Location
        }
        catch {
            $cleanupFailures += "Pop-Location failed: $($_.ToString())"
        }
    }

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
            Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
        }
        catch {
            $cleanupFailures += "Worktree cleanup failed: $($_.ToString())"

            if ($transcriptStarted) {
                Write-Host "WORKTREE_CLEANUP_ERROR=$($_.ToString())"
            }
        }
    }

    if ($cleanupFailures.Count -gt 0) {
        $cleanupText = $cleanupFailures -join ' | '

        if ($failure) {
            $failure = "$failure; cleanup failures: $cleanupText"
        }
        else {
            $failure = "Cleanup failures: $cleanupText"
        }
    }

    if ($transcriptStarted) {
        Write-Host "UTC_END=$([DateTime]::UtcNow.ToString('o'))"

        try {
            Stop-Transcript | Out-Null
        }
        catch {
            if ($failure) {
                $failure = "$failure; Stop-Transcript failed: $($_.ToString())"
            }
            else {
                $failure = "Stop-Transcript failed: $($_.ToString())"
            }
        }
    }
}

# If transcript initialization failed, preserve the reserved-but-uninvoked
# classification. Never reuse this Run ID.
if (-not $transcriptStarted -or -not (Test-Path -LiteralPath $RawTranscript)) {
    $initializationMetadata = @(
        "RUN_ID=$RunId",
        "RUN_ID_STATE=$runIdState",
        "SCENARIO_ATTEMPT_STARTED=$([string]$scenarioAttemptStarted)",
        "EXECUTABLE_SOURCE_SHA=$SourceSha",
        "PACKET_BLOB_SHA=$resolvedPacketBlob",
        "WRAPPER_BLOB_SHA=$resolvedWrapperBlob",
        'VALIDATION=NOT_RUN',
        "INITIALIZATION_FAILURE=$failure",
        "CLEANUP_FAILURES=$($cleanupFailures -join ' | ')",
        'CLASSIFICATION=RESERVED_BUT_UNINVOKED'
    )

    try {
        Set-Content -LiteralPath $MetadataFile `
            -Value $initializationMetadata `
            -Encoding utf8 `
            -ErrorAction Stop
    }
    catch {
        Write-Host "Could not persist initialization metadata: $($_.ToString())"
    }

    throw "Run ID $RunId was reserved but transcript initialization failed. Scenario runner was not invoked; do not reuse this ID. $failure"
}

$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript

function Get-ExactlyOneLine {
    param([string]$Prefix)
    $matches = @($lines | Where-Object { $_ -match ("^" + [regex]::Escape($Prefix)) })
    if ($matches.Count -ne 1) { throw "Expected exactly one '$Prefix' marker; found $($matches.Count)." }
    return [string]$matches[0]
}

function Assert-RoleObservation {
    param([string]$Prefix, [string]$ExpectedRole)
    $line = Get-ExactlyOneLine $Prefix
    $jsonText = $line.Substring($Prefix.Length)
    $observation = @($jsonText | ConvertFrom-Json)
    if ($observation.Count -ne 3) { throw "$Prefix must contain session_user, current_user, and server version." }
    if ($observation[0] -ne $ExpectedRole -or $observation[1] -ne $ExpectedRole) {
        throw "$Prefix expected both identities to be '$ExpectedRole'; observed '$($observation[0])'/'$($observation[1])'."
    }
    if ([string]$observation[2] -notmatch 'PostgreSQL') { throw "$Prefix lacks a PostgreSQL server version." }
    return $line
}

function Assert-ManifestGuid {
    param([object]$Value, [string]$Field)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse([string]$Value, [ref]$parsed)) {
        throw "Manifest identity '$Field' is not a valid GUID."
    }
}

$validationFailure = $null
$manifest = $null
$containerName = $null
try {
    if ($failure) { throw "Execution wrapper failed: $failure" }
    if ($runnerExitCode -ne 0) { throw "Runner exit code was not zero: $runnerExitCode" }

    $null = Assert-RoleObservation 'MIGRATION_DATABASE_ROLE_OBSERVATION=' 'watch_migrator'
    $null = Assert-RoleObservation 'TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test'
    $null = Assert-RoleObservation 'APP_TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test_app'
    $null = Assert-RoleObservation 'APPLICATION_SESSION_ROLE_OBSERVATION=' 'watch_test_app'

    foreach ($prefix in @('ALEMBIC_HEAD=', 'ALEMBIC_CURRENT=')) {
        $line = Get-ExactlyOneLine $prefix
        if ($line.Substring($prefix.Length) -ne '0020_rw4_task_identity') {
            throw "$prefix did not equal 0020_rw4_task_identity."
        }
    }

    foreach ($pin in @(@{ Prefix = 'PACKET_BLOB_SHA='; Value = $resolvedPacketBlob }, @{ Prefix = 'WRAPPER_BLOB_SHA='; Value = $resolvedWrapperBlob })) {
        $pinLine = Get-ExactlyOneLine $pin.Prefix
        if ($pinLine.Substring($pin.Prefix.Length) -cne $pin.Value) {
            throw "$($pin.Prefix) does not match the preflight-resolved Git blob."
        }
    }

    $manifestLine = Get-ExactlyOneLine 'R8_IDENTITY_MANIFEST='
    $manifestJson = $manifestLine.Substring('R8_IDENTITY_MANIFEST='.Length)
    $manifest = $manifestJson | ConvertFrom-Json
    if ($manifest.scenario -cne 'CG-01') { throw 'Manifest scenario must be CG-01.' }

    $identityFields = @(
        'team_id', 'team_policy_id', 'preexisting_thread_id', 'source_task_id',
        'signal_id', 'operator_request_idempotency_key', 'operator_task_id',
        'hypothesis_id', 'evidence_link_id', 'outcome_id'
    )
    foreach ($field in $identityFields) {
        if (-not $manifest.identities.$field) { throw "Manifest identity '$field' is missing." }
        Assert-ManifestGuid $manifest.identities.$field $field
    }
    $expectedSnapshotRef = "snap://sha256/$ExpectedSnapshotHash"
    $expectedCanonicalSnapshotHash = "sha256:$ExpectedSnapshotHash"
    if ($manifest.identities.snapshot_ref -cne $expectedSnapshotRef) {
        throw 'Manifest snapshot_ref does not match the packet-pinned fixture hash.'
    }
    if ($manifest.identities.snapshot_hash -cne $expectedCanonicalSnapshotHash) {
        throw 'Manifest snapshot_hash does not match the packet-pinned fixture hash.'
    }

    $evidenceLink = $manifest.identities.evidence_link
    if ($null -eq $evidenceLink) { throw 'Manifest persisted EvidenceLink object is missing.' }
    if ($evidenceLink.source_kind -cne 'signal') { throw 'Persisted EvidenceLink source_kind must equal signal.' }
    Assert-ManifestGuid $evidenceLink.signal_id 'evidence_link.signal_id'
    if ($evidenceLink.signal_id -cne $manifest.identities.signal_id) {
        throw 'Persisted EvidenceLink Signal identity differs from the fixture Signal identity.'
    }
    if ($evidenceLink.snapshot_ref -cne $expectedSnapshotRef) {
        throw 'Persisted EvidenceLink snapshot_ref does not match the packet-pinned fixture.'
    }
    if ($evidenceLink.snapshot_hash -cne $expectedCanonicalSnapshotHash) {
        throw 'Persisted EvidenceLink snapshot_hash does not match the packet-pinned fixture.'
    }
    if ($evidenceLink.quote_text -cne $ExpectedQuote) {
        throw 'Persisted EvidenceLink quote_text does not match the packet-pinned quote.'
    }
    if ([int]$evidenceLink.quote_start -ne $ExpectedQuoteStart -or
        [int]$evidenceLink.quote_end -ne $ExpectedQuoteEnd) {
        throw 'Persisted EvidenceLink quote offsets do not match the exact Snapshot byte-content offsets.'
    }

    foreach ($field in @('request_event_ids', 'commit_event_ids', 'completion_event_ids', 'durable_outcome_ids')) {
        $values = @($manifest.identities.$field)
        if ($values.Count -ne 1) { throw "Manifest identities.$field must contain exactly one ID." }
        Assert-ManifestGuid $values[0] "identities.$field"
    }
    if ($manifest.identities.outcome_id -cne $manifest.identities.durable_outcome_ids[0]) {
        throw 'Manifest outcome_id does not match its durable outcome identity.'
    }

    $obs = $manifest.observations
    $requiredObservationFields = @(
        'first_result_status',
        'first_result_committed_count',
        'rejected_count',
        'attempt_count'
    )
    foreach ($field in $requiredObservationFields) {
        if ($obs.PSObject.Properties.Name -notcontains $field) {
            throw "Manifest observation '$field' is missing."
        }
    }
    if ([string]$obs.first_result_status -cne 'done') {
        throw 'Manifest first_result_status must equal done.'
    }
    if ([int]$obs.first_result_committed_count -ne 2) {
        throw 'Manifest committed count must equal 2.'
    }
    if ([int]$obs.rejected_count -ne 0) { throw 'Manifest rejected_count must equal zero.' }
    if ([int]$obs.attempt_count -ne 1) { throw 'Manifest attempt_count must equal one.' }
    if ($obs.replay -ne $true) { throw 'Manifest must record replay=true.' }
    if ($obs.replay_task_id -cne $manifest.identities.operator_task_id) { throw 'Replay Task identity differs from first result.' }
    if ($obs.replay_outcome_id -cne $manifest.identities.outcome_id) { throw 'Replay Outcome identity differs from first result.' }
    foreach ($field in @('request_event_count', 'commit_event_count', 'completion_event_count', 'evidence_link_count')) {
        if ([int]$obs.$field -ne 1) { throw "Manifest observation '$field' must equal 1." }
    }
    if ([int]$obs.confidence_change_count -ne 0) { throw 'Manifest confidence_change_count must equal zero.' }
    foreach ($field in @('team_experience_before', 'team_experience_after_commit', 'team_experience_after_replay')) {
        if ([int]$obs.$field -ne 0) { throw "Manifest observation '$field' must equal zero." }
    }

    foreach ($marker in @(
        'Disposable PostgreSQL verification completed successfully.',
        'All tracked database and role-bootstrap environment variables restored exactly.',
        'Verified disposable container and all attached anonymous volumes are removed.'
    )) {
        if (@($lines | Where-Object { $_ -ceq $marker }).Count -ne 1) {
            throw "Required runner completion marker missing or duplicated: $marker"
        }
    }

    $wrapperEnvMarker = Get-ExactlyOneLine 'CG01_WRAPPER_ENV_RESTORATION='
    if ($wrapperEnvMarker -cne 'CG01_WRAPPER_ENV_RESTORATION=PASS') {
        throw 'Wrapper process-environment restoration was not verified.'
    }
    $sourceMarker = Get-ExactlyOneLine 'DETACHED_SOURCE_SHA_ASSERTION='
    if ($sourceMarker -cne 'DETACHED_SOURCE_SHA_ASSERTION=PASS') {
        throw 'Detached source SHA assertion did not pass.'
    }
    $worktreeMarker = Get-ExactlyOneLine 'CG01_WORKTREE_CLEANUP='
    if ($worktreeMarker -cne 'CG01_WORKTREE_CLEANUP=PASS') {
        throw 'Temporary worktree cleanup did not pass.'
    }

    $containerLines = @($lines | Where-Object { $_ -match '^Disposable container: ' })
    if ($containerLines.Count -ne 1) { throw "Expected exactly one disposable container identity; found $($containerLines.Count)." }
    $containerName = $containerLines[0].Substring('Disposable container: '.Length).Trim()
    if (-not $containerName) { throw 'Disposable container name is empty.' }
    $containerMarker = Get-ExactlyOneLine 'CG01_RUNNER_CONTAINER_NAME='
    if ($containerMarker.Substring('CG01_RUNNER_CONTAINER_NAME='.Length) -cne $containerName) {
        throw 'Structured runner container marker does not match the runner output.'
    }
    $cleanupMarker = Get-ExactlyOneLine 'CG01_RUNNER_CLEANUP_VERIFICATION='
    if ($cleanupMarker -cne 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS') {
        throw 'Wrapper-level container cleanup verification did not pass.'
    }
    $nativeLines = @($lines | Where-Object { $_ -match '^NATIVE_COMMAND_EXIT_CODE=' })
    if ($nativeLines.Count -lt 7) { throw "Expected at least seven native command exit markers; found $($nativeLines.Count)." }
    if (@($nativeLines | Where-Object { $_ -cne 'NATIVE_COMMAND_EXIT_CODE=0' }).Count -gt 0) {
        throw 'At least one native command exit marker was nonzero.'
    }
    if (@($lines | Where-Object { $_ -match '1 passed in ' }).Count -ne 1) {
        throw 'Expected exactly one pytest summary showing 1 passed.'
    }
    $runnerMarker = Get-ExactlyOneLine 'CG01_RUNNER_EXIT_CODE='
    if ($runnerMarker -cne 'CG01_RUNNER_EXIT_CODE=0') { throw "Runner exit marker was not zero: $runnerMarker" }
}
catch {
    $validationFailure = $_
}

# Hash the untouched raw transcript before creating the separate excerpt.
$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript
$excerptPatterns = @(
    '^(RUN_ID|RUN_ID_STATE|SCENARIO_ATTEMPT_STARTED|EXECUTION_MODE|UTC_START|UTC_END|REPOSITORY_ROOT|ORIGIN|MAIN_HEAD|EXECUTABLE_SOURCE_SHA|POSTGRES_IMAGE|WINDOWS_VERSION|POWERSHELL_VERSION|PYTHON_VERSION|UV_VERSION|DOCKER_CLIENT_VERSION|DOCKER_SERVER_VERSION|PINNED_IMAGE_LOCAL_ID|CHECKED_OUT_SOURCE_SHA|DETACHED_SOURCE_SHA_ASSERTION|CG01_APPLICATION_IDENTITY_OPT_IN|UV_OFFLINE|CG01_RUNNER_EXIT_CODE|CG01_WRAPPER_ENV_RESTORATION|CG01_WORKTREE_CLEANUP|CG01_RUNNER_CONTAINER_NAME|CG01_RUNNER_CLEANUP_VERIFICATION)=',
    '^(MIGRATION_DATABASE_ROLE_OBSERVATION|TEST_DATABASE_ROLE_OBSERVATION|APP_TEST_DATABASE_ROLE_OBSERVATION|APPLICATION_SESSION_ROLE_OBSERVATION|ALEMBIC_HEAD|ALEMBIC_CURRENT|R8_IDENTITY_MANIFEST|NATIVE_COMMAND_EXIT_CODE)=',
    '^Disposable container:',
    '^Running targeted pytest selection:',
    '1 passed in ',
    '^Disposable PostgreSQL verification completed successfully\.$',
    '^All tracked database and role-bootstrap environment variables restored exactly\.$',
    '^Removing disposable container and its anonymous volumes\.\.\.$',
    '^Verified disposable container and all attached anonymous volumes are removed\.$'
)
$excerptLines = @($lines | Where-Object {
    $line = $_
    @($excerptPatterns | Where-Object { $line -match $_ }).Count -gt 0
})
Set-Content -LiteralPath $SanitizedExcerpt -Value $excerptLines -Encoding utf8
$excerptHash = (Get-FileHash -LiteralPath $SanitizedExcerpt -Algorithm SHA256).Hash

$metadata = @(
    "RUN_ID=$RunId",
    "EXECUTABLE_SOURCE_SHA=$SourceSha",
    "PACKET_BLOB_SHA=$resolvedPacketBlob",
    "WRAPPER_BLOB_SHA=$resolvedWrapperBlob",
    "RAW_TRANSCRIPT=$RawTranscript",
    "RAW_TRANSCRIPT_SHA256=$rawHash",
    "SANITIZED_EXCERPT=$SanitizedExcerpt",
    "SANITIZED_EXCERPT_SHA256=$excerptHash",
    'REDACTIONS=none; excerpt contains selected verification lines only',
    "RUNNER_EXIT_CODE=$runnerExitCode",
    "VALIDATION=$([string](-not $validationFailure))",
    "VALIDATION_ERROR=$validationFailure"
)
Set-Content -LiteralPath $MetadataFile -Value $metadata -Encoding utf8

Write-Host "RAW_TRANSCRIPT_SHA256=$rawHash"
Write-Host "SANITIZED_EXCERPT_SHA256=$excerptHash"
Write-Host "EVIDENCE_METADATA=$MetadataFile"

if ($validationFailure) {
    throw "CG-01 evidence validation failed. Preserve all artifacts; classify the attempt INCONCLUSIVE/BLOCKED/ABORTED as appropriate. Do not retry. $validationFailure"
}

Write-Host 'CG-01 execution and evidence validation completed. Preserve the evidence directory unchanged.'
) {
    throw 'Could not resolve the exact CG-01 wrapper blob SHA.'
}
$packetContent = & git show 'HEAD:docs/development/r8-cg01-application-identity-verification-proposal.md'
if ($LASTEXITCODE -ne 0) {
    throw 'Could not read the CG-01 verification packet from current main.'
}

$packetText = $packetContent -join "`n"

if ($packetText -notmatch '\*\*Execution mode:\*\* On demand\.') {
    throw 'The on-demand CG-01 packet is not present on current main.'
}

if ($packetText -notmatch '\*\*Revision:\*\* 5\.') {
    throw 'The exact CG-01 Revision 5 packet is not present on current main.'
}

# Verify the essential lifecycle rules remain documented.
$packetLifecycleChecks = @(
    @{ Name = 'preflight'; Pattern = '(?i)preflight' },
    @{ Name = 'Run ID'; Pattern = '(?i)Run ID' },
    @{ Name = 'explicit authorization'; Pattern = '(?i)explicit authoriz' },
    @{ Name = 'retry restriction'; Pattern = '(?i)no retries|must not be retried|do not retry' }
)

foreach ($check in $packetLifecycleChecks) {
    if ($packetText -notmatch $check.Pattern) {
        throw "Packet lifecycle check failed: $($check.Name)."
    }
}

$resolvedSource = Get-GitValue @('rev-parse', "$SourceSha^{commit}")
if ($resolvedSource -ne $SourceSha) {
    throw 'Executable source SHA did not resolve exactly.'
}

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker CLI is unavailable.'
}
if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw 'uv is unavailable.'
}
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Python is unavailable.'
}
if (-not $env:TEMP) {
    throw 'TEMP is not defined.'
}

$dockerInfo = & docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) {
    throw 'Docker daemon is unavailable.'
}

$imageInfo = & docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageInfo) {
    throw 'Pinned PostgreSQL image is not already present locally. Do not pull it.'
}

# Create the per-user evidence root if needed, then verify writability
# before Run ID allocation. A supplied -EvidenceRoot overrides the default.
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    New-Item -ItemType Directory -Path $EvidenceRoot -Force -ErrorAction Stop | Out-Null
}
if (-not (Test-Path -LiteralPath $EvidenceRoot -PathType Container)) {
    throw "Evidence root is not an available directory: $EvidenceRoot"
}

$evidenceProbe = Join-Path $EvidenceRoot (
    '.cg01-write-probe-' + [Guid]::NewGuid().ToString('N')
)

try {
    New-Item -ItemType File -Path $evidenceProbe -ErrorAction Stop | Out-Null
}
finally {
    if (Test-Path -LiteralPath $evidenceProbe) {
        Remove-Item -LiteralPath $evidenceProbe -Force -ErrorAction Stop
    }
}

# ------------------------------------------------------------
# DETACHED WORKTREE PREFLIGHT
# Uses an independent GUID, not a formal scenario Run ID.
# ------------------------------------------------------------

function Test-CG01WorktreeRegistered {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath
    )

    $entries = & git -C $RepositoryRoot worktree list --porcelain

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not inspect Git worktree registrations.'
    }

    $target = [System.IO.Path]::GetFullPath($WorktreePath).TrimEnd($pathTrimChars)

    foreach ($entry in $entries) {
        if ($entry -match '^worktree (.+)$') {
            $candidate = [System.IO.Path]::GetFullPath(
                $Matches[1]
            ).TrimEnd($pathTrimChars)

            if ($candidate -ieq $target) {
                return $true
            }
        }
    }

    return $false
}

function Remove-CG01OwnedWorktree {
    param(
        [string]$RepositoryRoot,
        [string]$WorktreePath,
        [bool]$PathWasAbsent
    )

    $registered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $exists = Test-Path -LiteralPath $WorktreePath

    if ($registered) {
        & git -C $RepositoryRoot worktree remove --force $WorktreePath

        if ($LASTEXITCODE -ne 0) {
            throw "Could not remove registered temporary worktree: $WorktreePath"
        }
    }
    elseif ($exists -and $PathWasAbsent) {
        # The path was absent before this invocation and contains a unique GUID.
        Remove-Item -LiteralPath $WorktreePath -Recurse -Force -ErrorAction Stop
    }
    elseif ($exists) {
        throw "Refusing to remove a path not proven to belong to this invocation: $WorktreePath"
    }

    # A successful removal command is not sufficient evidence. Verify both
    # Git's registration and the filesystem postconditions independently.
    $remainingRegistered = Test-CG01WorktreeRegistered $RepositoryRoot $WorktreePath
    $remainingExists = Test-Path -LiteralPath $WorktreePath

    if ($remainingRegistered) {
        throw "Temporary worktree remains registered after cleanup: $WorktreePath"
    }
    if ($remainingExists) {
        throw "Temporary worktree path remains after cleanup: $WorktreePath"
    }
}

$preflightToken = [Guid]::NewGuid().ToString('N')
$worktree = Join-Path $env:TEMP "watch-cg01-preflight-$preflightToken"

if (Test-Path -LiteralPath $worktree) {
    throw "Generated preflight worktree path unexpectedly exists: $worktree"
}

$worktreePathWasAbsent = $true
$worktreeOwned = $false
$checkedOutSha = $null

try {
    & git worktree add --detach $worktree $SourceSha
    $worktreeAddExitCode = $LASTEXITCODE

    # Inspect both registration and filesystem state even when Git fails.
    $worktreeRegistered = Test-CG01WorktreeRegistered $root $worktree
    $worktreePathExists = Test-Path -LiteralPath $worktree

    if ($worktreeRegistered -or $worktreePathExists) {
        $worktreeOwned = $true
    }

    if ($worktreeAddExitCode -ne 0) {
        throw 'Could not create detached executable-baseline worktree.'
    }

    if (-not $worktreeRegistered -or -not $worktreePathExists) {
        throw 'Git reported worktree creation, but the expected registered directory is absent.'
    }

    $checkedOutSha = Get-GitValue @(
        '-C',
        $worktree,
        'rev-parse',
        'HEAD'
    )

    if ($checkedOutSha -cne $SourceSha) {
        throw "Detached worktree SHA mismatch. Expected $SourceSha; observed $checkedOutSha."
    }

    Write-Host "PREFLIGHT_CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'PREFLIGHT_DETACHED_SOURCE_SHA_ASSERTION=PASS'
}
catch {
    $preflightFailure = $_
    $preflightCleanupFailure = $null

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        }
        catch {
            $preflightCleanupFailure = $_
        }
    }

    if ($preflightCleanupFailure) {
        throw "Preflight failed before Run ID allocation: $preflightFailure. Worktree cleanup also failed: $preflightCleanupFailure"
    }

    throw "Preflight failed before Run ID allocation: $preflightFailure"
}

$envNames = @(
    'WATCH_CG01_USE_APPLICATION_TEST_IDENTITY',
    'UV_OFFLINE'
)

$envStates = @{}
try {
    foreach ($name in $envNames) {
        $envStates[$name] = Get-ProcessEnvState $name
    }
}
catch {
    $environmentCaptureFailure = $_
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
        Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
    }
    catch {
        $environmentCaptureFailure = "$environmentCaptureFailure; worktree cleanup failed: $($_.ToString())"
    }
    throw "Preflight failed before Run ID allocation while capturing process environment state: $environmentCaptureFailure"
}

# ------------------------------------------------------------
# FORMAL RUN ID ALLOCATION
# All technical preflight checks have passed.
# ------------------------------------------------------------

$runTimestamp = [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ')
$runSuffix = [Guid]::NewGuid().ToString('N').Substring(0, 8)

$RunId = "R8IT-CG01-$runTimestamp-$runSuffix"

$runIdState = 'RESERVED_NOT_INVOKED'
$scenarioAttemptStarted = $false

$EvidenceDir = Join-Path $EvidenceRoot $RunId
$RawTranscript = Join-Path $EvidenceDir "$RunId-raw-transcript.txt"
$SanitizedExcerpt = Join-Path $EvidenceDir "$RunId-sanitized-excerpt.txt"
$MetadataFile = Join-Path $EvidenceDir "$RunId-metadata.txt"

Write-Host "RUN_ID_RESERVED=$RunId"
Write-Host 'RUN_ID_STATE=RESERVED_NOT_INVOKED'

if (Test-Path -LiteralPath $EvidenceDir) {
    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        Write-Host "PRE_RUN_WORKTREE_CLEANUP_FAILURE=$($_.ToString())"
    }

    throw "Run ID $RunId is reserved but its evidence directory already exists. No scenario attempt occurred. Do not reuse this ID."
}

try {
    New-Item -ItemType Directory -Path $EvidenceDir -ErrorAction Stop | Out-Null
}
catch {
    $evidenceInitFailure = $_

    try {
        Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
    }
    catch {
        $evidenceInitFailure = "$evidenceInitFailure; worktree cleanup failed: $($_.ToString())"
    }

    throw "Run ID $RunId is reserved but evidence initialization failed before runner invocation. Do not reuse this ID. $evidenceInitFailure"
}

$transcriptStarted = $false
$locationPushed = $false
$runnerExitCode = $null
$failure = $null
$cleanupFailures = @()
$startUtc = [DateTime]::UtcNow.ToString('o')

# ------------------------------------------------------------
# EXECUTION
# ------------------------------------------------------------

try {
    Start-Transcript -LiteralPath $RawTranscript -NoClobber -ErrorAction Stop | Out-Null
    $transcriptStarted = $true

    Write-Host "RUN_ID=$RunId"
    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=NO'
    Write-Host 'EXECUTION_MODE=ON_DEMAND'
    Write-Host "UTC_START=$startUtc"
    Write-Host "REPOSITORY_ROOT=$root"
    Write-Host "ORIGIN=$origin"
    Write-Host "MAIN_HEAD=$head"
    Write-Host "EXECUTABLE_SOURCE_SHA=$SourceSha"
    Write-Host "POSTGRES_IMAGE=$Image"
    Write-Host "WINDOWS_VERSION=$([Environment]::OSVersion.Version)"
    Write-Host "POWERSHELL_VERSION=$($PSVersionTable.PSVersion)"
    Write-Host "PYTHON_VERSION=$((& python --version 2>&1 | Out-String).Trim())"
    Write-Host "UV_VERSION=$((& uv --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_CLIENT_VERSION=$((& docker --version 2>&1 | Out-String).Trim())"
    Write-Host "DOCKER_SERVER_VERSION=$dockerInfo"
    Write-Host "PINNED_IMAGE_LOCAL_ID=$imageInfo"
    Write-Host "CHECKED_OUT_SOURCE_SHA=$checkedOutSha"
    Write-Host 'DETACHED_SOURCE_SHA_ASSERTION=PASS'

    Push-Location $worktree
    $locationPushed = $true

    $env:WATCH_CG01_USE_APPLICATION_TEST_IDENTITY = '1'
    $env:UV_OFFLINE = '1'

    Write-Host 'CG01_APPLICATION_IDENTITY_OPT_IN=1'
    Write-Host 'UV_OFFLINE=1'

    Write-Host 'RUNNER_COMMAND= .\scripts\test-disposable-postgres.ps1 -Image "pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f" -PytestArgs @("tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence", "-s")'

    Write-Host 'Invoking the exact packet-pinned runner command once; no retry will be attempted.'

    # Formal attempt boundary. Once invocation begins, this Run ID is consumed.
    $runIdState = 'CONSUMED_RUNNER_INVOKED'
    $scenarioAttemptStarted = $true

    Write-Host "RUN_ID_STATE=$runIdState"
    Write-Host 'SCENARIO_ATTEMPT_STARTED=YES'

    & .\scripts\test-disposable-postgres.ps1 `
        -Image 'pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f' `
        -PytestArgs @(
            'tests/test_world_memory.py::test_operator_update_creates_low_hypothesis_and_verified_evidence',
            '-s'
        )

    $runnerExitCode = $LASTEXITCODE
    Write-Host "CG01_RUNNER_EXIT_CODE=$runnerExitCode"

    if ($runnerExitCode -ne 0) {
        throw "CG-01 runner returned exit code $runnerExitCode."
    }

    # Independently verify container removal using exact-name comparison.
    $runnerTranscriptLines = Get-Content -LiteralPath $RawTranscript
    $runnerContainerLines = @(
        $runnerTranscriptLines |
            Where-Object { $_ -match '^Disposable container: ' }
    )

    if ($runnerContainerLines.Count -ne 1) {
        throw "Expected exactly one disposable container identity; found $($runnerContainerLines.Count)."
    }

    $runnerContainerName = $runnerContainerLines[0].Substring(
        'Disposable container: '.Length
    ).Trim()

    if (-not $runnerContainerName) {
        throw 'Disposable container name is empty.'
    }

    $remainingContainerNames = & docker container ls -a --format '{{.Names}}'

    if ($LASTEXITCODE -ne 0) {
        throw 'Could not independently verify disposable container absence.'
    }

    if (@(
        $remainingContainerNames |
            Where-Object { $_.Trim() -ceq $runnerContainerName }
    ).Count -ne 0) {
        throw "Disposable container remains after runner cleanup: $runnerContainerName"
    }

    Write-Host "CG01_RUNNER_CONTAINER_NAME=$runnerContainerName"
    Write-Host 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS'
}
catch {
    $failure = $_

    if ($transcriptStarted) {
        Write-Host "CG01_EXECUTION_ERROR=$($_.ToString())"
    }
}
finally {
    if ($locationPushed) {
        foreach ($name in $envNames) {
            try {
                Restore-ProcessEnv $name $envStates[$name]
            }
            catch {
                $cleanupFailures += "Environment restoration failed for ${name}: $($_.ToString())"
            }
        }

        if (@(
            $cleanupFailures |
                Where-Object { $_ -like 'Environment restoration failed*' }
        ).Count -eq 0) {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=PASS'
        }
        else {
            Write-Host 'CG01_WRAPPER_ENV_RESTORATION=FAIL'
        }

        try {
            Pop-Location
        }
        catch {
            $cleanupFailures += "Pop-Location failed: $($_.ToString())"
        }
    }

    if ($worktreeOwned) {
        try {
            Remove-CG01OwnedWorktree $root $worktree $worktreePathWasAbsent
            Write-Host 'CG01_WORKTREE_CLEANUP=PASS'
        }
        catch {
            $cleanupFailures += "Worktree cleanup failed: $($_.ToString())"

            if ($transcriptStarted) {
                Write-Host "WORKTREE_CLEANUP_ERROR=$($_.ToString())"
            }
        }
    }

    if ($cleanupFailures.Count -gt 0) {
        $cleanupText = $cleanupFailures -join ' | '

        if ($failure) {
            $failure = "$failure; cleanup failures: $cleanupText"
        }
        else {
            $failure = "Cleanup failures: $cleanupText"
        }
    }

    if ($transcriptStarted) {
        Write-Host "UTC_END=$([DateTime]::UtcNow.ToString('o'))"

        try {
            Stop-Transcript | Out-Null
        }
        catch {
            if ($failure) {
                $failure = "$failure; Stop-Transcript failed: $($_.ToString())"
            }
            else {
                $failure = "Stop-Transcript failed: $($_.ToString())"
            }
        }
    }
}

# If transcript initialization failed, preserve the reserved-but-uninvoked
# classification. Never reuse this Run ID.
if (-not $transcriptStarted -or -not (Test-Path -LiteralPath $RawTranscript)) {
    $initializationMetadata = @(
        "RUN_ID=$RunId",
        "RUN_ID_STATE=$runIdState",
        "SCENARIO_ATTEMPT_STARTED=$([string]$scenarioAttemptStarted)",
        "EXECUTABLE_SOURCE_SHA=$SourceSha",
        'VALIDATION=NOT_RUN',
        "INITIALIZATION_FAILURE=$failure",
        "CLEANUP_FAILURES=$($cleanupFailures -join ' | ')",
        'CLASSIFICATION=RESERVED_BUT_UNINVOKED'
    )

    try {
        Set-Content -LiteralPath $MetadataFile `
            -Value $initializationMetadata `
            -Encoding utf8 `
            -ErrorAction Stop
    }
    catch {
        Write-Host "Could not persist initialization metadata: $($_.ToString())"
    }

    throw "Run ID $RunId was reserved but transcript initialization failed. Scenario runner was not invoked; do not reuse this ID. $failure"
}

$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript

function Get-ExactlyOneLine {
    param([string]$Prefix)
    $matches = @($lines | Where-Object { $_ -match ("^" + [regex]::Escape($Prefix)) })
    if ($matches.Count -ne 1) { throw "Expected exactly one '$Prefix' marker; found $($matches.Count)." }
    return [string]$matches[0]
}

function Assert-RoleObservation {
    param([string]$Prefix, [string]$ExpectedRole)
    $line = Get-ExactlyOneLine $Prefix
    $jsonText = $line.Substring($Prefix.Length)
    $observation = @($jsonText | ConvertFrom-Json)
    if ($observation.Count -ne 3) { throw "$Prefix must contain session_user, current_user, and server version." }
    if ($observation[0] -ne $ExpectedRole -or $observation[1] -ne $ExpectedRole) {
        throw "$Prefix expected both identities to be '$ExpectedRole'; observed '$($observation[0])'/'$($observation[1])'."
    }
    if ([string]$observation[2] -notmatch 'PostgreSQL') { throw "$Prefix lacks a PostgreSQL server version." }
    return $line
}

function Assert-ManifestGuid {
    param([object]$Value, [string]$Field)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse([string]$Value, [ref]$parsed)) {
        throw "Manifest identity '$Field' is not a valid GUID."
    }
}

$validationFailure = $null
$manifest = $null
$containerName = $null
try {
    if ($failure) { throw "Execution wrapper failed: $failure" }
    if ($runnerExitCode -ne 0) { throw "Runner exit code was not zero: $runnerExitCode" }

    $null = Assert-RoleObservation 'MIGRATION_DATABASE_ROLE_OBSERVATION=' 'watch_migrator'
    $null = Assert-RoleObservation 'TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test'
    $null = Assert-RoleObservation 'APP_TEST_DATABASE_ROLE_OBSERVATION=' 'watch_test_app'
    $null = Assert-RoleObservation 'APPLICATION_SESSION_ROLE_OBSERVATION=' 'watch_test_app'

    foreach ($prefix in @('ALEMBIC_HEAD=', 'ALEMBIC_CURRENT=')) {
        $line = Get-ExactlyOneLine $prefix
        if ($line.Substring($prefix.Length) -ne '0020_rw4_task_identity') {
            throw "$prefix did not equal 0020_rw4_task_identity."
        }
    }

    $manifestLine = Get-ExactlyOneLine 'R8_IDENTITY_MANIFEST='
    $manifestJson = $manifestLine.Substring('R8_IDENTITY_MANIFEST='.Length)
    $manifest = $manifestJson | ConvertFrom-Json
    if ($manifest.scenario -cne 'CG-01') { throw 'Manifest scenario must be CG-01.' }

    $identityFields = @(
        'team_id', 'team_policy_id', 'preexisting_thread_id', 'source_task_id',
        'signal_id', 'operator_request_idempotency_key', 'operator_task_id',
        'hypothesis_id', 'evidence_link_id', 'outcome_id'
    )
    foreach ($field in $identityFields) {
        if (-not $manifest.identities.$field) { throw "Manifest identity '$field' is missing." }
        Assert-ManifestGuid $manifest.identities.$field $field
    }
    $expectedSnapshotRef = "snap://sha256/$ExpectedSnapshotHash"
    $expectedCanonicalSnapshotHash = "sha256:$ExpectedSnapshotHash"
    if ($manifest.identities.snapshot_ref -cne $expectedSnapshotRef) {
        throw 'Manifest snapshot_ref does not match the packet-pinned fixture hash.'
    }
    if ($manifest.identities.snapshot_hash -cne $expectedCanonicalSnapshotHash) {
        throw 'Manifest snapshot_hash does not match the packet-pinned fixture hash.'
    }

    foreach ($field in @('request_event_ids', 'commit_event_ids', 'completion_event_ids', 'durable_outcome_ids')) {
        $values = @($manifest.identities.$field)
        if ($values.Count -ne 1) { throw "Manifest identities.$field must contain exactly one ID." }
        Assert-ManifestGuid $values[0] "identities.$field"
    }
    if ($manifest.identities.outcome_id -cne $manifest.identities.durable_outcome_ids[0]) {
        throw 'Manifest outcome_id does not match its durable outcome identity.'
    }

    $obs = $manifest.observations
    $requiredObservationFields = @(
        'first_result_status',
        'first_result_committed_count'
    )
    foreach ($field in $requiredObservationFields) {
        if ($obs.PSObject.Properties.Name -notcontains $field) {
            throw "Manifest observation '$field' is missing."
        }
    }
    if ([string]$obs.first_result_status -cne 'done') {
        throw 'Manifest first_result_status must equal done.'
    }
    if ([int]$obs.first_result_committed_count -ne 2) {
        throw 'Manifest committed count must equal 2.'
    }
    # rejected_count == 0 and attempt_count == 1 are asserted by the pinned
    # test itself; its current JSON manifest does not emit those two fields.
    if ($obs.replay -ne $true) { throw 'Manifest must record replay=true.' }
    if ($obs.replay_task_id -cne $manifest.identities.operator_task_id) { throw 'Replay Task identity differs from first result.' }
    if ($obs.replay_outcome_id -cne $manifest.identities.outcome_id) { throw 'Replay Outcome identity differs from first result.' }
    foreach ($field in @('request_event_count', 'commit_event_count', 'completion_event_count', 'evidence_link_count')) {
        if ([int]$obs.$field -ne 1) { throw "Manifest observation '$field' must equal 1." }
    }
    if ([int]$obs.confidence_change_count -ne 0) { throw 'Manifest confidence_change_count must equal zero.' }
    foreach ($field in @('team_experience_before', 'team_experience_after_commit', 'team_experience_after_replay')) {
        if ([int]$obs.$field -ne 0) { throw "Manifest observation '$field' must equal zero." }
    }

    foreach ($marker in @(
        'Disposable PostgreSQL verification completed successfully.',
        'All tracked database and role-bootstrap environment variables restored exactly.',
        'Verified disposable container and all attached anonymous volumes are removed.'
    )) {
        if (@($lines | Where-Object { $_ -ceq $marker }).Count -ne 1) {
            throw "Required runner completion marker missing or duplicated: $marker"
        }
    }

    $wrapperEnvMarker = Get-ExactlyOneLine 'CG01_WRAPPER_ENV_RESTORATION='
    if ($wrapperEnvMarker -cne 'CG01_WRAPPER_ENV_RESTORATION=PASS') {
        throw 'Wrapper process-environment restoration was not verified.'
    }
    $sourceMarker = Get-ExactlyOneLine 'DETACHED_SOURCE_SHA_ASSERTION='
    if ($sourceMarker -cne 'DETACHED_SOURCE_SHA_ASSERTION=PASS') {
        throw 'Detached source SHA assertion did not pass.'
    }
    $worktreeMarker = Get-ExactlyOneLine 'CG01_WORKTREE_CLEANUP='
    if ($worktreeMarker -cne 'CG01_WORKTREE_CLEANUP=PASS') {
        throw 'Temporary worktree cleanup did not pass.'
    }

    $containerLines = @($lines | Where-Object { $_ -match '^Disposable container: ' })
    if ($containerLines.Count -ne 1) { throw "Expected exactly one disposable container identity; found $($containerLines.Count)." }
    $containerName = $containerLines[0].Substring('Disposable container: '.Length).Trim()
    if (-not $containerName) { throw 'Disposable container name is empty.' }
    $containerMarker = Get-ExactlyOneLine 'CG01_RUNNER_CONTAINER_NAME='
    if ($containerMarker.Substring('CG01_RUNNER_CONTAINER_NAME='.Length) -cne $containerName) {
        throw 'Structured runner container marker does not match the runner output.'
    }
    $cleanupMarker = Get-ExactlyOneLine 'CG01_RUNNER_CLEANUP_VERIFICATION='
    if ($cleanupMarker -cne 'CG01_RUNNER_CLEANUP_VERIFICATION=PASS') {
        throw 'Wrapper-level container cleanup verification did not pass.'
    }
    $nativeLines = @($lines | Where-Object { $_ -match '^NATIVE_COMMAND_EXIT_CODE=' })
    if ($nativeLines.Count -lt 7) { throw "Expected at least seven native command exit markers; found $($nativeLines.Count)." }
    if (@($nativeLines | Where-Object { $_ -cne 'NATIVE_COMMAND_EXIT_CODE=0' }).Count -gt 0) {
        throw 'At least one native command exit marker was nonzero.'
    }
    if (@($lines | Where-Object { $_ -match '1 passed in ' }).Count -ne 1) {
        throw 'Expected exactly one pytest summary showing 1 passed.'
    }
    $runnerMarker = Get-ExactlyOneLine 'CG01_RUNNER_EXIT_CODE='
    if ($runnerMarker -cne 'CG01_RUNNER_EXIT_CODE=0') { throw "Runner exit marker was not zero: $runnerMarker" }
}
catch {
    $validationFailure = $_
}

# Hash the untouched raw transcript before creating the separate excerpt.
$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$lines = Get-Content -LiteralPath $RawTranscript
$excerptPatterns = @(
    '^(RUN_ID|RUN_ID_STATE|SCENARIO_ATTEMPT_STARTED|EXECUTION_MODE|UTC_START|UTC_END|REPOSITORY_ROOT|ORIGIN|MAIN_HEAD|EXECUTABLE_SOURCE_SHA|POSTGRES_IMAGE|WINDOWS_VERSION|POWERSHELL_VERSION|PYTHON_VERSION|UV_VERSION|DOCKER_CLIENT_VERSION|DOCKER_SERVER_VERSION|PINNED_IMAGE_LOCAL_ID|CHECKED_OUT_SOURCE_SHA|DETACHED_SOURCE_SHA_ASSERTION|CG01_APPLICATION_IDENTITY_OPT_IN|UV_OFFLINE|CG01_RUNNER_EXIT_CODE|CG01_WRAPPER_ENV_RESTORATION|CG01_WORKTREE_CLEANUP|CG01_RUNNER_CONTAINER_NAME|CG01_RUNNER_CLEANUP_VERIFICATION)=',
    '^(MIGRATION_DATABASE_ROLE_OBSERVATION|TEST_DATABASE_ROLE_OBSERVATION|APP_TEST_DATABASE_ROLE_OBSERVATION|APPLICATION_SESSION_ROLE_OBSERVATION|ALEMBIC_HEAD|ALEMBIC_CURRENT|R8_IDENTITY_MANIFEST|NATIVE_COMMAND_EXIT_CODE)=',
    '^Disposable container:',
    '^Running targeted pytest selection:',
    '1 passed in ',
    '^Disposable PostgreSQL verification completed successfully\.$',
    '^All tracked database and role-bootstrap environment variables restored exactly\.$',
    '^Removing disposable container and its anonymous volumes\.\.\.$',
    '^Verified disposable container and all attached anonymous volumes are removed\.$'
)
$excerptLines = @($lines | Where-Object {
    $line = $_
    @($excerptPatterns | Where-Object { $line -match $_ }).Count -gt 0
})
Set-Content -LiteralPath $SanitizedExcerpt -Value $excerptLines -Encoding utf8
$excerptHash = (Get-FileHash -LiteralPath $SanitizedExcerpt -Algorithm SHA256).Hash

$metadata = @(
    "RUN_ID=$RunId",
    "EXECUTABLE_SOURCE_SHA=$SourceSha",
    "RAW_TRANSCRIPT=$RawTranscript",
    "RAW_TRANSCRIPT_SHA256=$rawHash",
    "SANITIZED_EXCERPT=$SanitizedExcerpt",
    "SANITIZED_EXCERPT_SHA256=$excerptHash",
    'REDACTIONS=none; excerpt contains selected verification lines only',
    "RUNNER_EXIT_CODE=$runnerExitCode",
    "VALIDATION=$([string](-not $validationFailure))",
    "VALIDATION_ERROR=$validationFailure"
)
Set-Content -LiteralPath $MetadataFile -Value $metadata -Encoding utf8

Write-Host "RAW_TRANSCRIPT_SHA256=$rawHash"
Write-Host "SANITIZED_EXCERPT_SHA256=$excerptHash"
Write-Host "EVIDENCE_METADATA=$MetadataFile"

if ($validationFailure) {
    throw "CG-01 evidence validation failed. Preserve all artifacts; classify the attempt INCONCLUSIVE/BLOCKED/ABORTED as appropriate. Do not retry. $validationFailure"
}

Write-Host 'CG-01 execution and evidence validation completed. Preserve the evidence directory unchanged.'
