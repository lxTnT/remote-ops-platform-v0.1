[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+$')]
    [string]$Version,

    [string]$ImageDirectory = '',

    [string]$OutputDirectory = '',

    [switch]$ReuseExisting,

    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$sourceRoot = $PSScriptRoot
if ([string]::IsNullOrWhiteSpace($ImageDirectory)) {
    $ImageDirectory = Join-Path $sourceRoot ("offline-images\v" + $Version)
}
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $sourceRoot 'offline-images\dist'
}
$ImageDirectory = [System.IO.Path]::GetFullPath($ImageDirectory)
$OutputDirectory = [System.IO.Path]::GetFullPath($OutputDirectory)

$craneVersion = 'v0.21.7'
$craneArchiveSha256 = '88a1693e8d49298f9c44c81fbca55efea8f5ab1be3c760534cfb8d932ca88baa'
$platform = 'linux/amd64'
$images = @(
    @{
        Reference = 'docker.io/guacamole/guacamole:1.6.0'
        ExpectedDigest = 'sha256:50484043eadd8d9562053940c0ed523dbddaf9086c370127b2f4acabb8bddddc'
        FileName = 'guacamole-guacamole_1.6.0_linux-amd64.tar'
    },
    @{
        Reference = 'docker.io/guacamole/guacd:1.6.0'
        ExpectedDigest = 'sha256:f39258e35244b6bf79bc6ac4e60eee176aea6f6a5adb13e8c3090e48df8ae515'
        FileName = 'guacamole-guacd_1.6.0_linux-amd64.tar'
    },
    @{
        Reference = 'docker.io/library/mysql:8.0'
        ExpectedDigest = 'sha256:62fb722c78b24245ddff1796a0fcee4a49cc5b87e0aaaf20c92d1da9e0a2497b'
        FileName = 'mysql_8.0_linux-amd64.tar'
    }
)

$bundleName = "remote-ops-guacamole-poc-images-v$Version-linux-amd64.zip"
$bundlePath = Join-Path $OutputDirectory $bundleName
$outerManifestPath = Join-Path $OutputDirectory 'IMAGE-BUNDLE-MANIFEST.md'
$outerSumsPath = Join-Path $OutputDirectory 'IMAGE-BUNDLE-SHA256SUMS.txt'

New-Item -ItemType Directory -Path $ImageDirectory -Force | Out-Null
New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
foreach ($outputPath in @($bundlePath, $outerManifestPath, $outerSumsPath)) {
    if ((Test-Path -LiteralPath $outputPath) -and -not $Force) {
        throw "Output already exists; use -Force to replace: $outputPath"
    }
}

$toolRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-crane-" + $craneVersion)
New-Item -ItemType Directory -Path $toolRoot -Force | Out-Null
$craneArchive = Join-Path $toolRoot 'go-containerregistry_Windows_x86_64.tar.gz'
$craneChecksums = Join-Path $toolRoot 'checksums.txt'
$craneExe = Join-Path $toolRoot 'crane.exe'
$releaseBase = "https://github.com/google/go-containerregistry/releases/download/$craneVersion"

if (-not (Test-Path -LiteralPath $craneExe -PathType Leaf)) {
    & curl.exe -L --fail --silent --show-error "$releaseBase/go-containerregistry_Windows_x86_64.tar.gz" -o $craneArchive
    if ($LASTEXITCODE -ne 0) { throw 'Failed to download crane release archive' }
    & curl.exe -L --fail --silent --show-error "$releaseBase/checksums.txt" -o $craneChecksums
    if ($LASTEXITCODE -ne 0) { throw 'Failed to download crane release checksums' }
    $officialLine = Get-Content -LiteralPath $craneChecksums | Where-Object {
        $_ -match '  go-containerregistry_Windows_x86_64.tar.gz$'
    }
    $officialSha256 = ($officialLine -split '\s+')[0].ToLowerInvariant()
    $actualSha256 = (Get-FileHash -LiteralPath $craneArchive -Algorithm SHA256).Hash.ToLowerInvariant()
    if ($actualSha256 -ne $officialSha256 -or $actualSha256 -ne $craneArchiveSha256) {
        throw 'crane release archive checksum mismatch'
    }
    & tar.exe -xzf $craneArchive -C $toolRoot crane.exe
    if ($LASTEXITCODE -ne 0) { throw 'Failed to extract crane.exe' }
}

foreach ($image in $images) {
    $tarPath = Join-Path $ImageDirectory $image.FileName
    if (-not $ReuseExisting) {
        $remoteDigest = (& $craneExe digest --platform $platform $image.Reference).Trim()
        if ($LASTEXITCODE -ne 0 -or $remoteDigest -ne $image.ExpectedDigest) {
            throw "Registry digest changed for $($image.Reference); review before rebuilding"
        }
        if (Test-Path -LiteralPath $tarPath) {
            Remove-Item -LiteralPath $tarPath -Force
        }
        & $craneExe pull --platform $platform --format tarball $image.Reference $tarPath
        if ($LASTEXITCODE -ne 0) { throw "Failed to pull $($image.Reference)" }
    }
    if (-not (Test-Path -LiteralPath $tarPath -PathType Leaf)) {
        throw "Missing image archive: $tarPath"
    }
    & $craneExe validate --tarball $tarPath
    if ($LASTEXITCODE -ne 0) { throw "Invalid image archive: $tarPath" }

    $dockerManifest = ((& tar.exe -xOf $tarPath manifest.json) -join "`n") | ConvertFrom-Json
    if ($dockerManifest.Count -ne 1 -or $dockerManifest[0].RepoTags -notcontains $image.Reference) {
        throw "Unexpected RepoTags in $tarPath"
    }
    $configName = $dockerManifest[0].Config
    $config = ((& tar.exe -xOf $tarPath $configName) -join "`n") | ConvertFrom-Json
    if (("{0}/{1}" -f $config.os, $config.architecture) -ne $platform) {
        throw "Unexpected platform in $tarPath"
    }
}

$stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ("guacamole-image-bundle-" + [guid]::NewGuid().ToString('N'))
$stageImages = Join-Path $stageRoot 'images'
New-Item -ItemType Directory -Path $stageImages -Force | Out-Null

try {
    $sumLines = New-Object System.Collections.Generic.List[string]
    $manifestRows = New-Object System.Collections.Generic.List[string]
    foreach ($image in $images) {
        $sourceTar = Join-Path $ImageDirectory $image.FileName
        $destinationTar = Join-Path $stageImages $image.FileName
        Copy-Item -LiteralPath $sourceTar -Destination $destinationTar
        $fileHash = (Get-FileHash -LiteralPath $destinationTar -Algorithm SHA256).Hash.ToLowerInvariant()
        $sizeBytes = (Get-Item -LiteralPath $destinationTar).Length
        $sumLines.Add("$fileHash  images/$($image.FileName)")
        $manifestRows.Add("| ``$($image.Reference)`` | ``$($image.ExpectedDigest)`` | ``$platform`` | $sizeBytes | ``$fileHash`` |")
    }

    $generatedAt = [DateTime]::UtcNow.ToString('yyyy-MM-ddTHH:mm:ssZ')
    $manifestLines = @(
        '# IMAGE BUNDLE MANIFEST',
        '',
        "- Version: $Version",
        "- Generated at (UTC): $generatedAt",
        '- Task: P0-002 offline container images',
        "- Platform: $platform",
        "- Export tool: crane $($craneVersion.TrimStart('v'))",
        "- Export tool archive SHA-256: $craneArchiveSha256",
        '',
        '## Images',
        '',
        '| Reference | Registry digest at export | Platform | TAR bytes | TAR SHA-256 |',
        '|---|---|---|---:|---|',
        ($manifestRows -join [Environment]::NewLine),
        '',
        'The registry digest identifies the selected linux/amd64 manifest at export time.',
        'The TAR SHA-256 is the authoritative checksum for the Docker-load archive in this bundle.',
        'No credentials, environment files, logs, or company data are included.'
    )
    $manifestText = $manifestLines -join [Environment]::NewLine
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-MANIFEST.md'), $manifestText, $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-SHA256SUMS.txt'), (($sumLines -join "`n") + "`n"), $utf8NoBom)
    [System.IO.File]::WriteAllText($outerManifestPath, $manifestText, $utf8NoBom)

    if (Test-Path -LiteralPath $bundlePath) {
        Remove-Item -LiteralPath $bundlePath -Force
    }
    Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $bundlePath -CompressionLevel NoCompression
    $bundleHash = (Get-FileHash -LiteralPath $bundlePath -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText($outerSumsPath, "$bundleHash  $bundleName`n", $utf8NoBom)
}
finally {
    if (Test-Path -LiteralPath $stageRoot) {
        Remove-Item -LiteralPath $stageRoot -Recurse -Force
    }
}

Write-Host "WROTE: $bundlePath"
Write-Host "WROTE: $outerManifestPath"
Write-Host "WROTE: $outerSumsPath"
