[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version = '0.2.0-r1',
    [Parameter(Mandatory = $true)]
    [string]$ImagePackage,
    [string]$OutputDirectory = '.\artifacts'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$outputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$stageRoot = Join-Path ([IO.Path]::GetTempPath()) ('app-runtime-package-' + [guid]::NewGuid().ToString('N'))
$imageExtract = "$stageRoot-image-extract"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$imageZip = (Resolve-Path (Join-Path $repoRoot $ImagePackage)).Path

function Copy-TrackedTree([string]$RelativeRoot) {
    $files = @(git -C $repoRoot ls-files -- $RelativeRoot)
    if ($files.Count -eq 0) { throw "No tracked files under $RelativeRoot" }
    foreach ($relative in $files) {
        $source = Join-Path $repoRoot $relative; $dest = Join-Path $stageRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        Copy-Item -LiteralPath $source -Destination $dest -Force
    }
}
function Copy-TrackedFile([string]$RelativePath) {
    $source = Join-Path $repoRoot $RelativePath
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing package entry: $RelativePath" }
    $dest = Join-Path $stageRoot $RelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $source -Destination $dest -Force
}
function Normalize-DeploymentText([string]$Root) {
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object { $_.Extension -in @('.sh', '.yml', '.yaml', '.conf') -or $_.Name -eq '.env.example' })
    foreach ($file in $files) {
        $content = [IO.File]::ReadAllText($file.FullName)
        [IO.File]::WriteAllText($file.FullName, $content.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
    }
}
New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot, $imageExtract | Out-Null
try {
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve source Git commit' }
    $tracked = @(git -C $repoRoot status --porcelain --untracked-files=no)
    if ($tracked.Count -ne 0) { throw 'Tracked source changes are present; commit before packaging' }
    Copy-TrackedTree 'backend'; Copy-TrackedTree 'deploy/app-runtime'
    @('docs/development/APP-RUNTIME-CONTROLLED-RUNBOOK.md','docs/development/INT-002-controlled-runbook.md','docs/tasks/INT-001-飞书OAuth登录.md','docs/tasks/INT-002-飞书医院主数据同步.md') | ForEach-Object { Copy-TrackedFile $_ }
    Normalize-DeploymentText $stageRoot
    Expand-Archive -LiteralPath $imageZip -DestinationPath $imageExtract
    $imageHashFile = Join-Path (Split-Path -Parent $imageZip) 'APP-IMAGE-BUNDLE-SHA256SUMS.txt'
    if (-not (Test-Path -LiteralPath $imageHashFile)) { throw 'Missing APP-IMAGE-BUNDLE-SHA256SUMS.txt' }
    $name = Split-Path -Leaf $imageZip
    $line = @(Get-Content -LiteralPath $imageHashFile | Where-Object { $_ -match [regex]::Escape($name) }) | Select-Object -First 1
    if (-not $line) { throw 'Image bundle hash entry missing' }
    if ((($line -split '\s+', 2)[0]).ToLowerInvariant() -ne (Get-FileHash -Algorithm SHA256 -LiteralPath $imageZip).Hash.ToLowerInvariant()) { throw 'Image bundle SHA mismatch' }
    $imageStage = Join-Path $stageRoot 'images'; New-Item -ItemType Directory -Force -Path $imageStage | Out-Null
    @('mysql-8.4.tar', "api-$Version.tar", 'IMAGE-BUNDLE-MANIFEST.md', 'IMAGE-BUNDLE-SHA256SUMS.txt', 'IMAGE-BUNDLE-SOURCE-COMMIT.txt') | ForEach-Object {
        $source = Join-Path $imageExtract $_; if (-not (Test-Path -LiteralPath $source)) { throw "Missing image entry: $_" }; Copy-Item -LiteralPath $source -Destination (Join-Path $imageStage $_) -Force
    }
    if ((Get-Content -Raw (Join-Path $imageStage 'IMAGE-BUNDLE-SOURCE-COMMIT.txt')).Trim() -ne $sourceCommit) { throw 'Image bundle source commit mismatch' }
    $envPath = Join-Path $stageRoot 'deploy/app-runtime/.env.example'
    $env = [IO.File]::ReadAllText($envPath).Replace('<VERSION>', $Version).Replace("`r`n", "`n").Replace("`r", "`n")
    [IO.File]::WriteAllText($envPath, $env, $utf8NoBom); [IO.File]::WriteAllText((Join-Path $stageRoot '.env.example'), $env, $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $stageRoot 'SOURCE-COMMIT.txt'), "$sourceCommit`n", $utf8NoBom)
    $readme = "# Application runtime delivery v$Version`n`nSource Git commit: $sourceCommit`nAPI image: remote-ops/api:$Version`nMySQL: 8.4`nAlembic head: 20260731_0004`nCompany Ubuntu validation: PENDING until controlled evidence is returned.`n"
    [IO.File]::WriteAllText((Join-Path $stageRoot 'APP-RUNTIME-DELIVERY-README.md'), $readme, $utf8NoBom)
    $manifestPath = Join-Path $stageRoot 'MANIFEST-SHA256.txt'
    $rows = Get-ChildItem -LiteralPath $stageRoot -Recurse -File | Where-Object { $_.FullName -ne $manifestPath } | ForEach-Object { "$((Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant())  $($_.FullName.Substring($stageRoot.Length + 1).Replace('\','/'))" } | Sort-Object
    [IO.File]::WriteAllLines($manifestPath, $rows, $utf8NoBom)
    $bundleName = "INT-001-INT-002-AppRuntime-v$Version.zip"; $bundlePath = Join-Path $outputRoot $bundleName
    Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $bundlePath -CompressionLevel Optimal -Force
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundlePath).Hash.ToLowerInvariant(); [IO.File]::WriteAllText("$bundlePath.sha256", "$hash  $bundleName`n", $utf8NoBom)
    Write-Output "BUNDLE=$bundlePath"; Write-Output "SHA256=$hash"; Write-Output "SOURCE_COMMIT=$sourceCommit"; Write-Output "MANIFEST_ENTRIES=$($rows.Count)"
} finally {
    if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
    if (Test-Path -LiteralPath $imageExtract) { Remove-Item -LiteralPath $imageExtract -Recurse -Force }
}
