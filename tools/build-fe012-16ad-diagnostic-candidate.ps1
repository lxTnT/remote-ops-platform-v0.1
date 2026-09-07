[CmdletBinding()]
param(
    [string]$OutputDirectory = '.\evidence\local-only\diagnostic-candidates\fe012-16ad'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$expectedRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot 'evidence\local-only\diagnostic-candidates\fe012-16ad'))
$outputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
if (-not $outputRoot.Equals($expectedRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw 'diagnostic candidate output must be evidence/local-only/diagnostic-candidates/fe012-16ad'
}

$dirty = & git -C $repoRoot status --porcelain --untracked-files=all
if ($LASTEXITCODE -ne 0 -or $dirty) { throw 'worktree must be clean before building a bound diagnostic candidate' }
$sourceCommit = (& git -C $repoRoot rev-parse HEAD).Trim()
if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'source commit is unavailable' }

$mavenImage = 'maven@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4'
$mavenCacheVolume = 'remoteops-fe009-production-maven-cache'
& docker image inspect $mavenImage *> $null
if ($LASTEXITCODE -ne 0) { throw 'pinned Maven image is not available locally; pulling is forbidden' }
& docker run --rm --pull=never --platform linux/amd64 `
    --mount "type=bind,source=$repoRoot,target=/workspace" `
    --mount "type=volume,source=$mavenCacheVolume,target=/root/.m2" `
    -w /workspace/gateway/guacamole-extension/production $mavenImage `
    mvn -B -q "-Dremoteops.sourceCommit=$sourceCommit" "-Djar.forceCreation=true" clean test package
if ($LASTEXITCODE -ne 0) { throw 'diagnostic extension build failed' }

$jar = Join-Path $repoRoot 'gateway\guacamole-extension\production\target\remote-ops-guacamole-extension-0.1.0.jar'
if (-not (Test-Path -LiteralPath $jar -PathType Leaf)) { throw 'diagnostic extension JAR is missing' }
Add-Type -AssemblyName System.IO.Compression.FileSystem
function Assert-JarSourceCommit([string]$JarPath, [string]$ExpectedCommit) {
    $archive = [IO.Compression.ZipFile]::OpenRead($JarPath)
    try {
        $entry = $archive.GetEntry('META-INF/MANIFEST.MF')
        if ($null -eq $entry) { throw 'diagnostic JAR manifest is missing' }
        $reader = New-Object IO.StreamReader($entry.Open(), [Text.Encoding]::UTF8)
        try { $content = $reader.ReadToEnd() } finally { $reader.Dispose() }
        if ($content -notmatch "(?m)^RemoteOps-Source-Commit: $([Regex]::Escape($ExpectedCommit))`r?$") {
            throw 'diagnostic JAR source commit is not bound to HEAD'
        }
    }
    finally { $archive.Dispose() }
}
function Copy-Utf8LfText([string]$Source, [string]$Destination, [Text.Encoding]$Encoding) {
    $content = [IO.File]::ReadAllText($Source, [Text.Encoding]::UTF8).Replace("`r`n", "`n").Replace("`r", "`n")
    [IO.File]::WriteAllText($Destination, $content.TrimEnd("`n") + "`n", $Encoding)
}
function Assert-Utf8Lf([string]$Path) {
    $bytes = [IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -eq 0 -or $bytes[$bytes.Length - 1] -ne 0x0A) { throw "text file lacks final LF: $Path" }
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) { throw "text file has UTF-8 BOM: $Path" }
    if ($bytes -contains 0x0D) { throw "text file contains CR: $Path" }
}
function New-PortableZip([string]$SourceRoot, [string]$ZipPath) {
    $archive = [IO.Compression.ZipFile]::Open($ZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        Get-ChildItem -LiteralPath $SourceRoot -Recurse -File | Sort-Object FullName | ForEach-Object {
            $relative = $_.FullName.Substring($SourceRoot.Length + 1).Replace('\', '/')
            [IO.Compression.ZipFileExtensions]::CreateEntryFromFile(
                $archive, $_.FullName, $relative, [IO.Compression.CompressionLevel]::Optimal) | Out-Null
        }
    }
    finally { $archive.Dispose() }
}
Assert-JarSourceCommit $jar $sourceCommit
[IO.Directory]::CreateDirectory($outputRoot) | Out-Null
$stage = Join-Path $outputRoot ('.stage-' + [Guid]::NewGuid().ToString('N'))
$verify = Join-Path $outputRoot ('.verify-' + [Guid]::NewGuid().ToString('N'))
[IO.Directory]::CreateDirectory($stage) | Out-Null
try {
    [IO.Directory]::CreateDirectory((Join-Path $stage 'scripts')) | Out-Null
    Copy-Item -LiteralPath $jar -Destination (Join-Path $stage 'remote-ops-guacamole-diagnostic.jar')
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    Copy-Utf8LfText (Join-Path $repoRoot 'deploy\p2-003\scripts\fe012-16a-guacd-probe.sh') (Join-Path $stage 'scripts\fe012-16a-guacd-probe.sh') $utf8NoBom
    Copy-Utf8LfText (Join-Path $repoRoot 'deploy\p2-003\scripts\fe012-16a-transfer-volume-diagnostic.sh') (Join-Path $stage 'scripts\fe012-16a-transfer-volume-diagnostic.sh') $utf8NoBom
    Copy-Utf8LfText (Join-Path $repoRoot 'deploy\p2-003\scripts\fe012-16d-control-path-observer.sh') (Join-Path $stage 'scripts\fe012-16d-control-path-observer.sh') $utf8NoBom
    $manual = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs\development') -Filter 'FE-012-16AD-*.md' -File)
    $task = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs\tasks') -Filter 'FE-012-17-16A-16D*.md' -File)
    if ($manual.Count -ne 1 -or $task.Count -ne 1) { throw 'diagnostic manual/task discovery must resolve exactly one file each' }
    Copy-Utf8LfText $manual[0].FullName (Join-Path $stage $manual[0].Name) $utf8NoBom
    Copy-Utf8LfText $task[0].FullName (Join-Path $stage $task[0].Name) $utf8NoBom

    [IO.File]::WriteAllText((Join-Path $stage 'SOURCE-COMMIT.txt'), "$sourceCommit`n", $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $stage 'MODE.txt'), "DIAGNOSTIC_ONLY`nNOT_RELEASE`nNO_FORMAL_PACKAGE`n", $utf8NoBom)
    $override = @'
services:
  guacamole:
    environment:
      JAVA_OPTS: "-Dremoteops.transfer.diagnostics=true"
    volumes:
      - ${FE012_DIAGNOSTIC_JAR_PATH:?set FE012_DIAGNOSTIC_JAR_PATH}:/etc/guacamole/extensions/remote-ops-guacamole.jar:ro
'@
    [IO.File]::WriteAllText((Join-Path $stage 'diagnostic-compose.override.yml'), $override.Replace("`r`n", "`n").TrimEnd() + "`n", $utf8NoBom)

    $manifestLines = @()
    Get-ChildItem -LiteralPath $stage -Recurse -File | Sort-Object FullName | ForEach-Object {
        $relative = $_.FullName.Substring($stage.Length + 1).Replace('\', '/')
        $hash = (Get-FileHash -LiteralPath $_.FullName -Algorithm SHA256).Hash.ToLowerInvariant()
        $manifestLines += "$hash  $relative"
    }
    [IO.File]::WriteAllText((Join-Path $stage 'MANIFEST-SHA256.txt'), ($manifestLines -join "`n") + "`n", $utf8NoBom)
    Get-ChildItem -LiteralPath $stage -Recurse -File | Where-Object { $_.Extension -in @('.md', '.sh', '.txt', '.yml') } | ForEach-Object { Assert-Utf8Lf $_.FullName }

    $short = $sourceCommit.Substring(0, 12)
    $zip = Join-Path $outputRoot "FE-012-16AD-DIAGNOSTIC-ONLY-$short.zip"
    if (Test-Path -LiteralPath $zip) { throw 'bound diagnostic candidate already exists' }
    New-PortableZip $stage $zip
    Expand-Archive -LiteralPath $zip -DestinationPath $verify
    $verifiedManifest = Join-Path $verify 'MANIFEST-SHA256.txt'
    Assert-Utf8Lf $verifiedManifest
    $listed = @{}
    foreach ($line in [IO.File]::ReadAllLines($verifiedManifest, [Text.Encoding]::UTF8)) {
        if ($line -notmatch '^[0-9a-f]{64}  .+$') { throw 'diagnostic manifest line is invalid' }
        $expectedHash = $line.Substring(0, 64)
        $relative = $line.Substring(66)
        $candidate = [IO.Path]::GetFullPath((Join-Path $verify $relative))
        $verifyPrefix = $verify.TrimEnd('\') + '\'
        if (-not $candidate.StartsWith($verifyPrefix, [StringComparison]::OrdinalIgnoreCase)) { throw 'diagnostic manifest path escapes verification root' }
        if (-not (Test-Path -LiteralPath $candidate -PathType Leaf)) { throw 'diagnostic manifest file is missing' }
        $actualHash = (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash.ToLowerInvariant()
        if ($actualHash -cne $expectedHash) { throw 'diagnostic manifest hash mismatch' }
        $listed[$relative.Replace('\', '/')] = $true
    }
    $actualFiles = @(Get-ChildItem -LiteralPath $verify -Recurse -File | Where-Object { $_.Name -ne 'MANIFEST-SHA256.txt' })
    if ($actualFiles.Count -ne $listed.Count) { throw 'diagnostic manifest file set mismatch' }
    Assert-JarSourceCommit (Join-Path $verify 'remote-ops-guacamole-diagnostic.jar') $sourceCommit
    Get-ChildItem -LiteralPath $verify -Recurse -File | Where-Object { $_.Extension -in @('.md', '.sh', '.txt', '.yml') } | ForEach-Object { Assert-Utf8Lf $_.FullName }
    $outerHash = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText("$zip.sha256", "$outerHash  $([IO.Path]::GetFileName($zip))`n", $utf8NoBom)
    Write-Output 'RESULT: PASS'
    Write-Output 'MODE: DIAGNOSTIC_ONLY'
    Write-Output 'RELEASE_STATUS: NOT_RELEASE'
    Write-Output "SOURCE_COMMIT: $sourceCommit"
    Write-Output "ZIP: $zip"
    Write-Output "SHA256: $outerHash"
}
finally {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
    if (Test-Path -LiteralPath $verify) { Remove-Item -LiteralPath $verify -Recurse -Force }
}
