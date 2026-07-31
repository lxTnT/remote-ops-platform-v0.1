param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version = '0.1.0-r4',
    [string]$CodePackage = '.\artifacts\DEV-001-Phase1-foundation-v0.1.0-r4.zip',
    [string]$ImagePackage = '.\deploy\dev\offline-images\dist\remote-ops-platform-phase1-images-v0.1.0-r4-linux-amd64.zip',
    [string]$OutputDirectory = '.\artifacts'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$codeZip = (Resolve-Path (Join-Path $repoRoot $CodePackage)).Path
$imageZip = (Resolve-Path (Join-Path $repoRoot $ImagePackage)).Path
$outputRoot = [System.IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$stageRoot = Join-Path ([System.IO.Path]::GetTempPath()) ('dev001-consolidated-' + [guid]::NewGuid().ToString('N'))
$codeExtract = Join-Path $stageRoot 'code-extract'
$imageExtract = Join-Path $stageRoot 'image-extract'
$finalStage = Join-Path $stageRoot 'final'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

function Assert-ShellScriptsUseLf {
    param([string]$Root)

    foreach ($file in @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf') -or $_.Name -eq '.env.example'
    })) {
        $bytes = [System.IO.File]::ReadAllBytes($file.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                throw "Deployment text file contains CRLF line endings: $($file.FullName)"
            }
        }
    }
}

New-Item -ItemType Directory -Force -Path $outputRoot, $codeExtract, $imageExtract, $finalStage | Out-Null
try {
    $sourceCommit = (& git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve source Git commit' }
    $trackedChanges = @(& git -C $repoRoot status --porcelain --untracked-files=no)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to inspect source Git worktree' }
    if ($trackedChanges.Count -ne 0) { throw 'Tracked source changes are present; commit them before packaging' }

    $codeHead = (Get-Content -Raw -LiteralPath (Join-Path $repoRoot 'artifacts\DEV-001-Phase1-foundation-v0.1.0-r4.head.txt')).Trim()
    $imageSource = (Get-Content -Raw -LiteralPath (Join-Path $repoRoot 'deploy\dev\offline-images\dist\IMAGE-BUNDLE-SOURCE-COMMIT.txt')).Trim()
    if ($codeHead -ne $sourceCommit -or $imageSource -ne $sourceCommit) { throw 'Intermediate package source commit does not match current HEAD' }

    $codeHashExpected = ((Get-Content -LiteralPath "$codeZip.sha256") -split '\s+', 2)[0]
    $codeHashActual = (Get-FileHash -Algorithm SHA256 -LiteralPath $codeZip).Hash.ToLowerInvariant()
    if ($codeHashExpected -ne $codeHashActual) { throw 'Code ZIP SHA-256 mismatch' }
    $imageHashFile = Join-Path (Split-Path -Parent $imageZip) 'IMAGE-BUNDLE-SHA256SUMS.txt'
    $imageHashExpected = ((Get-Content -LiteralPath $imageHashFile) -split '\s+', 2)[0]
    $imageHashActual = (Get-FileHash -Algorithm SHA256 -LiteralPath $imageZip).Hash.ToLowerInvariant()
    if ($imageHashExpected -ne $imageHashActual) { throw 'Image ZIP SHA-256 mismatch' }

    Expand-Archive -LiteralPath $codeZip -DestinationPath $codeExtract
    Expand-Archive -LiteralPath $imageZip -DestinationPath $imageExtract
    $codeTarget = Join-Path $finalStage 'code'
    $imageTarget = Join-Path $finalStage 'images'
    New-Item -ItemType Directory -Force -Path $codeTarget, $imageTarget | Out-Null
    Get-ChildItem -LiteralPath $codeExtract | Where-Object { $_.Name -ne 'deploy' } | Copy-Item -Destination $codeTarget -Recurse -Force
    Copy-Item -Path (Join-Path $codeExtract 'deploy') -Destination (Join-Path $finalStage 'deploy') -Recurse -Force
    Copy-Item -LiteralPath (Join-Path $imageExtract 'mysql-8.4.tar') -Destination $imageTarget -Force
    Copy-Item -LiteralPath (Join-Path $imageExtract 'backend-validator-0.1.0-r4.tar') -Destination $imageTarget -Force
    Copy-Item -LiteralPath (Join-Path $imageExtract 'IMAGE-BUNDLE-MANIFEST.md') -Destination $imageTarget -Force
    Copy-Item -LiteralPath (Join-Path $imageExtract 'IMAGE-BUNDLE-SHA256SUMS.txt') -Destination $imageTarget -Force
    Copy-Item -LiteralPath (Join-Path $imageExtract 'IMAGE-BUNDLE-SOURCE-COMMIT.txt') -Destination $imageTarget -Force

    $deliveryDoc = Join-Path $finalStage 'docs\delivery\DELIVERY-TO-COMPANY.md'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $deliveryDoc) | Out-Null
    Copy-Item -LiteralPath (Join-Path $repoRoot 'docs\delivery\DELIVERY-TO-COMPANY.md') -Destination $deliveryDoc -Force
    $packageReadme = Join-Path $finalStage 'DELIVERY-README.md'
    [System.IO.File]::WriteAllText($packageReadme, "DEV-001 consolidated delivery v$Version`nSource Git commit: $sourceCommit`nPersonal Docker/image validation: PASS`nPrior package company Ubuntu acceptance: PASS with temporary COMPOSE_PROFILES workaround`nThis exact package default deploy command on company Ubuntu: PENDING`n", $utf8NoBom)
    [System.IO.File]::WriteAllText((Join-Path $finalStage 'SOURCE-COMMIT.txt'), "$sourceCommit`n", $utf8NoBom)

    $manifestPath = Join-Path $finalStage 'MANIFEST-SHA256.txt'
    $manifestRows = Get-ChildItem -LiteralPath $finalStage -File -Recurse | Where-Object { $_.FullName -ne $manifestPath } | ForEach-Object {
        $relative = $_.FullName.Substring($finalStage.Length + 1).Replace('\', '/')
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
        "$hash  $relative"
    }
    Assert-ShellScriptsUseLf $finalStage
    [System.IO.File]::WriteAllLines($manifestPath, ($manifestRows | Sort-Object), $utf8NoBom)
    $bundleName = "DEV-001-Phase1-consolidated-v$Version.zip"
    $bundlePath = Join-Path $outputRoot $bundleName
    Compress-Archive -Path (Join-Path $finalStage '*') -DestinationPath $bundlePath -CompressionLevel Optimal -Force
    $bundleHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundlePath).Hash.ToLowerInvariant()
    $outerShaPath = "$bundlePath.sha256"
    [System.IO.File]::WriteAllText($outerShaPath, "$bundleHash  $bundleName`n", $utf8NoBom)
    Write-Output "BUNDLE=$bundlePath"
    Write-Output "SHA256=$bundleHash"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "MANIFEST_ENTRIES=$($manifestRows.Count)"
} finally {
    if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
}
