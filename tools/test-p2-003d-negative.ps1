[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'deploy\p2-003\runtime-results'
$validator = Join-Path $PSScriptRoot 'validate-p2-003d.ps1'
$evidenceValidator = Join-Path $root 'deploy\p2-003\scripts\validate-egress-evidence.sh'
$temporary = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-p2-003-evidence-" + [guid]::NewGuid().ToString('N'))
$evidenceCaseFile = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-p2-003-evidence-case-" + [guid]::NewGuid().ToString('N') + '.txt')

try {
    $gitCommand = (Get-Command git.exe -ErrorAction Stop).Source
    $gitRoot = Split-Path (Split-Path $gitCommand -Parent) -Parent
    $bash = Join-Path $gitRoot 'bin\bash.exe'
    if (-not (Test-Path -LiteralPath $bash)) {
        throw 'Git Bash is required for structural evidence regression tests'
    }
    $validEvidence = "RESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`nAPPROVAL_REF: CHANGE-123`n"
    [IO.File]::WriteAllText($evidenceCaseFile, $validEvidence, (New-Object Text.ASCIIEncoding))
    & $bash $evidenceValidator $evidenceCaseFile 'test-evidence' *> $null
    if ($LASTEXITCODE -ne 0) {
        throw 'valid structural evidence was rejected'
    }
    $invalidEvidenceCases = @(
        "RESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`n",
        "RESULT: PASS`nRESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`nAPPROVAL_REF: CHANGE-123`n",
        "RESULT: PASS`nRESULT: PENDING`nMETHOD: IT_APPROVED_FIREWALL`nAPPROVAL_REF: CHANGE-123`n",
        "RESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`nMETHOD: IT_APPROVED_PROXY`nAPPROVAL_REF: CHANGE-123`n",
        "RESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`nAPPROVAL_REF: REPLACE_WITH_APPROVAL_REFERENCE`n",
        "RESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`nAPPROVAL_REF: CHANGE-123`nSTATUS: PASS`n",
        "RESULT: PASS`nMETHOD: IT_APPROVED_FIREWALL`nAPPROVAL_REF: CHANGE-123`nAPPROVAL_REF: CHANGE-456`n"
    )
    foreach ($invalidEvidence in $invalidEvidenceCases) {
        [IO.File]::WriteAllText($evidenceCaseFile, $invalidEvidence, (New-Object Text.ASCIIEncoding))
        & $bash $evidenceValidator $evidenceCaseFile 'test-evidence' *> $null
        if ($LASTEXITCODE -eq 0) {
            throw 'invalid structural evidence unexpectedly passed'
        }
    }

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
    Remove-Item -LiteralPath $evidenceCaseFile -Force -ErrorAction SilentlyContinue
}
