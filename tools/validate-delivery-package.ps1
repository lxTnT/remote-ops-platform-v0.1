[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ZipPath
)

$ErrorActionPreference = 'Stop'
$zip = (Resolve-Path -LiteralPath $ZipPath).Path
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('delivery-package-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp
    $textFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or $_.Name -like '*.env.example'
    })
    $crlfFiles = @()
    foreach ($textFile in $textFiles) {
        $bytes = [System.IO.File]::ReadAllBytes($textFile.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                $crlfFiles += $textFile.FullName
                break
            }
        }
    }
    if ($crlfFiles.Count -gt 0) {
        throw "Delivery ZIP contains CRLF deployment text files: $($crlfFiles -join ', ')"
    }
    $nestedZips = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '*.zip')
    if ($nestedZips.Count -gt 0) {
        throw "Delivery ZIP contains nested ZIP files: $($nestedZips.FullName -join ', ')"
    }

    $forbiddenProjectDocs = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | Where-Object {
        $_.FullName.Substring($tmp.Length + 1).Replace('\', '/') -like 'docs/project/*'
    })
    if ($forbiddenProjectDocs.Count -gt 0) {
        throw "Delivery ZIP contains forbidden docs/project files: $($forbiddenProjectDocs.Name -join ', ')"
    }

    $sourceFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'SOURCE-COMMIT.txt')
    if ($sourceFiles.Count -lt 1) { throw 'Delivery ZIP must contain SOURCE-COMMIT.txt' }
    $sourceCommits = @($sourceFiles | ForEach-Object { (Get-Content -Raw -LiteralPath $_.FullName).Trim() })
    if (@($sourceCommits | Where-Object { $_ -notmatch '^[0-9a-fA-F]{40}$' }).Count -gt 0) {
        throw 'Every SOURCE-COMMIT.txt must contain a full Git SHA'
    }
    $sourceCommit = [string]$sourceCommits[0]
    if (@($sourceCommits | Where-Object { $_ -ne $sourceCommit }).Count -gt 0) {
        throw 'SOURCE-COMMIT.txt values are inconsistent'
    }

    $manifestFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'MANIFEST.json')
    if ($manifestFiles.Count -ne 1) { throw 'Delivery ZIP must contain exactly one image MANIFEST.json' }
    $imageManifest = Get-Content -Raw -LiteralPath $manifestFiles[0].FullName | ConvertFrom-Json
    $expectedImages = @(
        'remote-ops/api:p2-003d',
        'remote-ops/gateway:p2-003d',
        'mysql:8.4',
        'mysql:8.0',
        'guacamole/guacamole:1.6.0',
        'guacamole/guacd:1.6.0'
    )
    $actualImages = @($imageManifest | ForEach-Object { [string]$_.image })
    if ((Compare-Object $expectedImages $actualImages).Count -ne 0) {
        throw 'Delivery ZIP image Manifest set mismatch'
    }
    foreach ($entry in $imageManifest) {
        if ([string]$entry.source_commit -ne $sourceCommit) {
            throw "Image Manifest source commit mismatch for $($entry.image)"
        }
        $archive = Join-Path $manifestFiles[0].DirectoryName ([string]$entry.archive)
        if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) {
            throw "Image archive missing from Delivery ZIP: $($entry.archive)"
        }
    }

    $jarFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'remote-ops-guacamole.jar')
    $jarHashFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'remote-ops-guacamole.jar.sha256')
    if ($jarFiles.Count -ne 1 -or $jarHashFiles.Count -ne 1) {
        throw 'Delivery ZIP must contain the extension JAR and its SHA-256 file'
    }
    $declaredJarHash = ((Get-Content -Raw -LiteralPath $jarHashFiles[0].FullName).Trim() -split '\s+')[0].ToLowerInvariant()
    $actualJarHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarFiles[0].FullName).Hash.ToLowerInvariant()
    if ($declaredJarHash -ne $actualJarHash) { throw 'Guacamole extension JAR checksum mismatch' }

    Write-Output "RESULT: PASS"
    Write-Output "DEPLOYMENT_TEXT_FILE_COUNT=$($textFiles.Count)"
    Write-Output 'CRLF_DEPLOYMENT_TEXT_FILE_COUNT=0'
    Write-Output 'NESTED_ZIP_COUNT=0'
    Write-Output 'SOURCE_COMMIT_BINDING=PASS'
    Write-Output "SOURCE_COMMIT_FILE_COUNT=$($sourceFiles.Count)"
    Write-Output 'EXTENSION_JAR_SHA256=PASS'
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force
}
