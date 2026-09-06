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
$apiPublishIndex = $builderText.IndexOf("Run 'docker' @('image', 'tag', `$apiStageTarget, `$apiTarget)")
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
        if ($output -match '(?i)no such image|no such object') { return $null }
        throw 'transaction temporary tag preflight unavailable'
    }
    return $output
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
        $apiTagOwned = $false
        $gatewayTagOwned = $false
        $out = Join-Path $root "output-$index"
        New-Item -ItemType Directory -Path $out | Out-Null
        [IO.File]::WriteAllText((Join-Path $out 'existing-output.marker'), 'preserve', [Text.Encoding]::ASCII)
        if ($null -ne (Get-Id $apiTarget) -or $null -ne (Get-Id $gatewayTarget)) {
            throw "transaction test temporary tag already exists: $tag"
        }
        try {
            docker image tag $ApiBaselineImage $apiTarget
            if ($LASTEXITCODE -ne 0) { throw 'unable to create prior API test tag' }
            $apiTagOwned = $true
            docker image tag $GatewayBaselineImage $gatewayTarget
            if ($LASTEXITCODE -ne 0) { throw 'unable to create prior Gateway test tag' }
            $gatewayTagOwned = $true
            $env:REMOTE_OPS_OFFLINE_REBASE_TEST_HOOKS = 'enabled'
            $env:REMOTE_OPS_OFFLINE_REBASE_FAIL_AT = $point
            $previousPreference = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            try {
                $output = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder `
                    -OfflineRebase -NoPull -SourceCommit $SourceCommit -ImageTag $tag `
                    -ApiBaselineImage $ApiBaselineImage -GatewayBaselineImage $GatewayBaselineImage `
                    -OutputDirectory $out 2>&1 | Out-String)
                $exitCode = $LASTEXITCODE
            }
            finally { $ErrorActionPreference = $previousPreference }
            if ($exitCode -eq 0) { throw "injected failure unexpectedly passed: $point" }
            if (-not $output.Contains("injected offline rebase failure: $point")) {
                throw "failure did not reach the expected transaction point: $point`n$output"
            }
            if ((Get-Id $apiTarget) -ne $apiBaselineId) { throw "prior API tag was not restored: $point" }
            if ((Get-Id $gatewayTarget) -ne $gatewayBaselineId) { throw "prior Gateway tag was not restored: $point" }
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
            if ($gatewayTagOwned) { docker image rm $gatewayTarget *> $null }
            if ($apiTagOwned) { docker image rm $apiTarget *> $null }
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
        Remove-Item -LiteralPath $root -Recurse -Force
    }
}
