[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version = '0.3.0-r1',
    [Parameter(Mandatory = $true)]
    [string]$ImageDirectory,
    [Parameter(Mandatory = $true)]
    [string]$ExtensionJar,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')]
    [string]$ImageTag,
    [string]$FrontendImage,
    [ValidateSet('FE-004', 'FE-005', 'FE-008', 'FE-009')]
    [string]$ReleaseFamily = 'FE-004',
    [string]$OutputDirectory = '.\artifacts'
)

$ErrorActionPreference = 'Stop'
if ($ReleaseFamily -eq 'FE-009' -and $Version -ne '0.7.0-r3') {
    throw 'FE-009 package version must be 0.7.0-r3'
}
if ($ReleaseFamily -in @('FE-005', 'FE-008', 'FE-009') -and [string]::IsNullOrWhiteSpace($FrontendImage)) {
    throw "$ReleaseFamily package requires the formal frontend image path"
}
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$outputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$imageRoot = (Resolve-Path (Join-Path $repoRoot $ImageDirectory)).Path
$jarPath = (Resolve-Path (Join-Path $repoRoot $ExtensionJar)).Path
$stageRoot = Join-Path ([IO.Path]::GetTempPath()) ('p2-003-package-' + [guid]::NewGuid().ToString('N'))
$manifestPath = Join-Path $stageRoot 'MANIFEST-SHA256.txt'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
Import-Module (Join-Path $PSScriptRoot 'P2ImageProvenance.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackageEnv.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackagePublish.psm1') -Force

function Copy-TrackedTree {
    param([string]$RelativeRoot)
    $files = @(git -C $repoRoot ls-files -- $RelativeRoot)
    if ($LASTEXITCODE -ne 0 -or $files.Count -eq 0) { throw "No tracked files under $RelativeRoot" }
    foreach ($relative in $files) {
        $source = Join-Path $repoRoot $relative
        $target = Join-Path $stageRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $source -Destination $target -Force
    }
}

function Copy-TrackedFile {
    param([string]$RelativePath, [string]$DestinationRelativePath = $RelativePath)
    $source = Join-Path $repoRoot $RelativePath
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing package entry: $RelativePath" }
    $target = Join-Path $stageRoot $DestinationRelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
    Copy-Item -LiteralPath $source -Destination $target -Force
}

function Copy-DocsByPattern {
    param([string]$RelativeRoot, [string]$Pattern, [string]$ExcludePattern = '')
    $root = Join-Path $repoRoot $RelativeRoot
    $matches = @(Get-ChildItem -LiteralPath $root -Recurse -File |
        Where-Object {
            $_.Name -like $Pattern -and
            ([string]::IsNullOrWhiteSpace($ExcludePattern) -or $_.Name -notlike $ExcludePattern)
        })
    if ($matches.Count -ne 1) { throw "Expected one documentation file matching $Pattern; found $($matches.Count)" }
    $relative = $matches[0].FullName.Substring($repoRoot.Length + 1)
    git -C $repoRoot ls-files --error-unmatch -- $relative | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Documentation match is not tracked: $RelativeRoot/$Pattern" }
    Copy-TrackedFile $relative
}

function Copy-TrackedFilesByPattern {
    param([string]$RelativeRoot, [string]$Pattern)
    $root = Join-Path $repoRoot $RelativeRoot
    $matches = @(Get-ChildItem -LiteralPath $root -Recurse -File |
        Where-Object { $_.Name -like $Pattern })
    if ($matches.Count -eq 0) { throw "Expected at least one tracked file matching $RelativeRoot/$Pattern" }
    foreach ($match in $matches) {
        $relative = $match.FullName.Substring($repoRoot.Length + 1)
        git -C $repoRoot ls-files --error-unmatch -- $relative | Out-Null
        if ($LASTEXITCODE -ne 0) { throw "Documentation match is not tracked: $relative" }
        Copy-TrackedFile $relative
    }
}

function Normalize-DeploymentText {
    param([string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    foreach ($file in $files) {
        $text = [IO.File]::ReadAllText($file.FullName)
        [IO.File]::WriteAllText($file.FullName, $text.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
    }
}

function Assert-NoCrlfDeploymentText {
    param([string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    foreach ($file in $files) {
        $bytes = [IO.File]::ReadAllBytes($file.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) { throw "CRLF in deployment file: $($file.FullName)" }
        }
    }
}

function Assert-ExtensionJarSourceCommit {
    param([string]$JarPath, [string]$SourceCommit)
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = $null
    try {
        $archive = [IO.Compression.ZipFile]::OpenRead($JarPath)
        $manifestEntry = @($archive.Entries | Where-Object { $_.FullName -ieq 'META-INF/MANIFEST.MF' })
        if ($manifestEntry.Count -ne 1) { throw 'Extension JAR source commit binding is invalid' }
        $reader = New-Object IO.StreamReader($manifestEntry[0].Open(), [Text.Encoding]::UTF8)
        try { $manifestText = $reader.ReadToEnd() } finally { $reader.Dispose() }
        $matches = [regex]::Matches($manifestText, '(?im)^RemoteOps-Source-Commit:[ \t\r]*([0-9a-f]{40})[ \t\r]*$')
        if ($matches.Count -ne 1 -or $matches[0].Groups[1].Value -ne $SourceCommit) {
            throw 'Extension JAR source commit binding is invalid'
        }
    }
    catch [System.IO.InvalidDataException] {
        throw 'Extension JAR source commit binding is invalid'
    }
    finally {
        if ($null -ne $archive) { $archive.Dispose() }
    }
}

New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot | Out-Null
try {
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve full source commit' }
    $worktreeChanges = @(git -C $repoRoot status --porcelain --untracked-files=all)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to inspect source worktree' }
    $unexpectedChanges = @($worktreeChanges | Where-Object {
        $line = [string]$_
        if ($line.Length -lt 3) { return $false }
        $path = $line.Substring(3).Replace('\', '/')
        # These are pre-existing local metadata/evidence files and are not package inputs.
        return ($path -ne 'skills-lock.json' -and $path -notlike '.agents/*' -and $path -notlike 'evidence/*')
    })
    if ($unexpectedChanges.Count -ne 0) {
        throw "Worktree is not frozen; commit or remove package-relevant changes: $($unexpectedChanges -join '; ')"
    }

    $imageSourceFile = Join-Path $imageRoot 'SOURCE-COMMIT.txt'
    if (-not (Test-Path -LiteralPath $imageSourceFile -PathType Leaf)) { throw 'Image SOURCE-COMMIT.txt is missing' }
    $imageSource = (Get-Content -Raw -LiteralPath $imageSourceFile).Trim()
    if ($imageSource -ne $sourceCommit) { throw "Image source commit $imageSource does not match $sourceCommit" }

    $manifestFile = Join-Path $imageRoot 'MANIFEST.json'
    $imageManifest = Get-Content -Raw -LiteralPath $manifestFile | ConvertFrom-Json
    if (-not [string]::IsNullOrWhiteSpace($FrontendImage) -and $FrontendImage -ne "remote-ops/frontend:$ImageTag") {
        throw 'FrontendImage must use the same ImageTag as API and Gateway'
    }
    Assert-P2ImageManifest -Entries @($imageManifest) -SourceCommit $sourceCommit `
        -ApiImage "remote-ops/api:$ImageTag" -GatewayImage "remote-ops/gateway:$ImageTag" -FrontendImage $FrontendImage `
        -ArchiveRoot $imageRoot -GitRepository $repoRoot

    Copy-TrackedTree 'backend'
    Copy-TrackedTree 'gateway'
    if (-not [string]::IsNullOrWhiteSpace($FrontendImage)) { Copy-TrackedTree 'frontend' }
    Copy-TrackedTree 'deploy/p2-003'
    Set-P2PackageImageTag -EnvPath (Join-Path $stageRoot 'deploy/p2-003/.env.example') -ImageTag $ImageTag
    Assert-P2PackageEnvImageManifest `
        -EnvPath (Join-Path $stageRoot 'deploy/p2-003/.env.example') -Entries @($imageManifest)
    Copy-DocsByPattern 'docs/adr' 'ADR-0034-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0035-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0036-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0038-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0041-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0042-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0043-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0045-*.md'
    Copy-DocsByPattern 'docs/adr' 'ADR-0046-*.md'
    if ($ReleaseFamily -in @('FE-005', 'FE-008')) {
        Copy-DocsByPattern 'docs/adr' 'ADR-0047-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0048-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0051-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0052-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0054-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0055-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0056-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0057-*.md'
    }
    elseif ($ReleaseFamily -eq 'FE-009') {
        Copy-DocsByPattern 'docs/adr' 'ADR-0061-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0062-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0064-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0058-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0060-*.md'
    }
    elseif (-not [string]::IsNullOrWhiteSpace($FrontendImage)) {
        Copy-DocsByPattern 'docs/adr' 'ADR-0047-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0048-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0049-*.md'
        Copy-DocsByPattern 'docs/adr' 'ADR-0050-*.md'
    }
    if ($ReleaseFamily -eq 'FE-009') {
        Copy-DocsByPattern 'docs/tasks' 'FE-009A-*.md'
        Copy-DocsByPattern 'docs/tasks' 'FE-009B-*.md'
        Copy-DocsByPattern 'docs/tasks' 'FE-009C-*.md'
        Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009-*.md'
        Copy-DocsByPattern 'docs/development' 'FE-009A-*.md'
        Copy-DocsByPattern 'docs/development' 'FE-009B-*.md'
        Copy-TrackedFilesByPattern 'docs/development' 'FE-009C-*.md'
        Copy-DocsByPattern 'docs/reports' 'FE-009A-*.md'
        Copy-DocsByPattern 'docs/reports' 'FE-009B-*.md'
        Copy-DocsByPattern 'docs/reports' 'FE-009C-*.md'
        Copy-DocsByPattern 'docs/reports' 'FE-009-*.md'
    }
    else {
        Copy-DocsByPattern 'docs/tasks' 'P2-003A-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003B-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003C-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003D-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003E-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003F-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003G-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003H-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003I-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003J-*.md'
        Copy-DocsByPattern 'docs/tasks' 'P2-003K-*.md'
        # Keep source text ASCII-only here: Windows PowerShell 5.1 can decode a
        # UTF-8 script's non-ASCII path literal using the active legacy code page.
        if ($ReleaseFamily -notin @('FE-005', 'FE-008')) {
            Copy-DocsByPattern 'docs/development' 'P2-003F-*.md'
        }
        if ($ReleaseFamily -eq 'FE-005') {
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-005-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-005A-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-006-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007B-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007C-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007D-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007E-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-005-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-005A-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-006-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007B-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007C-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007D-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007E-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-005-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-005A-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-006-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-007B-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-007C-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-007D-*.md'
            Copy-DocsByPattern 'docs/reports' 'FE-007E-*.md'
        }
        elseif ($ReleaseFamily -eq 'FE-008') {
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-005-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-005A-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-006-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007B-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007C-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007D-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-007E-*.md'
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-008-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-005-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-005A-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-006-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007B-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007C-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007D-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-007E-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-008-company-ai-runbook.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-005-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-005A-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-006-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-007B-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-007C-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-007D-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-007E-*.md'
            Copy-TrackedFilesByPattern 'docs/reports' 'FE-008-*.md'
        }
        elseif (-not [string]::IsNullOrWhiteSpace($FrontendImage)) {
            Copy-TrackedFilesByPattern 'docs/tasks' 'FE-004*.md'
            # FE-004 has one authoritative company entry point; do not ship the
            # historical P2-003 runbook as a competing deployment instruction.
            Copy-DocsByPattern 'docs/development' 'FE-004-*.md' 'FE-004-r1*'
            Copy-DocsByPattern 'docs/development' 'FE-004C-*.md'
            Copy-DocsByPattern 'docs/development' 'FE-004D-*.md'
            Copy-DocsByPattern 'docs/delivery' 'FE-004-DELIVERY-TO-COMPANY.md'
            Copy-DocsByPattern 'docs/reports' 'FE-004-*.md'
        }
        else {
            Copy-TrackedFile 'docs/delivery/P2-003-DELIVERY-TO-COMPANY.md'
        }
    }

    $imageStage = Join-Path $stageRoot 'deploy/p2-003/offline-images'
    New-Item -ItemType Directory -Force -Path $imageStage | Out-Null
    foreach ($file in Get-ChildItem -LiteralPath $imageRoot -File) {
        if ($file.Extension -eq '.zip') { throw 'Nested ZIP is forbidden in P2-003 package' }
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $imageStage $file.Name) -Force
    }

    $extensionTarget = Join-Path $stageRoot 'extensions/remote-ops-guacamole.jar'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $extensionTarget) | Out-Null
    Copy-Item -LiteralPath $jarPath -Destination $extensionTarget -Force
    Assert-ExtensionJarSourceCommit -JarPath $extensionTarget -SourceCommit $sourceCommit
    $jarSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $extensionTarget).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $stageRoot 'extensions/remote-ops-guacamole.jar.sha256'), "$jarSha  remote-ops-guacamole.jar`n", [Text.Encoding]::ASCII)

    [IO.File]::WriteAllText((Join-Path $stageRoot 'SOURCE-COMMIT.txt'), "$sourceCommit`n", [Text.Encoding]::ASCII)
    $fe009cManualRelative = ''
    if ($ReleaseFamily -eq 'FE-009') {
        $fe009cManuals = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs/development') -Filter 'FE-009C-*.md' -File |
            Where-Object { [IO.File]::ReadAllText($_.FullName) -match 'FE009C_COMPANY_ENTRY=YES' })
        if ($fe009cManuals.Count -ne 1) { throw 'FE-009C company entry manual must be unique' }
        $fe009cManualRelative = $fe009cManuals[0].FullName.Substring($repoRoot.Length + 1).Replace('\', '/')
    }
    $readme = @(
        $(if ([string]::IsNullOrWhiteSpace($FrontendImage)) { "# P2-003 Remote Ops delivery v$Version" } elseif ($ReleaseFamily -eq 'FE-005') { "# FE-005 Remote Ops delivery v$Version" } elseif ($ReleaseFamily -eq 'FE-008') { "# FE-008 Phase 3 trial delivery v$Version" } elseif ($ReleaseFamily -eq 'FE-009') { "# FE-009 controlled pilot delivery v$Version" } else { "# FE-004 Remote Ops delivery v$Version" }),
        '',
        $(if ($ReleaseFamily -eq 'FE-009') { 'ReleaseFamily: FE-009' } else { '' }),
        $(if ($ReleaseFamily -eq 'FE-009') { 'Package-Version: 0.7.0-r3' } else { '' }),
        "Source Git commit: $sourceCommit",
        'Images are linux/amd64 offline TARs; Ubuntu does not pull or build images.',
        'Guacamole 1.6.0 remains on its separately versioned MySQL 8.0 compatibility boundary.',
        'The extension JAR, catalog, CA and all secrets are checked by preflight and are controlled company inputs.',
        $(if ([string]::IsNullOrWhiteSpace($FrontendImage)) { 'Company Ubuntu execution: read docs/delivery/P2-003-DELIVERY-TO-COMPANY.md, then run the deploy script.' } elseif ($ReleaseFamily -eq 'FE-005') { 'Company Ubuntu execution: read docs/development/FE-007E-*.md first (the current r11 runtime-fallback and browser-verification entry), then the FE-007D/FE-007C/FE-007B/FE-005/FE-005A/FE-006 supporting runbooks; FE-007/FE-007A are historical only.' } elseif ($ReleaseFamily -eq 'FE-008') { 'Company Ubuntu execution: read docs/development/FE-008-company-ai-runbook.md first, then the FE-007E runtime baseline and supporting FE-005/FE-006 runbooks; FE-007/FE-007A are historical only.' } elseif ($ReleaseFamily -eq 'FE-009') { "Company Ubuntu execution: read $fe009cManualRelative first; it is the only FE-009C company entry. FE-009A/FE-009B are supporting history, and FE-010 is excluded." } else { 'Company Ubuntu execution: read docs/delivery/FE-004-DELIVERY-TO-COMPANY.md, then run the deploy script.' }),
        $(if ($ReleaseFamily -eq 'FE-005') { 'Company FE-007E expiry cleanup, old-ticket isolation, worker-only sync, failed-lease UX and FE-006 browser evidence remain COMPANY_PENDING until the current runbook is executed; r10 is historical evidence.' } elseif ($ReleaseFamily -eq 'FE-008') { 'Company FE-008 browser baseline, admin dashboard filter matrix and 2-3 representative-user pilot remain COMPANY_PENDING until the current runbook is executed.' } elseif ($ReleaseFamily -eq 'FE-009') { 'FE-009C local gates and package contract are being prepared; MySQL/Java/Compose/Guacamole/browser/rollback and company evidence remain COMPANY_PENDING. FE-010 is deferred and is not included.' } elseif ([string]::IsNullOrWhiteSpace($FrontendImage)) { 'Company browser/Guacamole evidence is PENDING until P2-003E is executed.' } else { 'Company browser/Guacamole evidence is PENDING until the current frontend company runbook is executed.' }),
        'Do not add real credentials, hospital data, IPs, tokens, certificates or runtime logs to this package.'
    ) -join [Environment]::NewLine
    [IO.File]::WriteAllText((Join-Path $stageRoot 'P2-003-DELIVERY-README.md'), $readme, $utf8NoBom)

    Normalize-DeploymentText $stageRoot
    Assert-NoCrlfDeploymentText $stageRoot
    $manifestRows = Get-ChildItem -LiteralPath $stageRoot -File -Recurse |
        Where-Object { $_.FullName -ne $manifestPath } |
        ForEach-Object {
            $relative = $_.FullName.Substring($stageRoot.Length + 1).Replace('\', '/')
            $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
            "$hash  $relative"
        } | Sort-Object
    [IO.File]::WriteAllLines($manifestPath, $manifestRows, $utf8NoBom)

    $bundleName = if ([string]::IsNullOrWhiteSpace($FrontendImage)) { "P2-003-remote-ops-v$Version.zip" } elseif ($ReleaseFamily -eq 'FE-005') { "FE-005-remote-ops-v$Version.zip" } elseif ($ReleaseFamily -eq 'FE-008') { "FE-008-remote-ops-v$Version.zip" } elseif ($ReleaseFamily -eq 'FE-009') { "FE-009-remote-ops-v$Version.zip" } else { "FE-004-remote-ops-v$Version.zip" }
    $validator = Join-Path $repoRoot 'tools/validate-delivery-package.ps1'
    if (-not (Test-Path -LiteralPath $validator -PathType Leaf)) {
        throw 'Delivery package validator is unavailable'
    }
    $published = Publish-P2ValidatedPackage -ContentRoot $stageRoot -OutputRoot $outputRoot `
        -BundleName $bundleName -ValidatorPath $validator
    $bundlePath = $published.BundlePath
    $bundleSha = $published.BundleSha
    Write-Output "RESULT: PASS"
    Write-Output "BUNDLE=$bundlePath"
    Write-Output "SHA256=$bundleSha"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "MANIFEST_ENTRIES=$($manifestRows.Count)"
} finally {
    if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
}
