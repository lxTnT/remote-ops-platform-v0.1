[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $repo 'tools/build-p2-003-offline-images.ps1'
$builderText = (Get-Content -Raw -LiteralPath $builder).Replace("`r`n", "`n").Replace("`r", "`n")

function Require-Text([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw $Message }
}

function Require-Before([string]$Text, [string]$Earlier, [string]$Later, [string]$Message) {
    $earlierIndex = $Text.IndexOf($Earlier)
    $laterIndex = $Text.IndexOf($Later)
    if ($earlierIndex -lt 0 -or $laterIndex -lt 0 -or $earlierIndex -ge $laterIndex) {
        throw $Message
    }
}

Require-Text $builderText 'function Resolve-FrontendToolchain' 'cross-platform frontend toolchain resolver is missing'
Require-Text $builderText "'FRONTEND_NODE_MISSING'" 'missing Node has no fixed blocked code'
Require-Text $builderText "'FRONTEND_NPM_MISSING'" 'missing npm has no fixed blocked code'
Require-Text $builderText "'node.exe'" 'Windows frontend build does not select node.exe'
Require-Text $builderText "'npm.cmd'" 'Windows frontend build does not select npm.cmd'
Require-Text $builderText "'node'" 'Ubuntu frontend build does not select node'
Require-Text $builderText "'npm'" 'Ubuntu frontend build does not select npm'
Require-Text $builderText "'--offline'" 'frontend npm install is not forced offline'
Require-Text $builderText "if (`$OfflineRebase) { `$frontendBuildArguments += @('--network','none') }" 'offline frontend image build is not network-isolated'
Require-Text $builderText "if (`$OfflineRebase) { 'offline-rebase' } else { 'online' }" 'frontend build mode is not bound to OfflineRebase'
if ($builderText.Contains("Run 'npm.cmd'")) {
    throw 'frontend build still bypasses the controlled cross-platform npm resolver'
}

$tokens = $null
$parseErrors = $null
$builderAst = [Management.Automation.Language.Parser]::ParseFile($builder, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -ne 0) { throw 'offline image builder does not parse before toolchain simulation' }
foreach ($functionName in @('Throw-FrontendToolchainBlocked', 'Resolve-FrontendApplication', 'Resolve-FrontendToolchain')) {
    $matches = @($builderAst.FindAll({
                param($node)
                $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -eq $functionName
            }, $true))
    if ($matches.Count -ne 1) { throw "expected exactly one simulated function seam: $functionName" }
    . ([scriptblock]::Create($matches[0].Extent.Text))
}

$toolchainRoot = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-frontend-toolchain-' + [guid]::NewGuid().ToString('N'))
try {
    New-Item -ItemType Directory -Path $toolchainRoot -ErrorAction Stop | Out-Null
    $windowsNode = Join-Path $toolchainRoot 'node.exe'
    $windowsNpm = Join-Path $toolchainRoot 'npm.cmd'
    $ubuntuNode = Join-Path $toolchainRoot 'node'
    $ubuntuNpm = Join-Path $toolchainRoot 'npm'
    foreach ($path in @($windowsNode, $windowsNpm, $ubuntuNode, $ubuntuNpm)) {
        New-Item -ItemType File -Path $path -ErrorAction Stop | Out-Null
    }

    $windowsCommands = @{ 'node.exe' = $windowsNode; 'npm.cmd' = $windowsNpm }
    $windowsRequests = [Collections.Generic.List[string]]::new()
    $windowsResolver = {
        param([string]$Name)
        [void]$windowsRequests.Add($Name)
        if (-not $windowsCommands.ContainsKey($Name)) { return $null }
        return [pscustomobject]@{ CommandType = 'Application'; Source = $windowsCommands[$Name] }
    }.GetNewClosure()
    $windowsToolchain = Resolve-FrontendToolchain -WindowsHost $true -CommandResolver $windowsResolver
    if ($windowsToolchain.Node -ne [IO.Path]::GetFullPath($windowsNode) -or
        $windowsToolchain.Npm -ne [IO.Path]::GetFullPath($windowsNpm) -or
        ($windowsRequests -join ',') -ne 'node.exe,npm.cmd') {
        throw 'Windows frontend toolchain selection did not resolve exact node.exe/npm.cmd applications'
    }

    $ubuntuCommands = @{ 'node' = $ubuntuNode; 'npm' = $ubuntuNpm }
    $ubuntuRequests = [Collections.Generic.List[string]]::new()
    $ubuntuResolver = {
        param([string]$Name)
        [void]$ubuntuRequests.Add($Name)
        if (-not $ubuntuCommands.ContainsKey($Name)) { return $null }
        return [pscustomobject]@{ CommandType = 'Application'; Source = $ubuntuCommands[$Name] }
    }.GetNewClosure()
    $ubuntuToolchain = Resolve-FrontendToolchain -WindowsHost $false -CommandResolver $ubuntuResolver
    if ($ubuntuToolchain.Node -ne [IO.Path]::GetFullPath($ubuntuNode) -or
        $ubuntuToolchain.Npm -ne [IO.Path]::GetFullPath($ubuntuNpm) -or
        ($ubuntuRequests -join ',') -ne 'node,npm') {
        throw 'Ubuntu frontend toolchain selection did not resolve exact node/npm applications'
    }

    $missingNodeResolver = { param([string]$Name) return $null }
    $missingNodeMessage = $null
    try { Resolve-FrontendToolchain -WindowsHost $true -CommandResolver $missingNodeResolver | Out-Null }
    catch { $missingNodeMessage = $_.Exception.Message }
    if ($missingNodeMessage -notlike '*BLOCKED_CODE=FRONTEND_NODE_MISSING*') {
        throw 'missing Windows Node did not fail with the fixed blocked code'
    }

    $missingNpmResolver = {
        param([string]$Name)
        if ($Name -eq 'node') {
            return [pscustomobject]@{ CommandType = 'Application'; Source = $ubuntuNode }
        }
        return $null
    }.GetNewClosure()
    $missingNpmMessage = $null
    try { Resolve-FrontendToolchain -WindowsHost $false -CommandResolver $missingNpmResolver | Out-Null }
    catch { $missingNpmMessage = $_.Exception.Message }
    if ($missingNpmMessage -notlike '*BLOCKED_CODE=FRONTEND_NPM_MISSING*') {
        throw 'missing Ubuntu npm did not fail with the fixed blocked code'
    }
}
finally {
    if (Test-Path -LiteralPath $toolchainRoot) {
        Remove-Item -LiteralPath $toolchainRoot -Recurse -Force -ErrorAction Stop
    }
}
Write-Output 'CHECK: cross-platform-frontend-toolchain-selection=PASS'

Require-Text $builderText 'function Enter-OfflineImageBuilderLock' 'builder-level offline image lock is missing'
Require-Text $builderText '[IO.FileMode]::OpenOrCreate' 'builder lock does not tolerate a released stale lock file'
Require-Text $builderText '[IO.FileShare]::None' 'builder lock is not exclusive across processes'
Require-Text $builderText 'BLOCKED_CODE=OFFLINE_IMAGE_BUILDER_LOCKED' 'active builder lock does not fail closed with a stable code'
Require-Text $builderText 'another offline image builder transaction is active' 'active builder lock has no blocking error'
Require-Text $builderText 'Docker CLI has no cross-command compare-and-swap (CAS)' 'builder overclaims atomic Docker no-clobber'
Require-Text $builderText 'function Get-OutputDirectoryLockPath' 'builder lock is not derived from the output directory'
Require-Text $builderText 'GetFullPath($Directory)' 'output-directory lock path is not normalized'
Require-Text $builderText 'output-directory lock' 'output-directory lock ownership is not documented in code'
Require-Text $builderText 'function Assert-OfflinePathHasNoReparse' 'output-directory lock does not reject reparse aliases'
Require-Text $builderText 'Assert-OfflinePathHasNoReparse $Directory' 'output-directory lock does not guard the requested path before hashing'
Require-Text $builderText 'function Inspect-TargetTag' 'target tag inspection does not distinguish absent from Docker errors'
Require-Text $builderText 'function Throw-TargetTagBlocked' 'target tag races have no fixed blocked-code helper'
Require-Text $builderText 'BLOCKED_CODE=DOCKER_TAG_EXTERNAL_REPLACEMENT' 'target tag races do not use the fixed external-replacement blocked code'
Require-Text $builderText 'BLOCKED_CODE=DOCKER_TAG_RECHECK_FAILED' 'target tag inspect errors do not fail closed with a fixed blocked code'
Require-Text $builderText 'function Publish-TargetTag' 'stable tag publication is not centralized behind the race guard'
if ($builderText.Contains('remote-ops-p2-003-offline-image-builder-$ImageTag.lock')) {
    throw 'builder lock is still scoped only by ImageTag'
}
Require-Text $builderText '$builderLock.Dispose()' 'builder lock is not released after the transaction'
Require-Before $builderText '$builderLock = Enter-OfflineImageBuilderLock' 'foreach ($target in $finalTargets)' 'builder lock must cover final-tag preflight'
Require-Before $builderText 'foreach ($target in $finalTargets)' 'New-Item -ItemType Directory -Path $stagingOut' 'final-tag preflight must remain before staging creation'

Require-Text $builderText 'Publish-TargetTag $apiStageTarget $apiTarget $apiNewId $apiPreviousId ([ref]$apiTargetPublished)' 'API final-tag absent recheck/publication is missing'
Require-Text $builderText 'Publish-TargetTag $gatewayStageTarget $gatewayTarget $gatewayNewId $gatewayPreviousId ([ref]$gatewayTargetPublished)' 'Gateway final-tag absent recheck/publication is missing'
Require-Text $builderText 'Publish-TargetTag $frontendStageTarget $frontendTarget $frontendNewId $frontendPreviousId ([ref]$frontendTargetPublished)' 'Frontend final-tag absent recheck/publication is missing'

Require-Text $builderText 'BLOCKED_CODE=OUTPUT_BACKUP_CLEANUP_FAILED' 'old output backup cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED_CODE=STAGING_IMAGE_CLEANUP_FAILED' 'staging image cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED_CODE=STAGING_OUTPUT_CLEANUP_FAILED' 'staging output cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED_CODE=TEMPORARY_CONTEXT_CLEANUP_FAILED' 'temporary context cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED offline image transaction cleanup failed' 'cleanup failure has no explicit blocked result'
Require-Text $builderText 'published output is retained for rollback' 'published output rollback state is not documented in the failure'
Require-Text $builderText '$containerCreated = $false' 'rebase container ownership flag is missing'
Require-Text $builderText '$containerCreated = $true' 'rebase container ownership is not established after create'
Require-Text $builderText '$containerId = $null' 'rebase container immutable ID variable is missing'
Require-Text $builderText '$containerId = $createOutput.Trim()' 'rebase container create output is not captured as an immutable ID'
Require-Text $builderText "'start', `$containerId" 'rebase container start does not use the immutable ID'
Require-Text $builderText "'exec', `$containerId" 'rebase container exec does not use the immutable ID'
Require-Text $builderText "'commit', '--pause=true'" 'rebase container commit contract is missing'
Require-Text $builderText "'container', 'rm', '-f', `$containerId" 'rebase container cleanup does not use the immutable ID'
if ($builderText.Contains("'container', 'rm', '-f', `$container,") -or $builderText.Contains('docker container rm -f $container 2>&1')) {
    throw 'rebase container cleanup still uses the mutable container name'
}
Require-Text $builderText 'if ($containerCreated)' 'rebase cleanup is not guarded by successful create ownership'
Require-Text $builderText 'BLOCKED_CODE=REBASE_CONTAINER_CLEANUP_FAILED' 'rebase container cleanup failure is not blocking'
Require-Text $builderText 'function Remove-OwnedOfflineRebaseContext' 'offline rebase context cleanup helper is missing'
Require-Text $builderText '$contextCreated = $false' 'offline rebase context creation ownership flag is missing'
Require-Text $builderText '$ownershipTransferred = $false' 'offline rebase context transfer flag is missing'
Require-Text $builderText 'if ($contextCreated -and -not $ownershipTransferred)' 'offline rebase cleanup is not limited to failed owned contexts'
Require-Text $builderText 'refusing to remove unowned temporary context root' 'offline rebase context path guard is missing'
Require-Text $builderText 'temporary context cleanup verification failed' 'offline rebase context cleanup is not verified'
Require-Text $builderText "Join-Path `$fullRoot 'context/frontend/node_modules/.bin'" 'npm executable links are not scoped for leaf-only cleanup'
Require-Text $builderText 'each link as a leaf' 'npm executable cleanup does not document its no-follow boundary'
Require-Text $builderText "`$entryBuildMode = if (`$image -eq `$frontendTarget) { `$frontendBuildMode } else { `$buildMode }" 'frontend Manifest build mode is not bound to the built image label'
Require-Text $builderText 'function Assert-OfflineTransactionDirectorySafe' 'output transaction directory ownership guard is missing'
Require-Text $builderText 'function Remove-OwnedOfflineTransactionDirectory' 'output transaction directory cleanup helper is missing'
Require-Text $builderText '$stagingOutOwned = $false' 'staging output ownership flag is missing'
Require-Text $builderText '$backupOutOwned = $false' 'backup output ownership flag is missing'
Require-Text $builderText 'staging output owner marker' 'staging output ownership marker is missing'
Require-Text $builderText 'backup output owner marker' 'backup output ownership marker is missing'
Require-Text $builderText 'Assert-OfflineOutputTreeSafe' 'output transaction cleanup lacks a recursive reparse guard'
Require-Text $builderText 'expected staging image ID' 'staging image cleanup does not bind to its immutable image ID'
Require-Text $builderText 'refusing to remove externally changed staging image tag' 'external staging image replacement is not fail-closed'
Require-Text $builderText 'function Remove-OwnedStageImage' 'staging image ownership cleanup helper is missing'
Require-Text $builderText 'Assert-TargetTagAbsent $apiStageTarget' 'API staging tag collision preflight is missing'
Require-Text $builderText 'Assert-TargetTagAbsent $gatewayStageTarget' 'Gateway staging tag collision preflight is missing'
Require-Text $builderText 'Assert-TargetTagAbsent $frontendStageTarget' 'Frontend staging tag collision preflight is missing'
if ($builderText.Contains('Write-Warning "published output is valid but old output backup cleanup failed')) {
    throw 'old output backup cleanup failure is still warning-only'
}
Require-Before $builderText '$success = $true' 'OUTPUT_BACKUP_CLEANUP_FAILED' 'publish must be committed before post-publish cleanup so rollback remains available'
$resultIndex = $builderText.LastIndexOf("Write-Output 'RESULT: PASS'")
$outerFinallyIndex = $builderText.LastIndexOf('finally {')
if ($resultIndex -lt 0 -or $outerFinallyIndex -lt 0 -or $resultIndex -lt $outerFinallyIndex) {
    throw 'final PASS result is emitted before all transaction cleanup has succeeded'
}

$negativeTest = (Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/test-p2-003d-negative.ps1')).Replace("`r`n", "`n").Replace("`r", "`n")
if ($negativeTest.Contains('SilentlyContinue')) { throw 'negative test cleanup still suppresses failures' }
Require-Text $negativeTest 'function Remove-OwnedTemporaryPath' 'negative test cleanup ownership helper is missing'
Require-Text $negativeTest 'BLOCKED_CODE=P2_003D_NEGATIVE_CLEANUP_FAILED' 'negative test cleanup failure has no fixed blocked code'
Require-Text $negativeTest 'refusing to remove unowned temporary path' 'negative test cleanup path guard is missing'
Require-Text $negativeTest 'temporary path cleanup verification failed' 'negative test cleanup is not verified after removal'
Require-Text $negativeTest 'temporary tree containing a reparse point' 'negative test recursive cleanup does not scan descendants for reparse points'

$archiveTest = (Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/test-p2-003-offline-archive.ps1')).Replace("`r`n", "`n").Replace("`r", "`n")
Require-Text $archiveTest 'function Test-ArchiveTempRootSafe' 'archive test temporary-root cleanup lacks ownership and reparse guards'
Require-Text $archiveTest 'archive temporary root remains after cleanup' 'archive test temporary-root cleanup is not verified'
Require-Text $archiveTest 'function Inspect-DockerImageId' 'archive test does not classify Docker image inspect outcomes'
Require-Text $archiveTest "State = 'ERROR'" 'archive test folds unexpected Docker inspect errors into tag absence'
Require-Text $archiveTest 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_INSPECT_FAILED' 'archive test has no fixed blocked code for unexpected target inspect errors'
Require-Text $archiveTest '$loadedTarget = Get-DockerImageId $targetTag' 'archive test does not classify the loaded target image before validation'
Require-Text $archiveTest '$targetTagExpectedId = $sourceId' 'archive test target ownership is not bound to the expected immutable source ID'
Require-Text $archiveTest "if (`$loadedTarget.State -eq 'PRESENT' -and `$loadedTarget.Id -eq `$targetTagExpectedId)" 'archive test marks a target tag without an exact immutable ID match'
Require-Text $archiveTest "if (`$loadedTarget.State -eq 'ERROR' -or `$loadedTarget.State -eq 'INVALID')" 'archive test does not fail closed on target inspect errors'
Require-Text $archiveTest "if (`$loadedTarget.State -eq 'ABSENT')" 'archive test does not reject a missing loaded target tag explicitly'
if ($archiveTest.Contains('$targetTagOwned = $null -ne $loadedTargetId')) {
    throw 'archive test still owns a target tag merely because an image ID was observed'
}
if ($archiveTest.Contains('$loadedTargetId -eq $targetTagExpectedId')) {
    throw 'archive test still compares a collapsed image-inspect result'
}
Require-Text $archiveTest 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_ID_MISMATCH' 'archive test wrong target image ID is not a blocked failure'
Require-Text $archiveTest 'Inspect-DockerImageId $targetTag' 'archive test target cleanup has no immutable ID recheck'
Require-Text $archiveTest 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_MISSING' 'archive test missing owned target tag is not blocked'
Require-Text $archiveTest 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_RECHECK_FAILED' 'archive test target recheck failure is not blocked'
Require-Text $archiveTest 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_CLEANUP_VERIFY_FAILED' 'archive test target cleanup is not verified'
Require-Text $archiveTest 'BLOCKED_CODE=DOCKER_IMAGE_RM_FAILED' 'archive test target cleanup failure is not blocked'

$packageBuilder = (Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/build-fe012-package.ps1')).Replace("`r`n", "`n").Replace("`r", "`n")
Require-Text $packageBuilder '$stageRootOwnerMarker' 'FE-012 package stage root has no owner marker path'
Require-Text $packageBuilder 'function New-StageRootWithOwnerMarker' 'FE-012 package stage root ownership is not established explicitly'
Require-Text $packageBuilder 'function Assert-StageRootOwned' 'FE-012 package stage root ownership is not revalidated before cleanup'
Require-Text $packageBuilder 'function Assert-StageRootTreeSafe' 'FE-012 package stage root cleanup lacks a recursive reparse guard'
Require-Text $packageBuilder 'BLOCKED_CODE=STAGE_ROOT_CLEANUP_FAILED' 'FE-012 package stage root cleanup failure is not fixed-code blocked'
Require-Text $packageBuilder 'function Remove-OwnedStageRoot' 'FE-012 package stage root cleanup is not ownership guarded'
Require-Text $packageBuilder 'Remove-OwnedStageRoot' 'FE-012 package builder does not invoke owned stage root cleanup'
if ($packageBuilder.Contains('Remove-Item -LiteralPath $stageRoot -Recurse -Force')) {
    throw 'FE-012 package builder still recursively removes stageRoot without the ownership guard'
}

$p2dValidator = (Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/validate-p2-003d.ps1')).Replace("`r`n", "`n").Replace("`r", "`n")
Require-Text $p2dValidator 'function Remove-OwnedCustomEnv' 'P2-003D custom env cleanup helper is missing'
Require-Text $p2dValidator 'BLOCKED_CODE=CUSTOM_ENV_CLEANUP_FAILED' 'P2-003D custom env cleanup failure is not fixed-code blocked'
Require-Text $p2dValidator 'Remove-Item -LiteralPath $Path -Force -ErrorAction Stop' 'P2-003D custom env deletion still suppresses errors'
if ($p2dValidator.Contains('Remove-Item -LiteralPath $customEnv -Force -ErrorAction SilentlyContinue')) {
    throw 'P2-003D custom env cleanup still suppresses deletion failures'
}

$provenanceTest = (Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/tests/test_validate_image_provenance_loaded.py')).Replace("`r`n", "`n").Replace("`r", "`n")
Require-Text $provenanceTest 'cls.owned_tags: list[tuple[str, str]]' 'business owned tag cleanup is not bound to an immutable image ID'
Require-Text $provenanceTest 'def _remove_owned_tag' 'disposable tag cleanup does not use a common ownership helper'
Require-Text $provenanceTest 'second = inspect()' 'disposable tag cleanup has no second immutable ID inspect'
Require-Text $provenanceTest 'after = inspect()' 'disposable tag cleanup is not verified after removal'
Require-Text $provenanceTest 'for image, expected_id in getattr(cls, "owned_tags", [])' 'business owned tag cleanup does not carry its expected image ID'
Require-Text $provenanceTest 'confirm = run_command' 'business owned tag cleanup has no second inspect before removal'
Require-Text $provenanceTest 'external-replacement' 'business owned tag replacement is not fail-closed'
Require-Text $provenanceTest 'verify-absent' 'business owned tag cleanup is not verified after removal'
Require-Text $provenanceTest 're.fullmatch(r"[0-9a-f]{64}", container_id)' 'disposable source container does not validate an immutable container ID'
Require-Text $provenanceTest '                container_id,' 'disposable source container commit is not bound to the immutable ID'
Require-Text $provenanceTest '"container", "rm", container_id' 'disposable source container cleanup is not bound to the immutable ID'
Require-Text $provenanceTest 'unexpected-repotags' 'owned image ID cleanup does not refuse remaining RepoTags'
Require-Text $provenanceTest 'image_id}:not-removed' 'owned image ID cleanup is not verified after removal'
Require-Text $provenanceTest 'legacy_inspect_output' 'legacy negative does not classify Docker inspect outcomes'
Require-Text $provenanceTest 'legacy tag absence check' 'legacy negative can pass without an explicit absent tag result'
if ($provenanceTest.Contains('for image in getattr(cls, "owned_tags", [])')) {
    throw 'business owned tag cleanup still removes a tag without its expected image ID'
}

$transactionTest = (Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/test-p2-003-offline-transaction.ps1')).Replace("`r`n", "`n").Replace("`r", "`n")
Require-Text $transactionTest 'function Test-TransactionTempRootSafe' 'transaction test temporary-root cleanup lacks ownership and reparse guards'
Require-Text $transactionTest 'Remove-OwnedDockerTag $gatewayBaselineAlias $gatewayBaselineId' 'transaction tag cleanup is not bound to the gateway immutable ID'
Require-Text $transactionTest 'Remove-OwnedDockerTag $apiBaselineAlias $apiBaselineId' 'transaction tag cleanup is not bound to the API immutable ID'
foreach ($unsafeNegativeCleanup in @(
        'run_command("docker", "image", "rm", cross_component_tag',
        'run_command("docker", "image", "rm", wrong_prefix_tag',
        'run_command("docker", "image", "rm", daemon_old_tag')) {
    if ($provenanceTest.Contains($unsafeNegativeCleanup)) {
        throw "negative tag cleanup still removes a mutable tag directly: $unsafeNegativeCleanup"
    }
}

$lockTag = 'fe012-lock-contract-' + [guid]::NewGuid().ToString('N')
$lockOutput = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-output-lock-' + [guid]::NewGuid().ToString('N'))
$normalizedOutput = [IO.Path]::GetFullPath($lockOutput)
$outputRoot = [IO.Path]::GetPathRoot($normalizedOutput)
if ($normalizedOutput.Length -gt $outputRoot.Length) {
    $normalizedOutput = $normalizedOutput.TrimEnd([char[]]@('\', '/'))
}
$lockHashBytes = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($normalizedOutput.ToLowerInvariant()))
$lockHash = -join ($lockHashBytes | ForEach-Object { $_.ToString('x2') })
$lockPath = Join-Path ([IO.Path]::GetTempPath()) "remote-ops-p2-003-offline-image-builder-output-$lockHash.lock"
$otherOutput = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-output-lock-other-' + [guid]::NewGuid().ToString('N'))
$otherNormalized = [IO.Path]::GetFullPath($otherOutput)
$otherHashBytes = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($otherNormalized.ToLowerInvariant()))
$otherHash = -join ($otherHashBytes | ForEach-Object { $_.ToString('x2') })
$otherLockPath = Join-Path ([IO.Path]::GetTempPath()) "remote-ops-p2-003-offline-image-builder-output-$otherHash.lock"
$heldLock = $null
$heldOtherLock = $null
try {
    $heldLock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $heldOtherLock = [IO.File]::Open($otherLockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder -ImageTag $lockTag -OutputDirectory $lockOutput -NoPull 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($exitCode -eq 0 -or -not $output.Contains('BLOCKED_CODE=OFFLINE_IMAGE_BUILDER_LOCKED')) {
        throw "active builder lock was not enforced: exit=$exitCode output=$output"
    }
}
finally {
    if ($null -ne $heldLock) { $heldLock.Dispose() }
    if ($null -ne $heldOtherLock) { $heldOtherLock.Dispose() }
    if (Test-Path -LiteralPath $lockPath) { Remove-Item -LiteralPath $lockPath -Force }
    if (Test-Path -LiteralPath $otherLockPath) { Remove-Item -LiteralPath $otherLockPath -Force }
}
Write-Output 'CHECK: offline-image-builder-output-directory-lock-contention=PASS'

Write-Output 'CHECK: offline-image-builder-lock-and-cleanup-contract=PASS'
Write-Output 'RESULT: PASS'
