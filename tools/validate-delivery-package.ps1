[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ZipPath
)

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'P2ImageProvenance.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackageEnv.psm1') -Force
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$zip = (Resolve-Path -LiteralPath $ZipPath).Path
$isFe009Package = [IO.Path]::GetFileName($zip) -match '^FE-009-remote-ops-v[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+\.zip$'
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('delivery-package-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp
    $textFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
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

    if ($isFe009Package) {
        $packageFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | ForEach-Object {
            [pscustomobject]@{
                File = $_
                Relative = $_.FullName.Substring($tmp.Length + 1).Replace('\', '/')
            }
        })
        $forbiddenFe009 = @($packageFiles | Where-Object {
            $_.Relative -match '^evidence/' -or
            $_.Relative -match '^docs/(project|knowledge-base)/' -or
            $_.Relative -match '^docs/(tasks|development|reports)/FE-00[4-8]' -or
            $_.Relative -match '^docs/(tasks|development)/P2-003' -or
            $_.Relative -match '^docs/(tasks|development|reports)/FE-010' -or
            $_.Relative -match '^docs/adr/ADR-0059-'
        })
        if ($forbiddenFe009.Count -gt 0) {
            throw "FE-009 package contains excluded historical/FE-010 entries: $($forbiddenFe009.Relative -join ', ')"
        }

        $requiredFe009 = @(
            'docs/tasks/FE-009-*.md',
            'docs/development/FE-009-*.md',
            'docs/reports/FE-009-*.md',
            'docs/adr/ADR-0058-*.md',
            'docs/adr/ADR-0060-*.md',
            'P2-003-DELIVERY-README.md'
        )
        foreach ($pattern in $requiredFe009) {
            $matches = @($packageFiles | Where-Object {
                $candidate = $_.Relative
                $candidate -like $pattern
            })
            if ($matches.Count -ne 1) {
                throw "FE-009 package must contain exactly one $pattern (found $($matches.Count))"
            }
        }
        $readme = $packageFiles | Where-Object { $_.Relative -eq 'P2-003-DELIVERY-README.md' }
        $readmeText = Get-Content -Raw -LiteralPath $readme.File.FullName
        if ($readmeText -notmatch 'FE-009-.{1,64}\.md' -or
            $readmeText -notmatch 'FE-009 controlled pilot' -or
            $readmeText -notmatch 'FE-010.*not included') {
            throw 'FE-009 package README must identify the FE-009 runbook as the only entry and exclude FE-010'
        }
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
    Assert-P2ImageManifest -Entries @($imageManifest) -SourceCommit $sourceCommit `
        -ArchiveRoot $manifestFiles[0].DirectoryName -GitRepository $repoRoot
    $envFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '.env.example')
    if ($envFiles.Count -ne 1) { throw 'Delivery ZIP must contain exactly one .env.example' }
    Assert-P2PackageEnvImageManifest -EnvPath $envFiles[0].FullName -Entries @($imageManifest)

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
