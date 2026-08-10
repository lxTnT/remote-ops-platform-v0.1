[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $PSScriptRoot 'build-p2-003-package.ps1'
$text = [IO.File]::ReadAllText($builder)

if (-not $text.Contains("Copy-DocsByPattern 'docs/development' 'P2-003F-*.md'")) {
    throw 'P2-003F company runbook is not selected through the ASCII-only unique matcher'
}
if ($text.Contains("Copy-TrackedFile 'docs/development/P2-003F-")) {
    throw 'P2-003F company runbook uses a source-level path literal'
}
if (-not $text.Contains("$path -notlike 'evidence/*'")) {
    throw 'local evidence is not excluded from package inputs'
}

$matches = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs/development') -File |
    Where-Object { $_.Name -like 'P2-003F-*.md' })
if ($matches.Count -ne 1) {
    throw "Expected exactly one P2-003F development runbook; found $($matches.Count)"
}
$relative = $matches[0].FullName.Substring($repoRoot.Length + 1)
git -C $repoRoot ls-files --error-unmatch -- $relative | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'P2-003F development runbook is not tracked' }

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: Windows PowerShell 5.1 ASCII-only P2-003F runbook resolution'
