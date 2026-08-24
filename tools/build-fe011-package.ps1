[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version = '0.8.0-r2',
    [Parameter(Mandatory = $true)]
    [string]$ImageDirectory,
    [Parameter(Mandatory = $true)]
    [string]$ExtensionJar,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')]
    [string]$ImageTag,
    [Parameter(Mandatory = $true)]
    [string]$FrontendImage,
    [string]$OutputDirectory = '.\artifacts'
)

$ErrorActionPreference = 'Stop'
if ($Version -ne '0.8.0-r2') { throw 'FE-011 package version must be 0.8.0-r2' }
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$outputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$imageRoot = (Resolve-Path (Join-Path $repoRoot $ImageDirectory)).Path
$jarPath = (Resolve-Path (Join-Path $repoRoot $ExtensionJar)).Path
$stageRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe011-package-' + [guid]::NewGuid().ToString('N'))
$manifestPath = Join-Path $stageRoot 'MANIFEST-SHA256.txt'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
Import-Module (Join-Path $PSScriptRoot 'P2ImageProvenance.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackageEnv.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackagePublish.psm1') -Force

function Copy-TrackedTree([string]$RelativeRoot) {
    $files = @(git -C $repoRoot ls-files -- $RelativeRoot)
    if ($LASTEXITCODE -ne 0 -or $files.Count -eq 0) { throw "No tracked files under $RelativeRoot" }
    foreach ($relative in $files) {
        $source = Join-Path $repoRoot $relative
        $target = Join-Path $stageRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -LiteralPath $source -Destination $target -Force
    }
}

function Copy-TrackedFile([string]$RelativePath, [string]$DestinationRelativePath = $RelativePath) {
    $source = Join-Path $repoRoot $RelativePath
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing package entry: $RelativePath" }
    git -C $repoRoot -c core.quotePath=false ls-files --error-unmatch -- $RelativePath | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Package entry is not tracked: $RelativePath" }
    $target = Join-Path $stageRoot $DestinationRelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
    Copy-Item -LiteralPath $source -Destination $target -Force
}

function Copy-Fe011Docs {
    $paths = @(git -C $repoRoot -c core.quotePath=false ls-files | Where-Object {
        $_ -like 'docs/tasks/FE-011*' -or
        $_ -like 'docs/adr/ADR-0065*' -or
        $_ -like 'docs/development/FE-011*' -or
        $_ -like 'docs/reports/FE-011*'
    })
    if ($paths.Count -eq 0) { throw 'FE-011 documentation is missing from the tracked source' }
    foreach ($relative in $paths) { Copy-TrackedFile $relative }
}

function Assert-Fe011Docs([string]$Root) {
    foreach ($pattern in @(
        'docs/tasks/FE-011-*.md',
        'docs/adr/ADR-0065-*.md',
        'docs/development/FE-011-*.md',
        'docs/reports/FE-011-*.md'
    )) {
        $matches = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
            $_.FullName.Substring($Root.Length + 1).Replace('\', '/') -like $pattern
        })
        if ($matches.Count -eq 0) { throw "FE-011 package documentation is missing: $pattern" }
    }
}

function Normalize-DeploymentText([string]$Root) {
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or
        $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    foreach ($file in $files) {
        $text = [IO.File]::ReadAllText($file.FullName)
        [IO.File]::WriteAllText($file.FullName, $text.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
    }
}

function Assert-NoCrlfDeploymentText([string]$Root) {
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or
        $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    foreach ($file in $files) {
        $bytes = [IO.File]::ReadAllBytes($file.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                throw "CRLF in deployment file: $($file.FullName)"
            }
        }
    }
}

function Assert-Utf8LfManifest([string]$Path) {
    $bytes = [IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xef -and $bytes[1] -eq 0xbb -and $bytes[2] -eq 0xbf) {
        throw "UTF-8 BOM in package Manifest: $Path"
    }
    for ($index = 1; $index -lt $bytes.Length; $index++) {
        if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
            throw "CRLF in package Manifest: $Path"
        }
    }
    $strictUtf8 = New-Object System.Text.UTF8Encoding($false, $true)
    try { $null = $strictUtf8.GetString($bytes) }
    catch { throw "Manifest is not valid UTF-8: $Path" }
}

function Assert-ExtensionJarSourceCommit([string]$Path, [string]$SourceCommit) {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = $null
    try {
        $archive = [IO.Compression.ZipFile]::OpenRead($Path)
        $entry = @($archive.Entries | Where-Object { $_.FullName -ieq 'META-INF/MANIFEST.MF' })
        if ($entry.Count -ne 1) { throw 'Extension JAR source commit binding is invalid' }
        $reader = New-Object IO.StreamReader($entry[0].Open(), [Text.Encoding]::UTF8)
        try { $manifest = $reader.ReadToEnd() } finally { $reader.Dispose() }
        $matches = [regex]::Matches($manifest, '(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$')
        if ($matches.Count -ne 1 -or $matches[0].Groups[1].Value -ne $SourceCommit) {
            throw 'Extension JAR source commit binding is invalid'
        }
    }
    finally {
        if ($null -ne $archive) { $archive.Dispose() }
    }
}

New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot | Out-Null
try {
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve full source commit' }
    $changes = @(git -C $repoRoot status --porcelain --untracked-files=all | Where-Object {
        $line = [string]$_
        if ($line.Length -lt 3) { return $false }
        $path = $line.Substring(3).Replace('\', '/')
        $path -ne 'skills-lock.json' -and $path -notlike '.agents/*' -and $path -notlike 'evidence/*'
    })
    if ($changes.Count -ne 0) { throw "Worktree is not frozen: $($changes -join '; ')" }

    $imageSource = (Get-Content -Raw (Join-Path $imageRoot 'SOURCE-COMMIT.txt')).Trim()
    if ($imageSource -ne $sourceCommit) { throw "Image source commit $imageSource does not match $sourceCommit" }
    $manifestFile = Join-Path $imageRoot 'MANIFEST.json'
    $imageManifest = Get-Content -Raw $manifestFile | ConvertFrom-Json
    $expectedFrontend = "remote-ops/frontend:$ImageTag"
    if ($FrontendImage -ne $expectedFrontend) { throw 'FrontendImage must use the same ImageTag as API and Gateway' }
    Assert-P2ImageManifest -Entries @($imageManifest) -SourceCommit $sourceCommit `
        -ApiImage "remote-ops/api:$ImageTag" -GatewayImage "remote-ops/gateway:$ImageTag" `
        -FrontendImage $FrontendImage -ArchiveRoot $imageRoot -GitRepository $repoRoot

    Copy-TrackedTree 'backend'
    Copy-TrackedTree 'gateway'
    Copy-TrackedTree 'frontend'
    Copy-TrackedTree 'deploy/p2-003'
    Set-P2PackageImageTag -EnvPath (Join-Path $stageRoot 'deploy/p2-003/.env.example') -ImageTag $ImageTag
    Assert-P2PackageEnvImageManifest -EnvPath (Join-Path $stageRoot 'deploy/p2-003/.env.example') -Entries @($imageManifest)
    Copy-Fe011Docs
    Assert-Fe011Docs $stageRoot

    $imageStage = Join-Path $stageRoot 'deploy/p2-003/offline-images'
    New-Item -ItemType Directory -Force -Path $imageStage | Out-Null
    foreach ($file in Get-ChildItem -LiteralPath $imageRoot -File) {
        if ($file.Extension -eq '.zip') { throw 'Nested ZIP is forbidden in FE-011 package' }
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $imageStage $file.Name) -Force
    }

    $jarTarget = Join-Path $stageRoot 'extensions/remote-ops-guacamole.jar'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $jarTarget) | Out-Null
    Copy-Item -LiteralPath $jarPath -Destination $jarTarget -Force
    Assert-ExtensionJarSourceCommit $jarTarget $sourceCommit
    $jarSha = (Get-FileHash -Algorithm SHA256 $jarTarget).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $stageRoot 'extensions/remote-ops-guacamole.jar.sha256'), "$jarSha  remote-ops-guacamole.jar`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $stageRoot 'SOURCE-COMMIT.txt'), "$sourceCommit`n", [Text.Encoding]::ASCII)

    $companyGuide = @(Get-ChildItem -LiteralPath (Join-Path $stageRoot 'docs/development') -File |
        Where-Object { $_.Name -like 'FE-011-*.md' } | Select-Object -First 1)
    if ($companyGuide.Count -ne 1) { throw 'FE-011 company delivery guide is missing from the package stage' }
    $companyGuideRelative = $companyGuide[0].FullName.Substring($stageRoot.Length + 1).Replace('\', '/')

    $readme = @(
        '# FE-011 Remote Ops frontend redesign delivery v0.8.0-r2',
        '',
        'ReleaseFamily: FE-011',
        'Package-Version: 0.8.0-r2',
        "Source Git commit: $sourceCommit",
        'Images are linux/amd64 offline TARs; the company Ubuntu host must not pull or build images.',
        'This package contains the FE-011 Vue frontend redesign plus the complete runtime baseline required to deploy it.',
        'Backend, Gateway, database, Guacamole, lease, permission and PVE semantics are inherited; FE-011 changes frontend presentation and interaction only.',
        "Company execution entry: read $companyGuideRelative first. It is the only FE-011 company entry.",
        'Do not add real credentials, hospital data, IPs, tokens, certificates or runtime logs to this package.',
        'Company browser, representative-user, runtime and rollback evidence remain COMPANY_PENDING until the entry manual is executed.'
    ) -join "`n"
    [IO.File]::WriteAllText((Join-Path $stageRoot 'P2-003-DELIVERY-README.md'), "$readme`n", $utf8NoBom)

    Normalize-DeploymentText $stageRoot
    Assert-NoCrlfDeploymentText $stageRoot
    $rows = Get-ChildItem -LiteralPath $stageRoot -Recurse -File |
        Where-Object { $_.FullName -ne $manifestPath } |
        ForEach-Object {
            $relative = $_.FullName.Substring($stageRoot.Length + 1).Replace('\', '/')
            "$((Get-FileHash -Algorithm SHA256 $_.FullName).Hash.ToLowerInvariant())  $relative"
        } | Sort-Object
    [IO.File]::WriteAllText($manifestPath, (($rows -join "`n") + "`n"), $utf8NoBom)
    Assert-Utf8LfManifest $manifestPath

    $validator = Join-Path $repoRoot 'tools/validate-delivery-package.ps1'
    $published = Publish-P2ValidatedPackage -ContentRoot $stageRoot -OutputRoot $outputRoot `
        -BundleName 'FE-011-remote-ops-v0.8.0-r2.zip' -ValidatorPath $validator
    Write-Output 'RESULT: PASS'
    Write-Output "BUNDLE=$($published.BundlePath)"
    Write-Output "SHA256=$($published.BundleSha)"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "MANIFEST_ENTRIES=$($rows.Count)"
}
finally {
    if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
}
