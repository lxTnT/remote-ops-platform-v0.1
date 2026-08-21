[CmdletBinding()]
param(
    [string]$SourceCommit = ''
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$productionRoot = (Resolve-Path (Join-Path $repoRoot 'gateway/guacamole-extension/production')).Path
$head = (git -C $repoRoot rev-parse HEAD).Trim()
if ($head -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve frozen HEAD' }
if ([string]::IsNullOrWhiteSpace($SourceCommit)) { $SourceCommit = $head }
if ($SourceCommit -ne $head) { throw 'SourceCommit must equal frozen HEAD' }
$worktreeStatus = @(git -C $repoRoot status --porcelain --untracked-files=all)
if ($worktreeStatus.Count -gt 0) { throw 'Frozen worktree must be clean before production JAR build' }
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker is required for the production JAR build' }

$mountSource = $productionRoot.Replace('\', '/')
& docker run --rm --mount "type=bind,source=$mountSource,target=/workspace" -w /workspace `
    maven:3.9-eclipse-temurin-8 mvn -B -q "-Dremoteops.sourceCommit=$head" "-Djar.forceCreation=true" clean test package
if ($LASTEXITCODE -ne 0) { throw 'Docker Maven production JAR build failed' }

$jarPath = Join-Path $productionRoot 'target/remote-ops-guacamole-extension-0.1.0.jar'
if (-not (Test-Path -LiteralPath $jarPath -PathType Leaf)) { throw 'Production JAR was not built' }
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = $null
try {
    $archive = [IO.Compression.ZipFile]::OpenRead($jarPath)
    $entry = @($archive.Entries | Where-Object { $_.FullName -ieq 'META-INF/MANIFEST.MF' })
    if ($entry.Count -ne 1) { throw 'Production JAR Manifest source binding is invalid' }
    $reader = New-Object IO.StreamReader($entry[0].Open(), [Text.Encoding]::UTF8)
    try { $manifest = $reader.ReadToEnd() } finally { $reader.Dispose() }
    $matches = [regex]::Matches($manifest, '(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$')
    if ($matches.Count -ne 1 -or $matches[0].Groups[1].Value -ne $head) {
        throw 'Production JAR Manifest source binding is invalid'
    }
}
finally {
    if ($null -ne $archive) { $archive.Dispose() }
}
Write-Output 'RESULT: PASS'
Write-Output "SOURCE_COMMIT=$head"
Write-Output "JAR=$jarPath"
