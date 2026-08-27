[CmdletBinding()]
param(
    [string]$OutputDirectory = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$pocRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $pocRoot '..\..\..')).Path
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $repoRoot 'artifacts'
}
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$zipName = 'FE-012-04-POC-NON-DELIVERY-v0.1.0.zip'
$zipPath = Join-Path $OutputDirectory $zipName
$shaPath = "$zipPath.sha256"
if ((Test-Path -LiteralPath $zipPath) -and -not $Force) { throw "output exists: $zipPath" }
if ((Test-Path -LiteralPath $shaPath) -and -not $Force) { throw "output exists: $shaPath" }

$sourceCommit = (& git -C $repoRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-fA-F]{40}$') {
    throw 'cannot resolve a full source commit'
}

$entries = @(
    '.env.example',
    'README.md',
    'EXACT-EVENT-BOUNDARY.md',
    'COMPANY-POC-RUNBOOK.md',
    'docker-compose.yml',
    'scripts/common.sh',
    'scripts/prepare.sh',
    'scripts/preflight.sh',
    'scripts/deploy.sh',
    'scripts/status.sh',
    'scripts/rollback.sh',
    'scripts/cleanup.sh',
    'scripts/validate.sh',
    'scripts/collect-evidence.sh',
    'validator/fe012_04_validator.py',
    'templates/POC-12-FIELDS.template.md',
    'tools/validate-poc-package.ps1',
    'tools/build-poc-package.ps1'
)
$sourceEntries = @(
    'gateway/app/poc/__init__.py',
    'gateway/app/poc/fe012_04_file_transfer.py',
    'gateway/tests/test_fe012_04_file_transfer_poc.py',
    'gateway/guacamole-extension/production/pom.xml',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/ConnectionCatalog.java',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/CookieClaims.java',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204DrivePolicy.java',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204LeaseRedeemer.java',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204RedeemResult.java',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.java',
    'gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/Fe01204TransferEventBridge.java',
    'gateway/guacamole-extension/production/src/test/java/org/apache/guacamole/remoteops/poc/Fe01204FileTransferPocTest.java'
)
$allCopies = @{}
foreach ($relative in $entries) {
    $source = Join-Path $pocRoot $relative
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "missing POC file: $relative" }
    $allCopies[$relative] = $source
}
foreach ($relative in $sourceEntries) {
    $source = Join-Path $repoRoot $relative
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "missing source file: $relative" }
    $allCopies["source/$relative"] = $source
}

New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
$stage = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-poc-package-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

try {
    foreach ($relative in $allCopies.Keys) {
        $destination = Join-Path $stage ($relative -replace '/', '\')
        New-Item -ItemType Directory -Path (Split-Path -Parent $destination) -Force | Out-Null
        Copy-Item -LiteralPath $allCopies[$relative] -Destination $destination
    }
    [IO.File]::WriteAllText((Join-Path $stage 'SOURCE-COMMIT.txt'), "$sourceCommit`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $stage 'POC-STATUS.txt'), "POC ONLY / NON-DELIVERY / SOURCE-COMMIT=$sourceCommit`n", $utf8NoBom)

    foreach ($file in Get-ChildItem -LiteralPath $stage -Recurse -File) {
        if ($file.Extension.ToLowerInvariant() -in @('.sh', '.yaml', '.yml', '.conf', '.env') -or $file.Name -eq '.env.example') {
            $text = [IO.File]::ReadAllText($file.FullName)
            [IO.File]::WriteAllText($file.FullName, $text.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
        }
    }

    $manifestLines = New-Object System.Collections.Generic.List[string]
    foreach ($file in @(Get-ChildItem -LiteralPath $stage -Recurse -File | Sort-Object FullName)) {
        if ($file.Name -eq 'MANIFEST-SHA256.txt') { continue }
        $relative = $file.FullName.Substring($stage.Length + 1).Replace('\', '/')
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash.ToLowerInvariant()
        $manifestLines.Add("$hash  $relative")
    }
    [IO.File]::WriteAllText((Join-Path $stage 'MANIFEST-SHA256.txt'), (($manifestLines -join "`n") + "`n"), $utf8NoBom)

    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::Open($zipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        foreach ($file in @(Get-ChildItem -LiteralPath $stage -Recurse -File | Sort-Object FullName)) {
            $relative = $file.FullName.Substring($stage.Length + 1).Replace('\', '/')
            $entry = $archive.CreateEntry($relative, [IO.Compression.CompressionLevel]::Optimal)
            $input = [IO.File]::OpenRead($file.FullName)
            $output = $entry.Open()
            try { $input.CopyTo($output) } finally { $output.Dispose(); $input.Dispose() }
        }
    } finally { $archive.Dispose() }
    $zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText($shaPath, "$zipHash  $zipName`n", $utf8NoBom)
    & (Join-Path $PSScriptRoot 'validate-poc-package.ps1') -PackagePath $zipPath
    Write-Output "PACKAGE=$zipPath"
    Write-Output "ZIP_SHA256=$zipHash"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
}
finally {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
