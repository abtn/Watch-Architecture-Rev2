[CmdletBinding()]
param(
    [string]$EvidenceRoot,
    [Parameter(Mandatory = $true)]
    [string]$AuthorizedWrapperBlobSha
)

$ErrorActionPreference = 'Stop'
$RepositoryPath = 'abtn/Watch-Architecture-Rev2'
$ExpectedOriginPath = '/abtn/Watch-Architecture-Rev2'
$SourceSha = '8a48d090d823336e53e3f9d2aacdeb5036622ccd'
$PacketPath = 'docs/development/r8-ready-c01-one-source-scenario-freeze.md'
$PacketBlobSha = 'f1e7c13e653ac3f02eab67411bee899fd0ec2859'
$PreparationPath = 'docs/development/r8-ready-c01-intake-to-operator-update-preparation.md'
$PreparationBlobSha = '13442852c68f1b90c0cd91b3eecba2ffe32bcfa2'
$TestPath = 'tests/test_c01_intake_to_operator_update.py'
$TestBlobSha = '54ed867cc9ef4fd35c4193cbd061269d23645044'
$RunnerPath = 'scripts/test-disposable-postgres.ps1'
$RunnerBlobSha = '041494253fca55a6d11207d04d55d9959a5fc0b3'
$Image = 'pgvector/pgvector@sha256:484e838076e04939d27d3e176e91c86eea96236126023be8d3059761122e579f'
$TestNode = 'tests/test_c01_intake_to_operator_update.py::test_c01_configured_source_intake_then_operator_update'

function Get-GitValue {
    param([string[]]$GitArgs)
    $value = & git @GitArgs
    if ($LASTEXITCODE -ne 0) { throw "Git command failed: git $($GitArgs -join ' ')" }
    return (($value | Out-String).Trim())
}

function Write-EvidenceLine {
    param([string]$Line)
    Add-Content -LiteralPath $RawTranscript -Value $Line -Encoding utf8 -ErrorAction Stop
    Write-Host $Line
}

function Assert-Blob {
    param([string]$Path, [string]$Expected)
    $actual = Get-GitValue @('rev-parse', "HEAD:$Path")
    if ($actual -cne $Expected) { throw "Pinned blob mismatch for $Path. Expected $Expected; observed $actual." }
}

function Test-C01WorktreeRegistered {
    param([string]$RepositoryRoot, [string]$WorktreePath)
    $entries = & git -C $RepositoryRoot worktree list --porcelain
    if ($LASTEXITCODE -ne 0) { throw 'Could not inspect Git worktree registrations.' }
    $target = [IO.Path]::GetFullPath($WorktreePath).TrimEnd([char[]]@('\','/'))
    foreach ($entry in $entries) {
        if ($entry -match '^worktree (.+)
    param([object]$Value, [string]$Field)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse([string]$Value, [ref]$parsed)) {
        throw "Manifest identity '$Field' is missing or is not a GUID."
    }
}

if ($AuthorizedWrapperBlobSha -cnotmatch '^[0-9a-f]{40}$') {
    throw 'AuthorizedWrapperBlobSha must be an exact 40-character lowercase Git blob SHA.'
}
if ($null -eq (Get-Command git -ErrorAction SilentlyContinue) -or
    $null -eq (Get-Command docker -ErrorAction SilentlyContinue) -or
    $null -eq (Get-Command uv -ErrorAction SilentlyContinue) -or
    $null -eq (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Git, Docker, uv, and Python are required.'
}
if (-not $env:TEMP) { throw 'TEMP is not defined.' }

$scriptDirectory = [IO.Path]::GetFullPath($PSScriptRoot)
$root = [IO.Path]::GetFullPath((Join-Path $scriptDirectory '..\..'))
$gitRoot = [IO.Path]::GetFullPath((Get-GitValue @('rev-parse', '--show-toplevel')))
if ($gitRoot.TrimEnd([char[]]@('\','/')) -ine $root.TrimEnd([char[]]@('\','/'))) { throw 'Wrapper is not running from its containing repository root.' }

$origin = Get-GitValue @('remote','get-url','origin')
$uri = $null
if (-not [Uri]::TryCreate($origin,[UriKind]::Absolute,[ref]$uri) -or
    $uri.Scheme -cne 'https' -or $uri.Host -cne 'github.com' -or
    $uri.AbsolutePath.TrimEnd('/') -cne $ExpectedOriginPath) {
    throw "Unexpected repository origin: $origin"
}
if ((Get-GitValue @('branch','--show-current')) -cne 'main') { throw 'Run only from main.' }
$head = Get-GitValue @('rev-parse','HEAD')
if (@(& git status --porcelain).Count -ne 0) { throw 'Worktree must be clean.' }
if ((Get-GitValue @('rev-parse', "$SourceSha^{commit}")) -cne $SourceSha) { throw 'Pinned C-01 source commit is unavailable.' }
& git merge-base --is-ancestor $SourceSha HEAD
if ($LASTEXITCODE -ne 0) { throw 'Pinned C-01 source is not an ancestor of current main.' }
Assert-Blob $PacketPath $PacketBlobSha
Assert-Blob $PreparationPath $PreparationBlobSha
Assert-Blob $TestPath $TestBlobSha
Assert-Blob $RunnerPath $RunnerBlobSha
$wrapperBlob = Get-GitValue @('rev-parse', "HEAD:scripts/verification/C-01-one-source-evidence-on-demand.ps1")
if ($wrapperBlob -cne $AuthorizedWrapperBlobSha) { throw "Wrapper blob is not authorized. Expected $AuthorizedWrapperBlobSha; observed $wrapperBlob." }

$remote = @(& git ls-remote --exit-code origin refs/heads/main)
$remoteExit = $LASTEXITCODE
if ($remoteExit -ne 0 -or $remote.Count -ne 1 -or $remote[0] -cnotmatch '^([0-9a-f]{40})\trefs/heads/main$' -or $Matches[1] -cne $head) {
    throw 'Live origin/main does not exactly match the clean local main HEAD. Sync and review before continuing.'
}
$dockerInfo = & docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker daemon is unavailable.' }
$imageInfo = & docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageInfo) { throw 'Pinned PostgreSQL image must already exist locally; this wrapper will not pull it.' }

if ([string]::IsNullOrWhiteSpace($EvidenceRoot)) {
    $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
    if ([string]::IsNullOrWhiteSpace($localAppData)) { throw 'LocalApplicationData is unavailable; supply -EvidenceRoot.' }
    $EvidenceRoot = Join-Path $localAppData 'Watch-Project\Evidence\C-01'
}
$EvidenceRoot = [IO.Path]::GetFullPath($EvidenceRoot)
New-Item -ItemType Directory -Path $EvidenceRoot -Force -ErrorAction Stop | Out-Null
$probe = Join-Path $EvidenceRoot ('.c01-probe-' + [Guid]::NewGuid().ToString('N'))
try { New-Item -ItemType File -Path $probe -ErrorAction Stop | Out-Null }
finally { if (Test-Path -LiteralPath $probe) { Remove-Item -LiteralPath $probe -Force -ErrorAction Stop } }

# Preflight the exact detached source and remove it before formal Run ID allocation.
$token = [Guid]::NewGuid().ToString('N')
$worktree = Join-Path $env:TEMP "watch-c01-preflight-$token"
if (Test-Path -LiteralPath $worktree) { throw 'Generated worktree path already exists.' }
$worktreeOwned = $false
try {
    & git worktree add --detach $worktree $SourceSha
    $addExit = $LASTEXITCODE
    $registered = Test-C01WorktreeRegistered $root $worktree
    $exists = Test-Path -LiteralPath $worktree
    $worktreeOwned = $registered -or $exists
    if ($addExit -ne 0 -or -not $registered -or -not $exists) { throw 'Could not create the exact detached C-01 source worktree.' }
    if ((Get-GitValue @('-C',$worktree,'rev-parse','HEAD')) -cne $SourceSha) { throw 'Detached worktree HEAD mismatch.' }
}
catch {
    $preflightError = $_
    if ($worktreeOwned) {
        & git worktree remove --force $worktree
        if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $worktree)) { throw "$preflightError; preflight worktree cleanup failed." }
    }
    throw "Preflight failed before Run ID allocation: $preflightError"
}
& git worktree remove --force $worktree
if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $worktree)) { throw 'Preflight worktree cleanup failed; no Run ID allocated.' }

# Recheck remote freshness immediately before allocating a unique, one-use Run ID.
$remote = @(& git ls-remote --exit-code origin refs/heads/main)
$remoteExit = $LASTEXITCODE
if ($remoteExit -ne 0 -or $remote.Count -ne 1 -or $remote[0] -cnotmatch '^([0-9a-f]{40})\trefs/heads/main$' -or $Matches[1] -cne $head) {
    throw 'Live origin/main changed during preflight. No Run ID allocated.'
}

$runId = 'R8IT-C01-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$evidenceDir = Join-Path $EvidenceRoot $runId
if (Test-Path -LiteralPath $evidenceDir) { throw "Run ID collision: $runId. Do not reuse." }
New-Item -ItemType Directory -Path $evidenceDir -ErrorAction Stop | Out-Null
$RawTranscript = Join-Path $evidenceDir "$runId-raw-transcript.txt"
$excerptPath = Join-Path $evidenceDir "$runId-sanitized-excerpt.txt"
$metadataPath = Join-Path $evidenceDir "$runId-metadata.txt"
New-Item -ItemType File -Path $RawTranscript -ErrorAction Stop | Out-Null
$runConsumed = $false
$runWorktree = Join-Path $env:TEMP "watch-c01-run-$token"
$runWorktreeOwned = $false
$runnerExitCode = $null
$failure = $null
$containerName = $null
$started = [DateTime]::UtcNow.ToString('o')

try {
    Write-EvidenceLine "RUN_ID=$runId"
    Write-EvidenceLine 'RUN_ID_STATE=RESERVED_NOT_INVOKED'
    Write-EvidenceLine "UTC_START=$started"
    Write-EvidenceLine "REPOSITORY=$RepositoryPath"
    Write-EvidenceLine "MAIN_HEAD=$head"
    Write-EvidenceLine "EXECUTABLE_SOURCE_SHA=$SourceSha"
    Write-EvidenceLine "PACKET_BLOB_SHA=$PacketBlobSha"
    Write-EvidenceLine "PREPARATION_BLOB_SHA=$PreparationBlobSha"
    Write-EvidenceLine "TEST_BLOB_SHA=$TestBlobSha"
    Write-EvidenceLine "RUNNER_BLOB_SHA=$RunnerBlobSha"
    Write-EvidenceLine "WRAPPER_BLOB_SHA=$wrapperBlob"
    Write-EvidenceLine "POSTGRES_IMAGE=$Image"
    Write-EvidenceLine "TEST_NODE=$TestNode"
    Write-EvidenceLine "POWERSHELL_VERSION=$($PSVersionTable.PSVersion)"
    Write-EvidenceLine "PYTHON_VERSION=$((& python --version 2>&1 | Out-String).Trim())"
    Write-EvidenceLine "UV_VERSION=$((& uv --version 2>&1 | Out-String).Trim())"
    Write-EvidenceLine "DOCKER_SERVER_VERSION=$dockerInfo"
    Write-EvidenceLine "PINNED_IMAGE_LOCAL_ID=$imageInfo"
    Write-EvidenceLine 'SCENARIO_ATTEMPT_STARTED=NO'
    Write-EvidenceLine 'EVIDENCE_CAPTURE_MODE=PIPELINE_TO_RAW_TRANSCRIPT'
    $savedUvOffline = [Environment]::GetEnvironmentVariables('Process').Contains('UV_OFFLINE')
    $savedUvValue = $env:UV_OFFLINE
    $env:UV_OFFLINE = '1'
    try {
        & git worktree add --detach $runWorktree $SourceSha
        $runWorktreeAddExit = $LASTEXITCODE
        $runWorktreeRegistered = Test-C01WorktreeRegistered $root $runWorktree
        $runWorktreeExists = Test-Path -LiteralPath $runWorktree
        $runWorktreeOwned = $runWorktreeRegistered -or $runWorktreeExists
        if ($runWorktreeAddExit -ne 0 -or -not $runWorktreeRegistered -or -not $runWorktreeExists) { throw 'Could not create the execution worktree at the pinned C-01 source.' }
        if ((Get-GitValue @('-C',$runWorktree,'rev-parse','HEAD')) -cne $SourceSha) { throw 'Execution worktree HEAD does not match the pinned C-01 source.' }
        Push-Location $runWorktree
        Write-EvidenceLine "RUNNER_COMMAND=.& $RunnerPath -Image $Image -PytestArgs $TestNode -s"
        Write-EvidenceLine 'Invoking the pinned disposable PostgreSQL runner once; no retry will be attempted.'
        Write-EvidenceLine 'RUN_ID_STATE=CONSUMED_RUNNER_INVOKED'
        Write-EvidenceLine 'SCENARIO_ATTEMPT_STARTED=YES'
        $runConsumed = $true
        & .\scripts\test-disposable-postgres.ps1 -Image $Image -PytestArgs @($TestNode,'-s') *>&1 |
            ForEach-Object { Write-EvidenceLine ([string]$_) }
        $runnerExitCode = $LASTEXITCODE
        Write-EvidenceLine "C01_RUNNER_EXIT_CODE=$runnerExitCode"
        if ($runnerExitCode -ne 0) { throw "Disposable runner returned exit code $runnerExitCode." }
    }
    finally {
        $environmentRestoreFailure = $null
        try {
            if ((Get-Location).Path -eq $runWorktree) { Pop-Location }
            if ($savedUvOffline) { Set-Item Env:UV_OFFLINE -Value $savedUvValue }
            else { Remove-Item Env:UV_OFFLINE -ErrorAction SilentlyContinue }
            $restored = [Environment]::GetEnvironmentVariables('Process')
            if ($restored.Contains('UV_OFFLINE') -ne $savedUvOffline -or
                ($savedUvOffline -and [string]$restored['UV_OFFLINE'] -cne $savedUvValue)) {
                throw 'UV_OFFLINE process environment was not restored exactly.'
            }
            Write-EvidenceLine 'C01_WRAPPER_ENV_RESTORATION=PASS'
        }
        catch { $environmentRestoreFailure = $_.ToString() }
        $worktreeCleanupFailure = $null
        if ($runWorktreeOwned) {
            try {
                if ((Get-Location).Path -eq $runWorktree) { Pop-Location }
                & git worktree remove --force $runWorktree
                if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $runWorktree)) { throw 'Execution worktree cleanup failed.' }
                if (Test-C01WorktreeRegistered $root $runWorktree) { throw 'Execution worktree remains registered.' }
                Write-EvidenceLine 'C01_WORKTREE_CLEANUP=PASS'
            }
            catch { $worktreeCleanupFailure = $_.ToString() }
        }
        if ($environmentRestoreFailure -or $worktreeCleanupFailure) {
            throw "Cleanup failure(s): environment=$environmentRestoreFailure; worktree=$worktreeCleanupFailure"
        }
    }

    $containerLines = @(Get-Content -LiteralPath $RawTranscript | Where-Object { $_ -match '^Disposable container: ' })
    if ($containerLines.Count -ne 1) { throw "Expected one runner container identity; found $($containerLines.Count)." }
    $containerName = $containerLines[0].Substring('Disposable container: '.Length).Trim()
    $remaining = @(& docker container ls -a --format '{{.Names}}')
    if ($LASTEXITCODE -ne 0 -or @($remaining | Where-Object { $_.Trim() -ceq $containerName }).Count -ne 0) {
        throw "Runner container remains or absence cannot be verified: $containerName"
    }
    Write-EvidenceLine "C01_RUNNER_CONTAINER_NAME=$containerName"
    Write-EvidenceLine 'C01_RUNNER_CLEANUP_VERIFICATION=PASS'
}
catch {
    $failure = $_.ToString()
    Write-EvidenceLine "C01_WRAPPER_ERROR=$failure"
}

Write-EvidenceLine "UTC_END=$([DateTime]::UtcNow.ToString('o'))"
if (-not $runConsumed) {
    $failure = "Runner was not invoked; Run ID is reserved and must not be reused. $failure"
}

$lines = @(Get-Content -LiteralPath $RawTranscript)
$validationFailure = $null
$manifest = $null
try {
    if ($failure) { throw $failure }
    if ($runnerExitCode -ne 0) { throw "Runner exit code was not zero: $runnerExitCode" }
    foreach ($prefix in @('MIGRATION_DATABASE_ROLE_OBSERVATION=','TEST_DATABASE_ROLE_OBSERVATION=','APP_TEST_DATABASE_ROLE_OBSERVATION=')) {
        $matches = @($lines | Where-Object { $_.StartsWith($prefix,[StringComparison]::Ordinal) })
        if ($matches.Count -ne 1) { throw "Expected exactly one $prefix observation; found $($matches.Count)." }
        $observation = $matches[0].Substring($prefix.Length) | ConvertFrom-Json
        $expectedRole = switch ($prefix) { 'MIGRATION_DATABASE_ROLE_OBSERVATION=' { 'watch_migrator' } 'TEST_DATABASE_ROLE_OBSERVATION=' { 'watch_test' } 'APP_TEST_DATABASE_ROLE_OBSERVATION=' { 'watch_test_app' } }
        if ($observation.Count -ne 3 -or [string]$observation[0] -cne $expectedRole -or [string]$observation[1] -cne $expectedRole -or [string]$observation[2] -notmatch 'PostgreSQL') { throw "$prefix observation is malformed or has the wrong role." }
    }
    foreach ($prefix in @('ALEMBIC_HEAD=','ALEMBIC_CURRENT=')) {
        $revisionLines = @($lines | Where-Object { $_.StartsWith($prefix,[StringComparison]::Ordinal) })
        if ($revisionLines.Count -ne 1 -or $revisionLines[0].Substring($prefix.Length) -cne '0020_rw4_task_identity') { throw "$prefix does not match the expected single Alembic head." }
    }
    if (@($lines | Where-Object { $_ -match '^1 passed in ' }).Count -ne 1) { throw 'Expected exactly one successful targeted pytest summary.' }
    $manifestLines = @($lines | Where-Object { $_.StartsWith('R8_IDENTITY_MANIFEST=',[StringComparison]::Ordinal) })
    if ($manifestLines.Count -ne 1) { throw "Expected exactly one R8_IDENTITY_MANIFEST line in raw transcript; found $($manifestLines.Count)." }
    $manifest = $manifestLines[0].Substring('R8_IDENTITY_MANIFEST='.Length) | ConvertFrom-Json
    if ($manifest.scenario -cne 'C-01') { throw 'Manifest scenario is not C-01.' }
    foreach ($field in @('team_id','team_policy_id','objective_id','strategy_task_id','strategy_event_id','plan_task_id','plan_id','plan_event_id','plan_action_id','source_task_id','evaluation_task_id','preexisting_thread_id','signal_id','operator_request_idempotency_key','operator_task_id','hypothesis_id','evidence_link_id','operator_outcome_id','source_outcome_id')) {
        Assert-ManifestGuid $manifest.identities.$field $field
    }
    if ($manifest.identities.snapshot_ref -cnotmatch '^snap://sha256/[0-9a-f]{64}$' -or
        $manifest.identities.snapshot_hash -cnotmatch '^sha256:[0-9a-f]{64}$') { throw 'Snapshot reference/hash is malformed.' }
    if ($manifest.identities.configured_origin_url -notmatch '^https://news\.example\.test/feed/[0-9a-f-]{36}$') { throw 'Configured origin is outside the frozen synthetic source fixture.' }
    $obs = $manifest.observations
    foreach ($field in @('strategy_terminal_status','plan_terminal_status','source_task_status','operator_task_status')) {
        if ($obs.$field -cne 'done') { throw "Manifest $field must be done." }
    }
    if ([int]$obs.fake_fetcher_request_count -ne 1 -or
        @($obs.fake_fetcher_request_origins).Count -ne 1 -or
        $obs.fake_fetcher_request_origins[0] -cne $manifest.identities.configured_origin_url -or
        @($obs.fake_fetcher_request_source_types).Count -ne 1 -or
        $obs.fake_fetcher_request_source_types[0] -cne 'rss') { throw 'Manifest fake-fetcher observations do not match the one-source contract.' }
    foreach ($field in @('intake_event_count','source_task_completed_event_count','operator_request_event_count','operator_commit_event_count','operator_completion_event_count','operator_evidence_link_count','operator_outcome_count')) {
        if ([int]$obs.$field -ne 1) { throw "Manifest observation $field must equal one." }
    }
    foreach ($field in @('operator_confidence_change_count','operator_confidence_change_count_after_replay','team_experience_before','team_experience_after_intake','team_experience_after_operator_update','team_experience_after_replay')) {
        if ([int]$obs.$field -ne 0) { throw "Manifest observation $field must equal zero." }
    }
    if ($obs.operator_replay -ne $true -or
        $obs.replay_task_id -cne $manifest.identities.operator_task_id -or
        $obs.replay_outcome_id -cne $manifest.identities.operator_outcome_id) { throw 'Manifest replay identity does not match the first Operator result.' }
    foreach ($marker in @(
        'All tracked database and role-bootstrap environment variables restored exactly.',
        'Verified disposable container and all attached anonymous volumes are removed.',
        'C01_WRAPPER_ENV_RESTORATION=PASS',
        'C01_RUNNER_CLEANUP_VERIFICATION=PASS',
        'C01_WORKTREE_CLEANUP=PASS',
        'C01_RUNNER_EXIT_CODE=0'
    )) {
        if (@($lines | Where-Object { $_ -ceq $marker }).Count -ne 1) { throw "Required evidence marker missing or duplicated: $marker" }
    }
}
catch { $validationFailure = $_.ToString() }

$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$excerptPatterns = @(
    '^(RUN_ID|RUN_ID_STATE|SCENARIO_ATTEMPT_STARTED|UTC_START|UTC_END|REPOSITORY|MAIN_HEAD|EXECUTABLE_SOURCE_SHA|PACKET_BLOB_SHA|PREPARATION_BLOB_SHA|TEST_BLOB_SHA|RUNNER_BLOB_SHA|WRAPPER_BLOB_SHA|POSTGRES_IMAGE|TEST_NODE|POWERSHELL_VERSION|PYTHON_VERSION|UV_VERSION|DOCKER_SERVER_VERSION|PINNED_IMAGE_LOCAL_ID|EVIDENCE_CAPTURE_MODE|C01_RUNNER_EXIT_CODE|C01_WRAPPER_ENV_RESTORATION|C01_RUNNER_CONTAINER_NAME|C01_RUNNER_CLEANUP_VERIFICATION|C01_WORKTREE_CLEANUP)=',
    '^(MIGRATION_DATABASE_ROLE_OBSERVATION|TEST_DATABASE_ROLE_OBSERVATION|APP_TEST_DATABASE_ROLE_OBSERVATION|ALEMBIC_HEAD|ALEMBIC_CURRENT|R8_IDENTITY_MANIFEST)=',
    '^Disposable container:',
    '^Running targeted pytest selection:',
    '1 passed in ',
    '^All tracked database and role-bootstrap environment variables restored exactly\.$',
    '^Verified disposable container and all attached anonymous volumes are removed\.$'
)
$excerpt = @($lines | Where-Object { $line = $_; @($excerptPatterns | Where-Object { $line -match $_ }).Count -gt 0 })
Set-Content -LiteralPath $excerptPath -Value $excerpt -Encoding utf8
$excerptHash = (Get-FileHash -LiteralPath $excerptPath -Algorithm SHA256).Hash
$metadata = @(
    "RUN_ID=$runId",
    "EXECUTABLE_SOURCE_SHA=$SourceSha",
    "PACKET_BLOB_SHA=$PacketBlobSha",
    "PREPARATION_BLOB_SHA=$PreparationBlobSha",
    "TEST_BLOB_SHA=$TestBlobSha",
    "RUNNER_BLOB_SHA=$RunnerBlobSha",
    "WRAPPER_BLOB_SHA=$wrapperBlob",
    "RAW_TRANSCRIPT=$RawTranscript",
    "RAW_TRANSCRIPT_SHA256=$rawHash",
    "SANITIZED_EXCERPT=$excerptPath",
    "SANITIZED_EXCERPT_SHA256=$excerptHash",
    "RUNNER_EXIT_CODE=$runnerExitCode",
    "VALIDATION=$([string]($null -eq $validationFailure))",
    "VALIDATION_ERROR=$validationFailure"
)
Set-Content -LiteralPath $metadataPath -Value $metadata -Encoding utf8
Write-Host "RAW_TRANSCRIPT_SHA256=$rawHash"
Write-Host "SANITIZED_EXCERPT_SHA256=$excerptHash"
Write-Host "EVIDENCE_METADATA=$metadataPath"
if ($validationFailure) { throw "C-01 evidence validation failed. Preserve artifacts; do not retry this Run ID. $validationFailure" }
Write-Host 'C-01 execution and evidence validation completed. Preserve the evidence directory unchanged.'
) {
            $candidate = [IO.Path]::GetFullPath($Matches[1]).TrimEnd([char[]]@('\','/'))
            if ($candidate -ieq $target) { return $true }
        }
    }
    return $false
}

function Assert-ManifestGuid {
    param([object]$Value, [string]$Field)
    $parsed = [Guid]::Empty
    if (-not [Guid]::TryParse([string]$Value, [ref]$parsed)) {
        throw "Manifest identity '$Field' is missing or is not a GUID."
    }
}

if ($AuthorizedWrapperBlobSha -cnotmatch '^[0-9a-f]{40}$') {
    throw 'AuthorizedWrapperBlobSha must be an exact 40-character lowercase Git blob SHA.'
}
if ($null -eq (Get-Command git -ErrorAction SilentlyContinue) -or
    $null -eq (Get-Command docker -ErrorAction SilentlyContinue) -or
    $null -eq (Get-Command uv -ErrorAction SilentlyContinue) -or
    $null -eq (Get-Command python -ErrorAction SilentlyContinue)) {
    throw 'Git, Docker, uv, and Python are required.'
}
if (-not $env:TEMP) { throw 'TEMP is not defined.' }

$scriptDirectory = [IO.Path]::GetFullPath($PSScriptRoot)
$root = [IO.Path]::GetFullPath((Join-Path $scriptDirectory '..\..'))
$gitRoot = [IO.Path]::GetFullPath((Get-GitValue @('rev-parse', '--show-toplevel')))
if ($gitRoot.TrimEnd([char[]]@('\','/')) -ine $root.TrimEnd([char[]]@('\','/'))) { throw 'Wrapper is not running from its containing repository root.' }

$origin = Get-GitValue @('remote','get-url','origin')
$uri = $null
if (-not [Uri]::TryCreate($origin,[UriKind]::Absolute,[ref]$uri) -or
    $uri.Scheme -cne 'https' -or $uri.Host -cne 'github.com' -or
    $uri.AbsolutePath.TrimEnd('/') -cne $ExpectedOriginPath) {
    throw "Unexpected repository origin: $origin"
}
if ((Get-GitValue @('branch','--show-current')) -cne 'main') { throw 'Run only from main.' }
$head = Get-GitValue @('rev-parse','HEAD')
if (@(& git status --porcelain).Count -ne 0) { throw 'Worktree must be clean.' }
if ((Get-GitValue @('rev-parse', "$SourceSha^{commit}")) -cne $SourceSha) { throw 'Pinned C-01 source commit is unavailable.' }
& git merge-base --is-ancestor $SourceSha HEAD
if ($LASTEXITCODE -ne 0) { throw 'Pinned C-01 source is not an ancestor of current main.' }
Assert-Blob $PacketPath $PacketBlobSha
Assert-Blob $PreparationPath $PreparationBlobSha
Assert-Blob $TestPath $TestBlobSha
Assert-Blob $RunnerPath $RunnerBlobSha
$wrapperBlob = Get-GitValue @('rev-parse', "HEAD:scripts/verification/C-01-one-source-evidence-on-demand.ps1")
if ($wrapperBlob -cne $AuthorizedWrapperBlobSha) { throw "Wrapper blob is not authorized. Expected $AuthorizedWrapperBlobSha; observed $wrapperBlob." }

$remote = @(& git ls-remote --exit-code origin refs/heads/main)
$remoteExit = $LASTEXITCODE
if ($remoteExit -ne 0 -or $remote.Count -ne 1 -or $remote[0] -cnotmatch '^([0-9a-f]{40})\trefs/heads/main$' -or $Matches[1] -cne $head) {
    throw 'Live origin/main does not exactly match the clean local main HEAD. Sync and review before continuing.'
}
$dockerInfo = & docker info --format '{{.ServerVersion}}'
if ($LASTEXITCODE -ne 0) { throw 'Docker daemon is unavailable.' }
$imageInfo = & docker image inspect $Image --format '{{.Id}}'
if ($LASTEXITCODE -ne 0 -or -not $imageInfo) { throw 'Pinned PostgreSQL image must already exist locally; this wrapper will not pull it.' }

if ([string]::IsNullOrWhiteSpace($EvidenceRoot)) {
    $localAppData = [Environment]::GetFolderPath('LocalApplicationData')
    if ([string]::IsNullOrWhiteSpace($localAppData)) { throw 'LocalApplicationData is unavailable; supply -EvidenceRoot.' }
    $EvidenceRoot = Join-Path $localAppData 'Watch-Project\Evidence\C-01'
}
$EvidenceRoot = [IO.Path]::GetFullPath($EvidenceRoot)
New-Item -ItemType Directory -Path $EvidenceRoot -Force -ErrorAction Stop | Out-Null
$probe = Join-Path $EvidenceRoot ('.c01-probe-' + [Guid]::NewGuid().ToString('N'))
try { New-Item -ItemType File -Path $probe -ErrorAction Stop | Out-Null }
finally { if (Test-Path -LiteralPath $probe) { Remove-Item -LiteralPath $probe -Force -ErrorAction Stop } }

# Preflight the exact detached source and remove it before formal Run ID allocation.
$token = [Guid]::NewGuid().ToString('N')
$worktree = Join-Path $env:TEMP "watch-c01-preflight-$token"
if (Test-Path -LiteralPath $worktree) { throw 'Generated worktree path already exists.' }
$worktreeOwned = $false
try {
    & git worktree add --detach $worktree $SourceSha
    $addExit = $LASTEXITCODE
    $registered = @(& git worktree list --porcelain | Where-Object { $_ -ceq "worktree $worktree" }).Count -eq 1
    $exists = Test-Path -LiteralPath $worktree
    $worktreeOwned = $registered -or $exists
    if ($addExit -ne 0 -or -not $registered -or -not $exists) { throw 'Could not create the exact detached C-01 source worktree.' }
    if ((Get-GitValue @('-C',$worktree,'rev-parse','HEAD')) -cne $SourceSha) { throw 'Detached worktree HEAD mismatch.' }
}
catch {
    $preflightError = $_
    if ($worktreeOwned) {
        & git worktree remove --force $worktree
        if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $worktree)) { throw "$preflightError; preflight worktree cleanup failed." }
    }
    throw "Preflight failed before Run ID allocation: $preflightError"
}
& git worktree remove --force $worktree
if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $worktree)) { throw 'Preflight worktree cleanup failed; no Run ID allocated.' }

# Recheck remote freshness immediately before allocating a unique, one-use Run ID.
$remote = @(& git ls-remote --exit-code origin refs/heads/main)
$remoteExit = $LASTEXITCODE
if ($remoteExit -ne 0 -or $remote.Count -ne 1 -or $remote[0] -cnotmatch '^([0-9a-f]{40})\trefs/heads/main$' -or $Matches[1] -cne $head) {
    throw 'Live origin/main changed during preflight. No Run ID allocated.'
}

$runId = 'R8IT-C01-' + [DateTime]::UtcNow.ToString('yyyyMMddTHHmmssZ') + '-' + [Guid]::NewGuid().ToString('N').Substring(0,8)
$evidenceDir = Join-Path $EvidenceRoot $runId
if (Test-Path -LiteralPath $evidenceDir) { throw "Run ID collision: $runId. Do not reuse." }
New-Item -ItemType Directory -Path $evidenceDir -ErrorAction Stop | Out-Null
$RawTranscript = Join-Path $evidenceDir "$runId-raw-transcript.txt"
$excerptPath = Join-Path $evidenceDir "$runId-sanitized-excerpt.txt"
$metadataPath = Join-Path $evidenceDir "$runId-metadata.txt"
New-Item -ItemType File -Path $RawTranscript -ErrorAction Stop | Out-Null
$runConsumed = $false
$runWorktree = Join-Path $env:TEMP "watch-c01-run-$token"
$runWorktreeOwned = $false
$runnerExitCode = $null
$failure = $null
$containerName = $null
$started = [DateTime]::UtcNow.ToString('o')

try {
    Write-EvidenceLine "RUN_ID=$runId"
    Write-EvidenceLine 'RUN_ID_STATE=RESERVED_NOT_INVOKED'
    Write-EvidenceLine "UTC_START=$started"
    Write-EvidenceLine "REPOSITORY=$RepositoryPath"
    Write-EvidenceLine "MAIN_HEAD=$head"
    Write-EvidenceLine "EXECUTABLE_SOURCE_SHA=$SourceSha"
    Write-EvidenceLine "PACKET_BLOB_SHA=$PacketBlobSha"
    Write-EvidenceLine "PREPARATION_BLOB_SHA=$PreparationBlobSha"
    Write-EvidenceLine "TEST_BLOB_SHA=$TestBlobSha"
    Write-EvidenceLine "RUNNER_BLOB_SHA=$RunnerBlobSha"
    Write-EvidenceLine "WRAPPER_BLOB_SHA=$wrapperBlob"
    Write-EvidenceLine "POSTGRES_IMAGE=$Image"
    Write-EvidenceLine "TEST_NODE=$TestNode"
    Write-EvidenceLine "POWERSHELL_VERSION=$($PSVersionTable.PSVersion)"
    Write-EvidenceLine "PYTHON_VERSION=$((& python --version 2>&1 | Out-String).Trim())"
    Write-EvidenceLine "UV_VERSION=$((& uv --version 2>&1 | Out-String).Trim())"
    Write-EvidenceLine "DOCKER_SERVER_VERSION=$dockerInfo"
    Write-EvidenceLine "PINNED_IMAGE_LOCAL_ID=$imageInfo"
    Write-EvidenceLine 'SCENARIO_ATTEMPT_STARTED=NO'
    Write-EvidenceLine 'EVIDENCE_CAPTURE_MODE=PIPELINE_TO_RAW_TRANSCRIPT'
    $envNames = @('UV_OFFLINE')
    $savedUvOffline = [Environment]::GetEnvironmentVariables('Process').Contains('UV_OFFLINE')
    $savedUvValue = $env:UV_OFFLINE
    $env:UV_OFFLINE = '1'
    try {
        & git worktree add --detach $runWorktree $SourceSha
        $runWorktreeAddExit = $LASTEXITCODE
        $runWorktreeRegistered = @(& git worktree list --porcelain | Where-Object { $_ -ceq "worktree $runWorktree" }).Count -eq 1
        $runWorktreeExists = Test-Path -LiteralPath $runWorktree
        $runWorktreeOwned = $runWorktreeRegistered -or $runWorktreeExists
        if ($runWorktreeAddExit -ne 0 -or -not $runWorktreeRegistered -or -not $runWorktreeExists) { throw 'Could not create the execution worktree at the pinned C-01 source.' }
        if ((Get-GitValue @('-C',$runWorktree,'rev-parse','HEAD')) -cne $SourceSha) { throw 'Execution worktree HEAD does not match the pinned C-01 source.' }
        Push-Location $runWorktree
        Write-EvidenceLine "RUNNER_COMMAND=.& $RunnerPath -Image $Image -PytestArgs $TestNode -s"
        Write-EvidenceLine 'Invoking the pinned disposable PostgreSQL runner once; no retry will be attempted.'
        $runConsumed = $true
        Write-EvidenceLine 'RUN_ID_STATE=CONSUMED_RUNNER_INVOKED'
        Write-EvidenceLine 'SCENARIO_ATTEMPT_STARTED=YES'
        & .\scripts\test-disposable-postgres.ps1 -Image $Image -PytestArgs @($TestNode,'-s') *>&1 |
            ForEach-Object { Write-EvidenceLine ([string]$_) }
        $runnerExitCode = $LASTEXITCODE
        Write-EvidenceLine "C01_RUNNER_EXIT_CODE=$runnerExitCode"
        if ($runnerExitCode -ne 0) { throw "Disposable runner returned exit code $runnerExitCode." }
    }
    finally {
        $environmentRestoreFailure = $null
        try {
            if ((Get-Location).Path -eq $runWorktree) { Pop-Location }
            if ($savedUvOffline) { Set-Item Env:UV_OFFLINE -Value $savedUvValue }
            else { Remove-Item Env:UV_OFFLINE -ErrorAction SilentlyContinue }
            $restored = [Environment]::GetEnvironmentVariables('Process')
            if ($restored.Contains('UV_OFFLINE') -ne $savedUvOffline -or
                ($savedUvOffline -and [string]$restored['UV_OFFLINE'] -cne $savedUvValue)) {
                throw 'UV_OFFLINE process environment was not restored exactly.'
            }
            Write-EvidenceLine 'C01_WRAPPER_ENV_RESTORATION=PASS'
        }
        catch { $environmentRestoreFailure = $_.ToString() }
        $worktreeCleanupFailure = $null
        if ($runWorktreeOwned) {
            try {
                if ((Get-Location).Path -eq $runWorktree) { Pop-Location }
                & git worktree remove --force $runWorktree
                if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $runWorktree)) { throw 'Execution worktree cleanup failed.' }
                $remainingWorktrees = @(& git worktree list --porcelain | Where-Object { $_ -ceq "worktree $runWorktree" })
                if ($remainingWorktrees.Count -ne 0) { throw 'Execution worktree remains registered.' }
                Write-EvidenceLine 'C01_WORKTREE_CLEANUP=PASS'
            }
            catch { $worktreeCleanupFailure = $_.ToString() }
        }
        if ($environmentRestoreFailure -or $worktreeCleanupFailure) {
            throw "Cleanup failure(s): environment=$environmentRestoreFailure; worktree=$worktreeCleanupFailure"
        }
    }

    $containerLines = @(Get-Content -LiteralPath $RawTranscript | Where-Object { $_ -match '^Disposable container: ' })
    if ($containerLines.Count -ne 1) { throw "Expected one runner container identity; found $($containerLines.Count)." }
    $containerName = $containerLines[0].Substring('Disposable container: '.Length).Trim()
    $remaining = @(& docker container ls -a --format '{{.Names}}')
    if ($LASTEXITCODE -ne 0 -or @($remaining | Where-Object { $_.Trim() -ceq $containerName }).Count -ne 0) {
        throw "Runner container remains or absence cannot be verified: $containerName"
    }
    Write-EvidenceLine "C01_RUNNER_CONTAINER_NAME=$containerName"
    Write-EvidenceLine 'C01_RUNNER_CLEANUP_VERIFICATION=PASS'
}
catch {
    $failure = $_.ToString()
    Write-EvidenceLine "C01_WRAPPER_ERROR=$failure"
}

Write-EvidenceLine "UTC_END=$([DateTime]::UtcNow.ToString('o'))"
if (-not $runConsumed) {
    $failure = "Runner was not invoked; Run ID is reserved and must not be reused. $failure"
}

$lines = @(Get-Content -LiteralPath $RawTranscript)
$validationFailure = $null
$manifest = $null
try {
    if ($failure) { throw $failure }
    if ($runnerExitCode -ne 0) { throw "Runner exit code was not zero: $runnerExitCode" }
    foreach ($prefix in @('MIGRATION_DATABASE_ROLE_OBSERVATION=','TEST_DATABASE_ROLE_OBSERVATION=','APP_TEST_DATABASE_ROLE_OBSERVATION=')) {
        $matches = @($lines | Where-Object { $_.StartsWith($prefix,[StringComparison]::Ordinal) })
        if ($matches.Count -ne 1) { throw "Expected exactly one $prefix observation; found $($matches.Count)." }
        $observation = $matches[0].Substring($prefix.Length) | ConvertFrom-Json
        $expectedRole = switch ($prefix) { 'MIGRATION_DATABASE_ROLE_OBSERVATION=' { 'watch_migrator' } 'TEST_DATABASE_ROLE_OBSERVATION=' { 'watch_test' } 'APP_TEST_DATABASE_ROLE_OBSERVATION=' { 'watch_test_app' } }
        if ($observation.Count -ne 3 -or [string]$observation[0] -cne $expectedRole -or [string]$observation[1] -cne $expectedRole -or [string]$observation[2] -notmatch 'PostgreSQL') { throw "$prefix observation is malformed or has the wrong role." }
    }
    foreach ($prefix in @('ALEMBIC_HEAD=','ALEMBIC_CURRENT=')) {
        $revisionLines = @($lines | Where-Object { $_.StartsWith($prefix,[StringComparison]::Ordinal) })
        if ($revisionLines.Count -ne 1 -or $revisionLines[0].Substring($prefix.Length) -cne '0020_rw4_task_identity') { throw "$prefix does not match the expected single Alembic head." }
    }
    if (@($lines | Where-Object { $_ -match '^1 passed in ' }).Count -ne 1) { throw 'Expected exactly one successful targeted pytest summary.' }
    $manifestLines = @($lines | Where-Object { $_.StartsWith('R8_IDENTITY_MANIFEST=',[StringComparison]::Ordinal) })
    if ($manifestLines.Count -ne 1) { throw "Expected exactly one R8_IDENTITY_MANIFEST line in raw transcript; found $($manifestLines.Count)." }
    $manifest = $manifestLines[0].Substring('R8_IDENTITY_MANIFEST='.Length) | ConvertFrom-Json
    if ($manifest.scenario -cne 'C-01') { throw 'Manifest scenario is not C-01.' }
    foreach ($field in @('team_id','team_policy_id','objective_id','strategy_task_id','strategy_event_id','plan_task_id','plan_id','plan_event_id','plan_action_id','source_task_id','evaluation_task_id','preexisting_thread_id','signal_id','operator_request_idempotency_key','operator_task_id','hypothesis_id','evidence_link_id','operator_outcome_id','source_outcome_id')) {
        Assert-ManifestGuid $manifest.identities.$field $field
    }
    if ($manifest.identities.snapshot_ref -cnotmatch '^snap://sha256/[0-9a-f]{64}$' -or
        $manifest.identities.snapshot_hash -cnotmatch '^sha256:[0-9a-f]{64}$') { throw 'Snapshot reference/hash is malformed.' }
    if ($manifest.identities.configured_origin_url -notmatch '^https://news\.example\.test/feed/[0-9a-f-]{36}$') { throw 'Configured origin is outside the frozen synthetic source fixture.' }
    $obs = $manifest.observations
    foreach ($field in @('strategy_terminal_status','plan_terminal_status','source_task_status','operator_task_status')) {
        if ($obs.$field -cne 'done') { throw "Manifest $field must be done." }
    }
    if ([int]$obs.fake_fetcher_request_count -ne 1 -or
        @($obs.fake_fetcher_request_origins).Count -ne 1 -or
        $obs.fake_fetcher_request_origins[0] -cne $manifest.identities.configured_origin_url -or
        @($obs.fake_fetcher_request_source_types).Count -ne 1 -or
        $obs.fake_fetcher_request_source_types[0] -cne 'rss') { throw 'Manifest fake-fetcher observations do not match the one-source contract.' }
    foreach ($field in @('intake_event_count','source_task_completed_event_count','operator_request_event_count','operator_commit_event_count','operator_completion_event_count','operator_evidence_link_count','operator_outcome_count')) {
        if ([int]$obs.$field -ne 1) { throw "Manifest observation $field must equal one." }
    }
    foreach ($field in @('operator_confidence_change_count','operator_confidence_change_count_after_replay','team_experience_before','team_experience_after_intake','team_experience_after_operator_update','team_experience_after_replay')) {
        if ([int]$obs.$field -ne 0) { throw "Manifest observation $field must equal zero." }
    }
    if ($obs.operator_replay -ne $true -or
        $obs.replay_task_id -cne $manifest.identities.operator_task_id -or
        $obs.replay_outcome_id -cne $manifest.identities.operator_outcome_id) { throw 'Manifest replay identity does not match the first Operator result.' }
    foreach ($marker in @(
        'All tracked database and role-bootstrap environment variables restored exactly.',
        'Verified disposable container and all attached anonymous volumes are removed.',
        'C01_WRAPPER_ENV_RESTORATION=PASS',
        'C01_RUNNER_CLEANUP_VERIFICATION=PASS',
        'C01_WORKTREE_CLEANUP=PASS',
        'C01_RUNNER_EXIT_CODE=0'
    )) {
        if (@($lines | Where-Object { $_ -ceq $marker }).Count -ne 1) { throw "Required evidence marker missing or duplicated: $marker" }
    }
}
catch { $validationFailure = $_.ToString() }

$rawHash = (Get-FileHash -LiteralPath $RawTranscript -Algorithm SHA256).Hash
$excerptPatterns = @(
    '^(RUN_ID|RUN_ID_STATE|SCENARIO_ATTEMPT_STARTED|UTC_START|UTC_END|REPOSITORY|MAIN_HEAD|EXECUTABLE_SOURCE_SHA|PACKET_BLOB_SHA|PREPARATION_BLOB_SHA|TEST_BLOB_SHA|RUNNER_BLOB_SHA|WRAPPER_BLOB_SHA|POSTGRES_IMAGE|TEST_NODE|POWERSHELL_VERSION|PYTHON_VERSION|UV_VERSION|DOCKER_SERVER_VERSION|PINNED_IMAGE_LOCAL_ID|EVIDENCE_CAPTURE_MODE|C01_RUNNER_EXIT_CODE|C01_WRAPPER_ENV_RESTORATION|C01_RUNNER_CONTAINER_NAME|C01_RUNNER_CLEANUP_VERIFICATION|C01_WORKTREE_CLEANUP)=',
    '^(MIGRATION_DATABASE_ROLE_OBSERVATION|TEST_DATABASE_ROLE_OBSERVATION|APP_TEST_DATABASE_ROLE_OBSERVATION|ALEMBIC_HEAD|ALEMBIC_CURRENT|R8_IDENTITY_MANIFEST)=',
    '^Disposable container:',
    '^Running targeted pytest selection:',
    '1 passed in ',
    '^All tracked database and role-bootstrap environment variables restored exactly\.$',
    '^Verified disposable container and all attached anonymous volumes are removed\.$'
)
$excerpt = @($lines | Where-Object { $line = $_; @($excerptPatterns | Where-Object { $line -match $_ }).Count -gt 0 })
Set-Content -LiteralPath $excerptPath -Value $excerpt -Encoding utf8
$excerptHash = (Get-FileHash -LiteralPath $excerptPath -Algorithm SHA256).Hash
$metadata = @(
    "RUN_ID=$runId",
    "EXECUTABLE_SOURCE_SHA=$SourceSha",
    "PACKET_BLOB_SHA=$PacketBlobSha",
    "PREPARATION_BLOB_SHA=$PreparationBlobSha",
    "TEST_BLOB_SHA=$TestBlobSha",
    "RUNNER_BLOB_SHA=$RunnerBlobSha",
    "WRAPPER_BLOB_SHA=$wrapperBlob",
    "RAW_TRANSCRIPT=$RawTranscript",
    "RAW_TRANSCRIPT_SHA256=$rawHash",
    "SANITIZED_EXCERPT=$excerptPath",
    "SANITIZED_EXCERPT_SHA256=$excerptHash",
    "RUNNER_EXIT_CODE=$runnerExitCode",
    "VALIDATION=$([string]($null -eq $validationFailure))",
    "VALIDATION_ERROR=$validationFailure"
)
Set-Content -LiteralPath $metadataPath -Value $metadata -Encoding utf8
Write-Host "RAW_TRANSCRIPT_SHA256=$rawHash"
Write-Host "SANITIZED_EXCERPT_SHA256=$excerptHash"
Write-Host "EVIDENCE_METADATA=$metadataPath"
if ($validationFailure) { throw "C-01 evidence validation failed. Preserve artifacts; do not retry this Run ID. $validationFailure" }
Write-Host 'C-01 execution and evidence validation completed. Preserve the evidence directory unchanged.'
