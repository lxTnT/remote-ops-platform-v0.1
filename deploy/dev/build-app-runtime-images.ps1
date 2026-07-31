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
$stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('app-runtime-images-' + [guid]::NewGuid().ToString('N'))
$apiImage = "remote-ops/api:$Version"
$dockerfilePath = Join-Path $repoRoot 'backend\Dockerfile'
$images = @(
    @{ Reference = 'mysql:8.4'; FileName = 'mysql-8.4.tar' },
    @{ Reference = $apiImage; FileName = "api-$Version.tar" }
)
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot | Out-Null
try {
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve source Git commit' }
    $trackedChanges = @(git -C $repoRoot status --porcelain --untracked-files=no)
    if ($trackedChanges.Count -ne 0) { throw 'Tracked source changes are present; commit before building images' }
    docker info | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Docker daemon is unavailable' }
    docker pull --platform linux/amd64 mysql:8.4
    if ($LASTEXITCODE -ne 0) { throw 'Failed to pull mysql:8.4' }
    docker build --platform linux/amd64 --file $dockerfilePath --label "org.opencontainers.image.revision=$sourceCommit" --tag $apiImage $repoRoot
    if ($LASTEXITCODE -ne 0) { throw "Failed to build $apiImage" }
    $details = (docker image inspect $apiImage | ConvertFrom-Json)[0]
    if ([string]$details.Config.Labels.'org.opencontainers.image.revision' -ne $sourceCommit) { throw 'API image source label mismatch' }
    $sumLines = New-Object System.Collections.Generic.List[string]
    foreach ($image in $images) {
        $platform = (docker image inspect $image.Reference --format '{{.Os}}/{{.Architecture}}').Trim()
        if ($platform -ne 'linux/amd64') { throw "Unexpected platform for $($image.Reference): $platform" }
        $tarPath = Join-Path $stageRoot $image.FileName
        docker save --output $tarPath $image.Reference
        if ($LASTEXITCODE -ne 0) { throw "Failed to export $($image.Reference)" }
        $sumLines.Add("$((Get-FileHash -Algorithm SHA256 -LiteralPath $tarPath).Hash.ToLowerInvariant())  $($image.FileName)")
    }
    $manifest = @(
        '# APPLICATION RUNTIME IMAGE BUNDLE', '',
        "- Version: $Version", '- Platform: linux/amd64',
        "- Source Git commit: $sourceCommit", '',
        '| Reference | Platform | TAR SHA-256 |', '|---|---|---|',
        '| ``mysql:8.4`` | ``linux/amd64`` | see IMAGE-BUNDLE-SHA256SUMS.txt |',
        "| ``$apiImage`` | ``linux/amd64`` | see IMAGE-BUNDLE-SHA256SUMS.txt |", '',
        'No credentials, .env files, logs, hospital data, or company environment data are included.'
    ) -join "`n"
    [IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-BUNDLE-MANIFEST.md'), $manifest, $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-BUNDLE-SHA256SUMS.txt'), (($sumLines -join "`n") + "`n"), $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $stageRoot 'IMAGE-BUNDLE-SOURCE-COMMIT.txt'), "$sourceCommit`n", $utf8NoBom)
    $bundleName = "remote-ops-platform-app-images-v$Version-linux-amd64.zip"
    $bundlePath = Join-Path $outputRoot $bundleName
    Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $bundlePath -CompressionLevel NoCompression -Force
    $bundleHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundlePath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $outputRoot 'APP-IMAGE-BUNDLE-SHA256SUMS.txt'), "$bundleHash  $bundleName`n", $utf8NoBom)
    Write-Output "BUNDLE=$bundlePath"; Write-Output "SHA256=$bundleHash"; Write-Output "SOURCE_COMMIT=$sourceCommit"
} finally {
    if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
}
