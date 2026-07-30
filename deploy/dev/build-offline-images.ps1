[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version,

    [string]$OutputDirectory = '.\deploy\dev\offline-images\dist'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
$outputRoot = [System.IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('phase1-images-' + [guid]::NewGuid().ToString('N'))
$dockerfilePath = Join-Path $repoRoot 'backend\Dockerfile'
$backendImage = "remote-ops/backend-validator:$Version"
$images = @(
    @{ Reference = 'mysql:8.4'; FileName = 'mysql-8.4.tar' },
    @{ Reference = $backendImage; FileName = "backend-validator-$Version.tar" }
)

New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot | Out-Null
try {
    $sourceCommit = (& git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') {
        throw 'Unable to resolve the source Git commit'
    }
    $trackedChanges = @(& git -C $repoRoot status --porcelain --untracked-files=no)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to inspect the source Git worktree' }
    if ($trackedChanges.Count -ne 0) {
        throw 'Tracked source changes are present; commit them before building the image bundle'
    }

    & docker info | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Docker daemon is unavailable' }

    & docker pull --platform linux/amd64 mysql:8.4
    if ($LASTEXITCODE -ne 0) { throw 'Failed to pull mysql:8.4' }
    & docker build --platform linux/amd64 --file $dockerfilePath --label "org.opencontainers.image.revision=$sourceCommit" --tag $backendImage $repoRoot
    if ($LASTEXITCODE -ne 0) { throw "Failed to build $backendImage" }
    $imageInspectJson = & docker image inspect $backendImage
    if ($LASTEXITCODE -ne 0) { throw "Failed to inspect $backendImage" }
    $imageDetails = $imageInspectJson | ConvertFrom-Json
    $imageRevision = [string]$imageDetails[0].Config.Labels.'org.opencontainers.image.revision'
    if ($imageRevision -ne $sourceCommit) {
        throw "Unexpected source revision label for ${backendImage}: $imageRevision"
    }

    $manifestRows = New-Object System.Collections.Generic.List[string]
    $sumLines = New-Object System.Collections.Generic.List[string]
    foreach ($image in $images) {
        $platformAndId = (& docker image inspect $image.Reference --format '{{.Os}}/{{.Architecture}} {{.Id}}').Trim()
        if ($platformAndId -notmatch '^linux/amd64 sha256:') {
            throw "Unexpected platform or image ID for $($image.Reference): $platformAndId"
        }
        $tarPath = Join-Path $stageRoot $image.FileName
        & docker save --output $tarPath $image.Reference
        if ($LASTEXITCODE -ne 0) { throw "Failed to export $($image.Reference)" }
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $tarPath).Hash.ToLowerInvariant()
        $size = (Get-Item -LiteralPath $tarPath).Length
        $sumLines.Add("$hash  $($image.FileName)")
        $manifestRows.Add("| ``$($image.Reference)`` | ``$platformAndId`` | $size | ``$hash`` |")
    }

    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    $manifest = @(
        '# Phase 1 IMAGE BUNDLE MANIFEST',
        '',
        "- Version: $Version",
        "- Platform: linux/amd64",
        "- Generated at (UTC): $([DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ'))",
        '- Source: independent Docker-enabled build environment',
        "- Source Git commit: ``$sourceCommit``",
        '',
        '| Reference | Platform/Image ID | TAR bytes | TAR SHA-256 |',
        '|---|---|---:|---|',
        ($manifestRows -join [Environment]::NewLine),
        '',
        'No credentials, .env files, logs, runtime data, or company environment data are included.'
    ) -join [Environment]::NewLine
    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-BUNDLE-MANIFEST.md'), $manifest, $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-BUNDLE-SHA256SUMS.txt'), (($sumLines -join "`n") + "`n"), $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-BUNDLE-SOURCE-COMMIT.txt'), ($sourceCommit + "`n"), $utf8NoBom)

    $bundleName = "remote-ops-platform-phase1-images-v$Version-linux-amd64.zip"
    $bundlePath = Join-Path $outputRoot $bundleName
    Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $bundlePath -CompressionLevel NoCompression -Force
    $bundleHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundlePath).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText((Join-Path $outputRoot 'IMAGE-BUNDLE-SHA256SUMS.txt'), "$bundleHash  $bundleName`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $outputRoot 'IMAGE-BUNDLE-MANIFEST.md'), $manifest, $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $outputRoot 'IMAGE-BUNDLE-SOURCE-COMMIT.txt'), ($sourceCommit + "`n"), $utf8NoBom)

    Write-Output "BUNDLE=$bundlePath"
    Write-Output "SHA256=$bundleHash"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
} finally {
    if (Test-Path -LiteralPath $stageRoot) {
        Remove-Item -LiteralPath $stageRoot -Recurse -Force
    }
}
