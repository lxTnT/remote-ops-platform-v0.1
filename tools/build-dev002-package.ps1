[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version = '0.2.0-r2',
    [string]$ImagePackage = '',
    [string]$OutputDirectory = '.\artifacts',
    [string]$AlembicHead = '20260801_0009'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$outputRoot = [System.IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('dev002-package-' + [guid]::NewGuid().ToString('N'))
$imageExtract = "$stageRoot-image-extract"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

if ([string]::IsNullOrWhiteSpace($ImagePackage)) {
    throw "DEV-002 packaging requires an explicit -ImagePackage path for the linux/amd64 image bundle; no default is used to prevent accidental reuse of a P1 image package."
}
$imageZip = (Resolve-Path (Join-Path $repoRoot $ImagePackage)).Path

function Copy-TrackedTree {
    param([string]$RelativeRoot)

    $trackedFiles = @(git -C $repoRoot ls-files -- $RelativeRoot)
    if ($LASTEXITCODE -ne 0 -or $trackedFiles.Count -eq 0) {
        throw "No tracked package files found under $RelativeRoot"
    }
    foreach ($relativePath in $trackedFiles) {
        $sourcePath = Join-Path $repoRoot $relativePath
        $destinationPath = Join-Path $stageRoot $relativePath
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destinationPath) | Out-Null
        Copy-Item -LiteralPath $sourcePath -Destination $destinationPath -Force
    }
}

function Copy-TrackedFile {
    param([string]$RelativePath)

    $sourcePath = Join-Path $repoRoot $RelativePath
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) {
        throw "Missing package entry: $RelativePath"
    }
    $destinationPath = Join-Path $stageRoot $RelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destinationPath) | Out-Null
    Copy-Item -LiteralPath $sourcePath -Destination $destinationPath -Force
}

function Copy-TrackedFileByNameTo {
    param(
        [string]$NamePattern,
        [string]$DestinationRelativePath
    )

    $matches = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs') -Recurse -File | Where-Object { $_.Name -like $NamePattern })
    if ($matches.Count -ne 1) {
        throw "Expected exactly one tracked documentation file matching $NamePattern; found $($matches.Count)"
    }
    $destinationPath = Join-Path $stageRoot $DestinationRelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $destinationPath) | Out-Null
    Copy-Item -LiteralPath $matches[0].FullName -Destination $destinationPath -Force
}

function Normalize-ShellScriptsToLf {
    param([string]$Root)

    foreach ($shellScript in @(Get-ChildItem -LiteralPath $Root -Recurse -File -Filter '*.sh')) {
        $content = [System.IO.File]::ReadAllText($shellScript.FullName)
        $normalized = $content.Replace("`r`n", "`n").Replace("`r", "`n")
        [System.IO.File]::WriteAllText($shellScript.FullName, $normalized, $utf8NoBom)
    }
}

function Normalize-DeploymentTextFilesToLf {
    param([string]$Root)

    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf') -or $_.Name -eq '.env.example'
    })
    foreach ($file in $files) {
        $content = [System.IO.File]::ReadAllText($file.FullName)
        [System.IO.File]::WriteAllText($file.FullName, $content.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
    }
}

function Assert-ShellScriptsUseLf {
    param([string]$Root)

    foreach ($shellScript in @(Get-ChildItem -LiteralPath $Root -Recurse -File -Filter '*.sh')) {
        $bytes = [System.IO.File]::ReadAllBytes($shellScript.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                throw "Shell script contains CRLF line endings: $($shellScript.FullName)"
            }
        }
    }
}

New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot, $imageExtract | Out-Null
try {
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') {
        throw 'Unable to resolve source Git commit'
    }
    $trackedChanges = @(git -C $repoRoot status --porcelain --untracked-files=no)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to inspect source Git worktree' }
    if ($trackedChanges.Count -ne 0) {
        throw 'Tracked source changes are present; commit them before packaging'
    }

    Copy-TrackedTree 'backend'
    Copy-TrackedTree 'deploy/dev002'
    Normalize-DeploymentTextFilesToLf $stageRoot
    Assert-ShellScriptsUseLf $stageRoot
    Copy-TrackedFileByNameTo 'ADR-0026-MySQLUUID*.md' 'docs/adr/ADR-0026-MySQLUUID.md'
    Copy-TrackedFile 'docs/delivery/DELIVERY-TO-COMPANY.md'
    Copy-TrackedFileByNameTo 'DEV-002-*.md' 'docs/tasks/DEV-002.md'
    $runbookPath = Join-Path $stageRoot 'deploy/dev002/DEV-002-MYSQL84-RUNBOOK.md'
    $runbook = Get-Content -Raw -LiteralPath $runbookPath -Encoding UTF8
    $runbook = $runbook.Replace('<PACKAGE_VERSION>', $Version)
    [System.IO.File]::WriteAllText($runbookPath, $runbook, $utf8NoBom)
    Copy-Item -LiteralPath (Join-Path $stageRoot 'deploy/dev002/.env.example') -Destination (Join-Path $stageRoot '.env.example') -Force

    $imageHashFile = Join-Path (Split-Path -Parent $imageZip) 'IMAGE-BUNDLE-SHA256SUMS.txt'
    if (-not (Test-Path -LiteralPath $imageHashFile -PathType Leaf)) {
        throw "Missing image bundle SHA-256 file: $imageHashFile"
    }
    $imageHashLine = @(Get-Content -LiteralPath $imageHashFile -Encoding UTF8 | Where-Object { $_ -match [regex]::Escape((Split-Path -Leaf $imageZip)) }) | Select-Object -First 1
    if (-not $imageHashLine) { throw 'Image bundle SHA-256 entry is missing' }
    $imageHashExpected = (($imageHashLine -split '\s+', 2)[0]).ToLowerInvariant()
    $imageHashActual = (Get-FileHash -Algorithm SHA256 -LiteralPath $imageZip).Hash.ToLowerInvariant()
    if ($imageHashExpected -ne $imageHashActual) { throw 'Image bundle SHA-256 mismatch' }

    Expand-Archive -LiteralPath $imageZip -DestinationPath $imageExtract
    $imageStage = Join-Path $stageRoot 'images'
    New-Item -ItemType Directory -Force -Path $imageStage | Out-Null
    @(
        'mysql-8.4.tar',
        "backend-validator-$Version.tar",
        'IMAGE-BUNDLE-MANIFEST.md',
        'IMAGE-BUNDLE-SHA256SUMS.txt',
        'IMAGE-BUNDLE-SOURCE-COMMIT.txt'
    ) | ForEach-Object {
        $imagePath = Join-Path $imageExtract $_
        if (-not (Test-Path -LiteralPath $imagePath -PathType Leaf)) {
            throw "Missing image bundle entry: $_"
        }
        Copy-Item -LiteralPath $imagePath -Destination (Join-Path $imageStage $_) -Force
    }
    $imageSourceCommit = (Get-Content -Raw -LiteralPath (Join-Path $imageStage 'IMAGE-BUNDLE-SOURCE-COMMIT.txt')).Trim()
    if ($imageSourceCommit -ne $sourceCommit) {
        throw "Image bundle source commit $imageSourceCommit does not match $sourceCommit"
    }

    $envExamplePath = Join-Path $stageRoot 'deploy/dev002/.env.example'
    $envExample = Get-Content -Raw -LiteralPath $envExamplePath -Encoding UTF8
    $envExample = [regex]::Replace($envExample, '(?m)^BACKEND_VALIDATOR_IMAGE=.*$', "BACKEND_VALIDATOR_IMAGE=remote-ops/backend-validator:$Version")
    [System.IO.File]::WriteAllText($envExamplePath, $envExample, $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $stageRoot '.env.example'), $envExample, $utf8NoBom)

    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'SOURCE-COMMIT.txt'), "$sourceCommit`n", $utf8NoBom)
    $readme = @(
        "# DEV-002 MySQL 8.4 runtime delivery v$Version",
        '',
        "Source Git commit: $sourceCommit",
        "Current Alembic head: $AlembicHead (includes DEV-002 and current Phase 2 migrations)",
        'Default Compose project: remote-ops-dev002',
        'Default MySQL volume: dev002-mysql84-data',
        'Default MySQL database: remote_ops_dev002',
        'P1/Guacamole reuse guard: enabled',
        'If an older remote-ops-dev002 project is still running, set a unique COMPOSE_PROJECT_NAME in .env before deploy.',
        'Runtime probes: InnoDB/utf8mb4 metadata, foreign keys, indexes, CURRENT_TIMESTAMP(6), UTC session/insert, and two-connection lease-slot contention',
        'Local Docker MySQL 8.4 and offline validation: PASS (offline machine only)',
        'Company Ubuntu MySQL 8.4 runtime validation: PENDING',
        '',
        'Run `bash deploy/dev002/scripts/ubuntu-deploy.sh deploy` then `bash deploy/dev002/scripts/ubuntu-deploy.sh validate` on the company Ubuntu VM.',
        'Do not add real credentials, hospital data, IPs, tokens, or runtime evidence to this package or Git.'
    ) -join [Environment]::NewLine
    [System.IO.File]::WriteAllText((Join-Path $stageRoot 'DEV-002-DELIVERY-README.md'), $readme, $utf8NoBom)

    $manifestPath = Join-Path $stageRoot 'MANIFEST-SHA256.txt'
    $manifestRows = Get-ChildItem -LiteralPath $stageRoot -File -Recurse |
        Where-Object { $_.FullName -ne $manifestPath } |
        ForEach-Object {
            $relative = $_.FullName.Substring($stageRoot.Length + 1).Replace('\', '/')
            $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
            "$hash  $relative"
        } | Sort-Object
    [System.IO.File]::WriteAllLines($manifestPath, $manifestRows, $utf8NoBom)

    $bundleName = "DEV-002-MySQL84-runtime-v$Version.zip"
    $bundlePath = Join-Path $outputRoot $bundleName
    Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $bundlePath -CompressionLevel Optimal -Force
    $bundleHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundlePath).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText("$bundlePath.sha256", "$bundleHash  $bundleName`n", $utf8NoBom)
    Write-Output "BUNDLE=$bundlePath"
    Write-Output "SHA256=$bundleHash"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "MANIFEST_ENTRIES=$($manifestRows.Count)"
} finally {
    if (Test-Path -LiteralPath $stageRoot) {
        Remove-Item -LiteralPath $stageRoot -Recurse -Force
    }
    if (Test-Path -LiteralPath $imageExtract) {
        Remove-Item -LiteralPath $imageExtract -Recurse -Force
    }
}
