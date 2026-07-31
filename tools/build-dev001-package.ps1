param(
    [Parameter(Mandatory = $true)]
    [string]$PreviousManifest,
    [string]$Version = '0.1.0-r4',
    [string]$OutputDirectory = '.\artifacts'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$manifestSource = (Resolve-Path $PreviousManifest).Path
$outputRoot = [System.IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
New-Item -ItemType Directory -Force -Path $outputRoot | Out-Null

$stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('dev001-package-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $stageRoot | Out-Null
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

$paths = @(
    Get-Content -LiteralPath $manifestSource -Encoding UTF8 | ForEach-Object {
        ($_ -split '\s+', 2)[1]
    }
)
$paths += @(
    'backend/Dockerfile',
    'deploy/dev/OFFLINE-IMAGES.md',
    'deploy/dev/build-offline-images.ps1',
    'deploy/dev/UBUNTU-24.04-RUNBOOK.md',
    'deploy/dev/scripts/ubuntu-preflight.sh',
    'deploy/dev/scripts/ubuntu-validate.sh',
    'deploy/dev/scripts/ubuntu-deploy.sh',
    'docs/tasks/DEV-001-IMG-Phase1-offline-images.md',
    'docs/development/DEV-001-IMG-static-validation-20260731.md',
    'docs/delivery/DELIVERY-TO-COMPANY.md',
    'docs/tasks/DEV-001-PKG-Phase1-consolidated-delivery.md',
    'docs/tasks/DEV-001-DEPLOY-Phase1-ubuntu-entrypoint.md',
    'tools/build-dev001-consolidated-package.ps1'
)
$paths = $paths | Sort-Object -Unique

foreach ($relativePath in $paths) {
    $sourcePath = Join-Path $repoRoot $relativePath
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
        throw "Missing package entry: $relativePath"
    }
    $destinationPath = Join-Path $stageRoot $relativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destinationPath) | Out-Null
    Copy-Item -LiteralPath $sourcePath -Destination $destinationPath -Force
}

foreach ($file in @(Get-ChildItem -LiteralPath $stageRoot -Recurse -File | Where-Object {
    $_.Extension -in @('.sh', '.yml', '.yaml', '.conf') -or $_.Name -eq '.env.example'
})) {
    $content = [System.IO.File]::ReadAllText($file.FullName)
    [System.IO.File]::WriteAllText($file.FullName, $content.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
}

$zipName = "DEV-001-Phase1-foundation-v$Version.zip"
$manifestName = "DEV-001-Phase1-foundation-v$Version.manifest.sha256"
$headName = "DEV-001-Phase1-foundation-v$Version.head.txt"
$zipPath = Join-Path $outputRoot $zipName
$manifestPath = Join-Path $outputRoot $manifestName
$headPath = Join-Path $outputRoot $headName

$manifestLines = Get-ChildItem -LiteralPath $stageRoot -File -Recurse | ForEach-Object {
    $relativePath = $_.FullName.Substring($stageRoot.Length + 1).Replace('\', '/')
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
    "$hash  $relativePath"
}
[System.IO.File]::WriteAllLines($manifestPath, $manifestLines, $utf8NoBom)
Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $zipPath -CompressionLevel Optimal -Force
$zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
[System.IO.File]::WriteAllText("$zipPath.sha256", "$zipHash  $zipName`n", $utf8NoBom)
[System.IO.File]::WriteAllText($headPath, ((git -C $repoRoot rev-parse HEAD).Trim() + "`n"), $utf8NoBom)

Write-Output "PACKAGE=$zipPath"
Write-Output "MANIFEST=$manifestPath"
Write-Output "ZIP_SHA256=$zipHash"
Write-Output "ENTRY_COUNT=$($paths.Count)"
Write-Output "STAGE=$stageRoot"
