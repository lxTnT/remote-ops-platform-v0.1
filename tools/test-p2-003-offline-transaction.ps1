[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$ApiBaselineImage,
    [Parameter(Mandatory = $true)] [string]$GatewayBaselineImage,
    [string]$SourceCommit
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $PSScriptRoot 'build-p2-003-offline-images.ps1'
$builderText = Get-Content -Raw -LiteralPath $builder
$rewriterText = Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'rewrite-docker-archive-tag.py')
$manifestFailureIndex = $builderText.IndexOf("Invoke-TestFailure 'during-manifest'")
$apiPublishIndex = $builderText.IndexOf('Publish-TargetTag $apiStageTarget $apiTarget $apiNewId $apiPreviousId')
if ($manifestFailureIndex -lt 0 -or $apiPublishIndex -lt 0 -or $apiPublishIndex -lt $manifestFailureIndex) {
    throw 'stable target tags are published before save/Manifest completion'
}
if (-not $builderText.Contains("[pscustomobject]@{ source = `$apiNewId; image = `$apiTarget; untagged = `$true }") -or
    -not $builderText.Contains('rewrite-docker-archive-tag.py') -or
    -not $rewriterText.Contains('io.containerd.image.name') -or
    -not $rewriterText.Contains('org.opencontainers.image.ref.name') -or
    -not $rewriterText.Contains('index_count')) {
    throw 'custom TARs are not saved from immutable untagged stage image IDs'
}
foreach ($point in @('image save', 'Manifest generation')) {
    if (-not $builderText.Contains("Assert-TargetUnchanged `$apiTarget `$apiPreviousId '$point'") -or
        -not $builderText.Contains("Assert-TargetUnchanged `$gatewayTarget `$gatewayPreviousId '$point'")) {
        throw "runtime stable-target assertion is missing at $point"
    }
}
if ([string]::IsNullOrWhiteSpace($SourceCommit)) { $SourceCommit = (git -C $repo rev-parse HEAD).Trim() }
$apiBaselineId = (docker image inspect -f '{{.Id}}' $ApiBaselineImage).Trim()
if ($LASTEXITCODE -ne 0) { throw 'API baseline is unavailable' }
$gatewayBaselineId = (docker image inspect -f '{{.Id}}' $GatewayBaselineImage).Trim()
if ($LASTEXITCODE -ne 0) { throw 'Gateway baseline is unavailable' }
$initialStageTags = @(docker image ls --format '{{.Repository}}:{{.Tag}}' | Where-Object { $_ -like '*:p2-003-stage-*' } | Sort-Object)
$initialRebaseContainers = @(docker ps -a --format '{{.Names}}' | Where-Object { $_ -like 'remote-ops-p2-003-rebase-*' } | Sort-Object)
if ($initialStageTags.Count -ne 0 -or $initialRebaseContainers.Count -ne 0) {
    throw 'transaction test requires a clean staging image/container precondition'
}
$root = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-p2-003-transaction-' + [guid]::NewGuid().ToString('N'))
$rootCreated = $false

function Get-Id([string]$Image) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& docker image inspect -f '{{.Id}}' $Image 2>&1 | Out-String).Trim()
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($exitCode -ne 0) {
        if ($output -match '(?i)out of memory|pagealloc|cannot allocate memory|paging file is too small|resource temporarily unavailable|no space left on device') {
            Write-Output 'BLOCKED_CODE=DOCKER_RESOURCE_FAILURE'
            throw 'transaction Docker resource failure during tag preflight'
        }
        if ($output -match '(?i)no such image|no such object') { return $null }
        throw 'transaction temporary tag preflight unavailable'
    }
    return $output
}

function Remove-OwnedDockerTag([string]$Image, [string]$ExpectedId) {
    if ([string]::IsNullOrWhiteSpace($ExpectedId)) {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_EXPECTED_ID_MISSING')
        return $false
    }
    try { $firstId = Get-Id $Image }
    catch {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_RECHECK_FAILED')
        return $false
    }
    if ($null -eq $firstId) {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_MISSING')
        return $false
    }
    if ($firstId.ToLowerInvariant() -cne $ExpectedId.ToLowerInvariant()) {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_EXTERNAL_REPLACEMENT')
        return $false
    }
    try { $secondId = Get-Id $Image }
    catch {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_RECHECK_FAILED')
        return $false
    }
    if ($null -eq $secondId) {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_MISSING')
        return $false
    }
    if ($secondId.ToLowerInvariant() -cne $ExpectedId.ToLowerInvariant()) {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_EXTERNAL_REPLACEMENT')
        return $false
    }
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& docker image rm $Image 2>&1 | Out-String).Trim()
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($exitCode -ne 0) {
        if ($output -match '(?i)out of memory|pagealloc|cannot allocate memory|paging file is too small|resource temporarily unavailable|no space left on device') {
            [Console]::WriteLine('BLOCKED_CODE=DOCKER_RESOURCE_FAILURE')
        }
        else {
            [Console]::WriteLine('BLOCKED_CODE=DOCKER_IMAGE_RM_FAILED')
        }
        return $false
    }
    try { $afterId = Get-Id $Image }
    catch {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_POST_REMOVE_RECHECK_FAILED')
        return $false
    }
    if ($null -ne $afterId) {
        [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_CLEANUP_VERIFY_FAILED')
        return $false
    }
    return $true
}

function Test-TransactionTempRootSafe {
    if (-not (Test-Path -LiteralPath $root -PathType Container)) { return $false }
    $tempBase = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd([char[]]@('\', '/'))
    $rootFull = [IO.Path]::GetFullPath($root).TrimEnd([char[]]@('\', '/'))
    $prefix = $tempBase + [IO.Path]::DirectorySeparatorChar
    $leaf = Split-Path -Leaf $rootFull
    if (-not $rootFull.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
        $leaf -notmatch '^remote-ops-p2-003-transaction-[0-9a-f]{32}$') { return $false }
    $rootInfo = Get-Item -LiteralPath $rootFull -Force -ErrorAction Stop
    if (($rootInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
    $pending = New-Object 'System.Collections.Generic.Stack[System.IO.DirectoryInfo]'
    $pending.Push($rootInfo)
    while ($pending.Count -gt 0) {
        $directory = $pending.Pop()
        foreach ($entry in @(Get-ChildItem -LiteralPath $directory.FullName -Force -ErrorAction Stop)) {
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
            if ($entry -is [IO.DirectoryInfo]) { $pending.Push($entry) }
        }
    }
    return $true
}

try {
    if (Test-Path -LiteralPath $root) { throw 'transaction test temporary root collision' }
    New-Item -ItemType Directory -Path $root | Out-Null
    $rootCreated = $true
    $index = 0
    foreach ($point in @('before-gateway-build', 'during-validation', 'during-save', 'during-manifest')) {
        $index += 1
        $tag = "p2-003-rollback-test-$index-$([guid]::NewGuid().ToString('N'))"
        $apiTarget = "remote-ops/api:$tag"
        $gatewayTarget = "remote-ops/gateway:$tag"
        $baselineTag = "p2-003-rollback-baseline-$index-$([guid]::NewGuid().ToString('N'))"
        $apiBaselineAlias = "remote-ops/api:$baselineTag"
        $gatewayBaselineAlias = "remote-ops/gateway:$baselineTag"
        $apiBaselineAliasOwned = $false
        $gatewayBaselineAliasOwned = $false
        $out = Join-Path $root "output-$index"
        New-Item -ItemType Directory -Path $out | Out-Null
        [IO.File]::WriteAllText((Join-Path $out 'existing-output.marker'), 'preserve', [Text.Encoding]::ASCII)
        if ($null -ne (Get-Id $apiTarget) -or $null -ne (Get-Id $gatewayTarget)) {
            throw "transaction test temporary tag already exists: $tag"
        }
        if ($null -ne (Get-Id $apiBaselineAlias) -or $null -ne (Get-Id $gatewayBaselineAlias)) {
            throw "transaction test temporary baseline tag already exists: $baselineTag"
        }
        $cleanupFailed = $false
        try {
            docker image tag $ApiBaselineImage $apiBaselineAlias
            if ($LASTEXITCODE -ne 0) { throw 'unable to create prior API test tag' }
            $apiBaselineAliasOwned = $true
            docker image tag $GatewayBaselineImage $gatewayBaselineAlias
            if ($LASTEXITCODE -ne 0) { throw 'unable to create prior Gateway test tag' }
            $gatewayBaselineAliasOwned = $true
            $env:REMOTE_OPS_OFFLINE_REBASE_TEST_HOOKS = 'enabled'
            $env:REMOTE_OPS_OFFLINE_REBASE_FAIL_AT = $point
            $previousPreference = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                $output = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder `
                    -OfflineRebase -NoPull -SourceCommit $SourceCommit -ImageTag $tag `
                    -ApiBaselineImage $apiBaselineAlias -GatewayBaselineImage $gatewayBaselineAlias `
                    -OutputDirectory $out 2>&1 | Out-String)
                $exitCode = $LASTEXITCODE
            }
            finally { $ErrorActionPreference = $previousPreference }
            if ($exitCode -eq 0) { throw "injected failure unexpectedly passed: $point" }
            if (-not $output.Contains("injected offline rebase failure: $point")) {
                throw "failure did not reach the expected transaction point: $point"
            }
            if ($null -ne (Get-Id $apiTarget) -or $null -ne (Get-Id $gatewayTarget)) {
                throw "stable target tag was published during failed transaction: $point"
            }
            if ((Get-Id $apiBaselineAlias) -ne $apiBaselineId) { throw "temporary API baseline alias changed: $point" }
            if ((Get-Id $gatewayBaselineAlias) -ne $gatewayBaselineId) { throw "temporary Gateway baseline alias changed: $point" }
            if ((Get-Content -Raw -LiteralPath (Join-Path $out 'existing-output.marker')) -ne 'preserve') {
                throw "prior output was modified: $point"
            }
            if (@(Get-ChildItem -LiteralPath $root -Force | Where-Object { $_.Name -like ".output-$index.stage-*" -or $_.Name -like ".output-$index.backup-*" }).Count -ne 0) {
                throw "transaction temporary output remains: $point"
            }
        }
        finally {
            Remove-Item Env:REMOTE_OPS_OFFLINE_REBASE_TEST_HOOKS -ErrorAction SilentlyContinue
            Remove-Item Env:REMOTE_OPS_OFFLINE_REBASE_FAIL_AT -ErrorAction SilentlyContinue
            if ($gatewayBaselineAliasOwned -and -not (Remove-OwnedDockerTag $gatewayBaselineAlias $gatewayBaselineId)) { $cleanupFailed = $true }
            if ($apiBaselineAliasOwned -and -not (Remove-OwnedDockerTag $apiBaselineAlias $apiBaselineId)) { $cleanupFailed = $true }
            if ($cleanupFailed) { throw 'BLOCKED transaction owned-tag cleanup failed' }
        }
    }
    $finalStageTags = @(docker image ls --format '{{.Repository}}:{{.Tag}}' | Where-Object { $_ -like '*:p2-003-stage-*' } | Sort-Object)
    if (@(Compare-Object $initialStageTags $finalStageTags).Count -ne 0) { throw 'transaction test left staging image tags' }
    $finalRebaseContainers = @(docker ps -a --format '{{.Names}}' | Where-Object { $_ -like 'remote-ops-p2-003-rebase-*' } | Sort-Object)
    if ($finalRebaseContainers.Count -ne 0) { throw 'transaction test left temporary rebase containers' }
    Write-Output 'RESULT: PASS'
}
finally {
    Remove-Item Env:REMOTE_OPS_OFFLINE_REBASE_TEST_HOOKS -ErrorAction SilentlyContinue
    Remove-Item Env:REMOTE_OPS_OFFLINE_REBASE_FAIL_AT -ErrorAction SilentlyContinue
    if ($rootCreated -and (Test-Path -LiteralPath $root)) {
        try {
            if (-not (Test-TransactionTempRootSafe)) { throw 'transaction temporary root ownership or reparse guard failed' }
            Remove-Item -LiteralPath $root -Recurse -Force
            if (Test-Path -LiteralPath $root) { throw 'transaction temporary root remains after cleanup' }
        }
        catch {
            Write-Output 'BLOCKED_CODE=TEMP_ROOT_CLEANUP_FAILED'
            throw 'BLOCKED transaction temporary-root cleanup failed'
        }
    }
}
