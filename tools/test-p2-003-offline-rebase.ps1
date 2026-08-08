[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $repo 'tools/build-p2-003-offline-images.ps1'
$builderText = Get-Content -Raw -LiteralPath $builder
$verifierText = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy/p2-003/scripts/verify-offline-rebase.py')

function Require-Text([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw $Message }
}

Require-Text $builderText '[switch]$OfflineRebase' 'explicit OfflineRebase switch is missing'
Require-Text $builderText "Run 'git' @('-C', `$repo, 'archive'" 'offline context is not sourced from git archive'
Require-Text $builderText "'--network=none'" 'offline build does not disable the build network'
Require-Text $builderText "'--network', 'none'" 'offline helper/runtime verification does not disable networking'
Require-Text $builderText 'baseline_original_revision' 'Manifest does not record the baseline revision'
Require-Text $builderText 'baseline_image_id' 'Manifest does not record the baseline image ID'
Require-Text $builderText 'offline baseline reference changed during the build' 'baseline reference mutation is not checked'
Require-Text $builderText "'offline-rebase'" 'offline build mode is not recorded'
Require-Text $builderText "revision -notmatch '^[0-9a-fA-F]{40}$'" 'baseline revision is not fail-closed'
if ($builderText -match "Run\s+'docker'\s+@\('tag'") { throw 'retagging an old business image is forbidden' }
Require-Text $verifierText 'requirement.specifier' 'pyproject specifier compatibility is not checked'
Require-Text $verifierText 'pip", "check"' 'pip check is not enforced'
Require-Text $verifierText 'current controlled source tree' 'controlled import origin is not enforced'

foreach ($dockerfileName in @('Dockerfile.app.offline-rebase', 'Dockerfile.gateway.offline-rebase')) {
    $dockerfile = Get-Content -Raw -LiteralPath (Join-Path $repo "deploy/p2-003/$dockerfileName")
    Require-Text $dockerfile 'FROM ${BASELINE_IMAGE}' "$dockerfileName does not use the explicit baseline"
    Require-Text $dockerfile 'pip uninstall --yes' "$dockerfileName does not uninstall the old project distribution"
    Require-Text $dockerfile 'pip install --no-deps --no-index' "$dockerfileName may resolve dependencies online"
    Require-Text $dockerfile 'verify-offline-rebase.py' "$dockerfileName does not execute the offline verifier"
}

function Expect-Failure([string[]]$Arguments, [string]$Expected) {
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder @Arguments 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $oldPreference
    }
    if ($exitCode -eq 0) { throw "negative case unexpectedly passed: $($Arguments -join ' ')" }
    if (-not $output.Contains($Expected)) { throw "negative case did not fail for the expected reason: $Expected" }
}

Expect-Failure @('-OfflineRebase', '-NoPull') 'requires ApiBaselineImage and GatewayBaselineImage'
Expect-Failure @('-ApiBaselineImage', 'unused') 'require the explicit OfflineRebase switch'
Expect-Failure @('-OfflineRebase', '-ForcePull', '-ApiBaselineImage', 'a', '-GatewayBaselineImage', 'b') 'cannot be combined with ForcePull'

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-offline-negative-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
$fakeDocker = Join-Path $tempRoot 'docker.cmd'
$fakeId = 'a' * 64
$fakeJson = '[{"Id":"sha256:' + $fakeId + '","Architecture":"amd64","Os":"linux","Config":{"Labels":{"org.opencontainers.image.revision":"local-uncommitted"}}}]'
[IO.File]::WriteAllText($fakeDocker, "@echo off`r`necho $fakeJson`r`nexit /b 0`r`n", [Text.Encoding]::ASCII)
$oldPath = $env:PATH
try {
    $env:PATH = "$tempRoot;$oldPath"
    Expect-Failure @(
        '-OfflineRebase', '-NoPull',
        '-ApiBaselineImage', 'fake-api:baseline',
        '-GatewayBaselineImage', 'fake-gateway:baseline',
        '-OutputDirectory', (Join-Path $tempRoot 'output')
    ) 'has no traceable full revision'
}
finally {
    $env:PATH = $oldPath
    Remove-Item -LiteralPath $tempRoot -Recurse -Force
}

Write-Output 'RESULT: PASS'
