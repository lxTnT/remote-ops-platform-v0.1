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

Require-Text $builderText 'function Enter-OfflineImageBuilderLock' 'builder-level offline image lock is missing'
Require-Text $builderText '[IO.FileMode]::OpenOrCreate' 'builder lock does not tolerate a released stale lock file'
Require-Text $builderText '[IO.FileShare]::None' 'builder lock is not exclusive across processes'
Require-Text $builderText 'BLOCKED_CODE=OFFLINE_IMAGE_BUILDER_LOCKED' 'active builder lock does not fail closed with a stable code'
Require-Text $builderText 'another offline image builder transaction is active' 'active builder lock has no blocking error'
Require-Text $builderText '$builderLock.Dispose()' 'builder lock is not released after the transaction'
Require-Before $builderText '$builderLock = Enter-OfflineImageBuilderLock' 'foreach ($target in $finalTargets)' 'builder lock must cover final-tag preflight'
Require-Before $builderText 'foreach ($target in $finalTargets)' 'New-Item -ItemType Directory -Path $stagingOut' 'final-tag preflight must remain before staging creation'

Require-Text $builderText 'Assert-TargetTagAbsent $apiTarget' 'API final-tag absent recheck is missing'
Require-Text $builderText 'Assert-TargetTagAbsent $gatewayTarget' 'Gateway final-tag absent recheck is missing'
Require-Text $builderText 'Assert-TargetTagAbsent $frontendTarget' 'Frontend final-tag absent recheck is missing'
Require-Text $builderText "Assert-TargetUnchanged `$apiTarget `$apiPreviousId 'stable tag publish'" 'API final-tag ownership recheck is missing'
Require-Text $builderText "Assert-TargetUnchanged `$gatewayTarget `$gatewayPreviousId 'stable tag publish'" 'Gateway final-tag ownership recheck is missing'
Require-Text $builderText "Assert-TargetUnchanged `$frontendTarget `$frontendPreviousId 'stable tag publish'" 'Frontend final-tag ownership recheck is missing'
Require-Before $builderText "Assert-TargetTagAbsent `$apiTarget`n    Assert-TargetUnchanged `$apiTarget" "Run 'docker' @('image', 'tag', `$apiStageTarget, `$apiTarget)" 'API final-tag recheck must be immediately before publication'
Require-Before $builderText "Assert-TargetTagAbsent `$gatewayTarget`n    Assert-TargetUnchanged `$gatewayTarget" "Run 'docker' @('image', 'tag', `$gatewayStageTarget, `$gatewayTarget)" 'Gateway final-tag recheck must be immediately before publication'
Require-Before $builderText "Assert-TargetTagAbsent `$frontendTarget`n        Assert-TargetUnchanged `$frontendTarget" "Run 'docker' @('image', 'tag', `$frontendStageTarget, `$frontendTarget)" 'Frontend final-tag recheck must be immediately before publication'

Require-Text $builderText 'BLOCKED_CODE=OUTPUT_BACKUP_CLEANUP_FAILED' 'old output backup cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED_CODE=STAGING_IMAGE_CLEANUP_FAILED' 'staging image cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED_CODE=STAGING_OUTPUT_CLEANUP_FAILED' 'staging output cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED_CODE=TEMPORARY_CONTEXT_CLEANUP_FAILED' 'temporary context cleanup failure is not blocking'
Require-Text $builderText 'BLOCKED offline image transaction cleanup failed' 'cleanup failure has no explicit blocked result'
Require-Text $builderText 'published output is retained for rollback' 'published output rollback state is not documented in the failure'
if ($builderText.Contains('Write-Warning "published output is valid but old output backup cleanup failed')) {
    throw 'old output backup cleanup failure is still warning-only'
}
Require-Before $builderText '$success = $true' 'OUTPUT_BACKUP_CLEANUP_FAILED' 'publish must be committed before post-publish cleanup so rollback remains available'

$lockTag = 'fe012-lock-contract-' + [guid]::NewGuid().ToString('N')
$lockPath = Join-Path ([IO.Path]::GetTempPath()) "remote-ops-p2-003-offline-image-builder-$lockTag.lock"
$heldLock = $null
try {
    $heldLock = [IO.File]::Open($lockPath, [IO.FileMode]::OpenOrCreate, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder -ImageTag $lockTag -NoPull 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($exitCode -eq 0 -or -not $output.Contains('BLOCKED_CODE=OFFLINE_IMAGE_BUILDER_LOCKED')) {
        throw "active builder lock was not enforced: exit=$exitCode output=$output"
    }
}
finally {
    if ($null -ne $heldLock) { $heldLock.Dispose() }
    if (Test-Path -LiteralPath $lockPath) { Remove-Item -LiteralPath $lockPath -Force }
}
Write-Output 'CHECK: offline-image-builder-lock-contention=PASS'

Write-Output 'CHECK: offline-image-builder-lock-and-cleanup-contract=PASS'
Write-Output 'RESULT: PASS'
