[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$modulePath = Join-Path $PSScriptRoot 'P2PackageEnv.psm1'
Import-Module $modulePath -Force

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('p2-package-env-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
try {
    $envPath = Join-Path $tempRoot '.env.example'
    Copy-Item -LiteralPath (Join-Path $repoRoot 'deploy/p2-003/.env.example') -Destination $envPath

    Set-P2PackageImageTag -EnvPath $envPath -ImageTag 'p2-003-final-0123456'
    $rendered = [IO.File]::ReadAllText($envPath)
    if ($rendered -notmatch '(?m)^API_IMAGE=remote-ops/api:p2-003-final-0123456$') {
        throw 'packaged API_IMAGE is not bound to the frozen ImageTag'
    }
    if ($rendered -notmatch '(?m)^GATEWAY_IMAGE=remote-ops/gateway:p2-003-final-0123456$') {
        throw 'packaged GATEWAY_IMAGE is not bound to the frozen ImageTag'
    }
    if ($rendered -match '(?m)^API_IMAGE=remote-ops/api:p2-003d$|^GATEWAY_IMAGE=remote-ops/gateway:p2-003d$') {
        throw 'fixed historical image tag survived package rendering'
    }

    $matchingManifest = @(
        [pscustomobject]@{ image = 'remote-ops/api:p2-003-final-0123456' },
        [pscustomobject]@{ image = 'remote-ops/gateway:p2-003-final-0123456' },
        [pscustomobject]@{ image = 'remote-ops/frontend:p2-003-final-0123456' }
    )
    Assert-P2PackageEnvImageManifest -EnvPath $envPath -Entries $matchingManifest

    $legacyEnvPath = Join-Path $tempRoot '.env.legacy.example'
    ($rendered -split "`r?`n" | Where-Object { $_ -notmatch '^FRONTEND_IMAGE=' }) -join "`n" |
        Set-Content -LiteralPath $legacyEnvPath -Encoding UTF8
    $legacyManifest = @(
        [pscustomobject]@{ image = 'remote-ops/api:p2-003-final-0123456' },
        [pscustomobject]@{ image = 'remote-ops/gateway:p2-003-final-0123456' },
        [pscustomobject]@{ image = 'mysql:8.4' },
        [pscustomobject]@{ image = 'mysql:8.0' },
        [pscustomobject]@{ image = 'guacamole/guacamole:1.6.0' },
        [pscustomobject]@{ image = 'guacamole/guacd:1.6.0' }
    )
    Assert-P2PackageEnvImageManifest -EnvPath $legacyEnvPath -Entries $legacyManifest

    $mismatchedManifest = @(
        [pscustomobject]@{ image = 'remote-ops/api:p2-003-final-other' },
        [pscustomobject]@{ image = 'remote-ops/gateway:p2-003-final-other' },
        [pscustomobject]@{ image = 'remote-ops/frontend:p2-003-final-other' }
    )
    $failed = $false
    try { Assert-P2PackageEnvImageManifest -EnvPath $envPath -Entries $mismatchedManifest }
    catch { $failed = $true }
    if (-not $failed) { throw 'package env and image Manifest mismatch was accepted' }

    $failed = $false
    try { Set-P2PackageImageTag -EnvPath $envPath -ImageTag 'invalid/tag' }
    catch { $failed = $true }
    if (-not $failed) { throw 'unsafe image tag was accepted' }

    $builder = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'build-p2-003-package.ps1'))
    if (-not $builder.Contains('Set-P2PackageImageTag')) {
        throw 'package builder does not bind .env.example to ImageTag'
    }
    if ($builder -match "\[string\]\`$ImageTag\s*=\s*'p2-003d'") {
        throw 'package builder still has the historical fixed ImageTag default'
    }
    if ($builder -notmatch '(?s)\[Parameter\(Mandatory = \$true\)\]\s*\[ValidatePattern\([^\r\n]+\)\]\s*\[string\]\$ImageTag') {
        throw 'package builder ImageTag is not mandatory and validated'
    }
    $imageBuilder = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'build-p2-003-offline-images.ps1'))
    if ($imageBuilder -match "\[string\]\`$ImageTag\s*=\s*'p2-003d'") {
        throw 'offline image builder still has the historical fixed ImageTag default'
    }
    if ($imageBuilder -notmatch '(?s)\[Parameter\(Mandatory = \$true\)\]\s*\[ValidatePattern\([^\r\n]+\)\]\s*\[string\]\$ImageTag') {
        throw 'offline image builder ImageTag is not mandatory and validated'
    }
    $canonicalPattern = Get-P2ImageTagPattern
    foreach ($source in @($builder, $imageBuilder, [IO.File]::ReadAllText($modulePath))) {
        $patterns = [regex]::Matches($source, "\[ValidatePattern\('([^']+)'\)\]")
        $imageTagPatterns = @($patterns | ForEach-Object { $_.Groups[1].Value } | Where-Object { $_ -like '*A-Za-z0-9*127*' })
        if ($imageTagPatterns.Count -ne 1 -or $imageTagPatterns[0] -ne $canonicalPattern) {
            throw 'ImageTag validation patterns have drifted'
        }
    }
    $sourceEnv = [IO.File]::ReadAllText((Join-Path $repoRoot 'deploy/p2-003/.env.example'))
    foreach ($placeholder in @(
        'API_IMAGE=remote-ops/api:REPLACE_WITH_FROZEN_IMAGE_TAG',
        'GATEWAY_IMAGE=remote-ops/gateway:REPLACE_WITH_FROZEN_IMAGE_TAG',
        'FRONTEND_IMAGE=remote-ops/frontend:REPLACE_WITH_FROZEN_IMAGE_TAG'
    )) {
        if (-not $sourceEnv.Contains($placeholder)) { throw "source environment template is not fail-closed: $placeholder" }
    }
    $validator = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'validate-delivery-package.ps1'))
    if (-not $validator.Contains('Assert-P2PackageEnvImageManifest')) {
        throw 'final ZIP validator does not bind .env.example images to Manifest'
    }

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: package env image references bind to frozen ImageTag'
}
finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force
}
