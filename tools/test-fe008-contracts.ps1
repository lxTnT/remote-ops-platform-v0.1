[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Read-Repo([string]$Path) {
    $resolved = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
        throw "missing FE-008 file: $Path"
    }
    return [IO.File]::ReadAllText($resolved)
}

function Find-OneRepoFile([string]$Directory, [string]$Pattern, [string]$Reason) {
    $files = @(Get-ChildItem -LiteralPath (Join-Path $repo $Directory) -Filter $Pattern -File)
    if ($files.Count -ne 1) {
        throw "FE-008 file candidate count is not one: $Reason"
    }
    return $files[0]
}

function Find-OneRepoFileByContent([string]$Directory, [string]$Pattern, [string]$ContentPattern, [string]$Reason) {
    $files = @(
        Get-ChildItem -LiteralPath (Join-Path $repo $Directory) -Filter $Pattern -File |
            Where-Object { (Get-Content -Raw -LiteralPath $_.FullName) -match $ContentPattern }
    )
    if ($files.Count -ne 1) {
        throw "FE-008 file candidate count is not one: $Reason"
    }
    return $files[0]
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "FE-008 contract missing: $Reason" }
}

$builder = Read-Repo 'tools/build-p2-003-package.ps1'
$taskFile = Find-OneRepoFileByContent 'docs/tasks' 'FE-008-*.md' 'FE008-03A' 'task'
$task = [IO.File]::ReadAllText($taskFile.FullName)
$runbook = Read-Repo 'docs/development/FE-008-company-ai-runbook.md'
$matrixFile = Find-OneRepoFileByContent 'docs/reports' 'FE-008-*.md' 'LOCAL_IMPLEMENTATION_READY / COMPANY_PENDING' 'matrix'
$matrix = [IO.File]::ReadAllText($matrixFile.FullName)
$status = Read-Repo 'docs/project/STATUS.md'

Require $builder "ValidateSet\('FE-004', 'FE-005', 'FE-008'\)" 'FE-008 release family selector'
Require $builder "ReleaseFamily -in @\('FE-005', 'FE-008'\)" 'FE-008 frontend image requirement'
Require $builder 'FE-008-company-ai-runbook\.md' 'unique FE-008 company entry point'
Require $builder 'FE-008-remote-ops-v' 'FE-008 package name'
Require $builder "ReleaseFamily -eq 'FE-008'" 'FE-008 package branch'
Require $task 'FE-008-company-ai-runbook\.md' 'task links company runbook'
Require $runbook 'sha256sum -c "\$PACKAGE_SHA"' 'fail-fast outer SHA verification'
Require $runbook 'test ! -e "\$PACKAGE_DIR"' 'fresh package directory guard'
Require $runbook 'FE008_ADMIN_FILTERS=PASS\|FAIL\|PENDING' 'admin filter evidence field'
Require $runbook 'FE008_URL_HISTORY=PASS\|FAIL\|PENDING' 'URL history evidence field'
Require $runbook 'PILOT_TASK_SUCCESS_RATE=' 'pilot metrics field'
Require $runbook 'ROLLBACK_REDEPLOY=PASS\|FAIL\|PENDING' 'rollback evidence field'
Require $matrix 'LOCAL_IMPLEMENTATION_READY / COMPANY_PENDING' 'matrix status boundary'
Require $status 'FE-008' 'current FE-008 status'
Require $status 'COMPANY_PENDING' 'company pending boundary'

foreach ($file in @($taskFile, (Get-Item (Join-Path $repo 'docs/development/FE-008-company-ai-runbook.md')), $matrixFile)) {
    $relative = $file.FullName.Substring($repo.Length + 1).Replace('\', '/')
    git -C $repo ls-files --error-unmatch -- $relative 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "FE-008 file is not tracked: $relative" }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-008 release family, company runbook and pending boundary'
