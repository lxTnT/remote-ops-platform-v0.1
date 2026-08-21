[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $repo 'tools/build-fe009-production-jar.ps1'
$production = Join-Path $repo 'gateway/guacamole-extension/production'
$trackedPath = Join-Path $production 'pom.xml'
$untrackedPath = Join-Path $production '.fe009-build-contract-test.java'

function Invoke-BuilderFailure {
    $ps51 = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $output = & $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder 2>&1 | Out-String }
    finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -eq 0) { throw 'production JAR builder accepted a dirty worktree' }
    return $output
}

$trackedBytes = [IO.File]::ReadAllBytes($trackedPath)
try {
    [IO.File]::WriteAllBytes($trackedPath, $trackedBytes + [byte[]](13, 10))
    $trackedOutput = Invoke-BuilderFailure
    if ($trackedOutput -notmatch 'Frozen worktree must be clean') { throw 'tracked production-source negative gate was not reported' }
}
finally {
    [IO.File]::WriteAllBytes($trackedPath, $trackedBytes)
}

try {
    [IO.File]::WriteAllText($untrackedPath, 'class DirtyBuildContract {}', [Text.Encoding]::ASCII)
    $untrackedOutput = Invoke-BuilderFailure
    if ($untrackedOutput -notmatch 'Frozen worktree must be clean') { throw 'untracked production-source negative gate was not reported' }
}
finally {
    if (Test-Path -LiteralPath $untrackedPath) { Remove-Item -LiteralPath $untrackedPath -Force }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: production JAR builder rejects tracked and untracked dirty worktrees'
