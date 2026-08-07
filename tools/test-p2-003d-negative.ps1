[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'deploy\p2-003\runtime-results'
$validator = Join-Path $PSScriptRoot 'validate-p2-003d.ps1'
$temporary = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-p2-003-evidence-" + [guid]::NewGuid().ToString('N'))

try {
    Copy-Item -LiteralPath $source -Destination $temporary -Recurse
    $candidate = Join-Path $temporary 'ingress-egress-gate.txt.example'
    (Get-Content -Raw -LiteralPath $candidate).Replace('RESULT: PENDING', 'RESULT: PASS') |
        Set-Content -LiteralPath $candidate -Encoding utf8
    & $validator -RuntimeResultsDirectory $temporary *> $null
    if ($LASTEXITCODE -eq 0) {
        throw 'negative evidence-template regression unexpectedly passed'
    }
    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: P2-003 runtime evidence template self-pass is rejected'
    exit 0
} finally {
    Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction SilentlyContinue
}
