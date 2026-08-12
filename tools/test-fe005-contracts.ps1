[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Read-Repo([string]$Path) {
    $resolved = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) { throw "missing FE-005 file: $Path" }
    return [IO.File]::ReadAllText($resolved)
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "FE-005 contract missing: $Reason" }
}

$sync = Read-Repo 'backend/app/sync/service.py'
$hospitalApi = Read-Repo 'backend/app/api/sync.py'
$platform = Read-Repo 'frontend/src/api/platform.ts'
$directory = Read-Repo 'frontend/src/components/HospitalDirectory.vue'
$detail = Read-Repo 'frontend/src/components/HospitalDetail.vue'
$env = Read-Repo '.env.example'
$packageBuilder = Read-Repo 'tools/build-p2-003-package.ps1'
$compose = Read-Repo 'deploy/p2-003/docker-compose.yml'

Require $sync 'class FeishuHospitalFieldMapping' 'sync mapping contract'
Require $sync '"external_hospital_id": external_id' 'sync writes core hospital fields'
if ($sync -match '(?m)^\s*"region"\s*:') { throw 'sync mapper must not create a new region value' }
Require $sync 'existing\.source_status' 'existing hospital update path'
Require $hospitalApi 'HospitalResponse' 'hospital response contract'
Require $hospitalApi 'Hospital\.name\.like\(pattern\)' 'name-only fuzzy search'
Require $hospitalApi 'external_hospital_id' 'readonly external ID response'
Require $platform 'listHospitals' 'frontend hospital API'
Require $directory 'placeholder=' 'hospital name search input'
Require $directory 'hospital\.external_hospital_id' 'readonly external ID display'
Require $env 'FEISHU_BASE_FIELD_MAPPING' 'environment mapping'
if ($env -match '(?i)region') { throw 'new environment template must not contain region mapping' }
if ($platform -match '(?m)region\??:') { throw 'frontend Hospital contract must not expose region' }
if ($hospitalApi -match '(?m)region\??:') { throw 'hospital API contract must not expose region' }
Require $packageBuilder "ReleaseFamily = 'FE-004'" 'release family selector'
Require $packageBuilder 'FE-005-\*\.md' 'FE-005 task inclusion'
Require $packageBuilder 'FE-005A-\*\.md' 'FE-005A diagnostic task inclusion'
Require $packageBuilder 'FE-006-\*\.md' 'FE-006 interaction task inclusion'
Require $packageBuilder 'FE-007-\*\.md' 'FE-007 disconnect task inclusion'
Require $packageBuilder 'FE-007A-\*\.md' 'FE-007A recovery task inclusion'
Require $packageBuilder 'ADR-0047-\*\.md' 'frontend deployment ADR inclusion'
Require $packageBuilder 'ADR-0048-\*\.md' 'release lifecycle ADR inclusion'
Require $packageBuilder 'ADR-0051-\*\.md' 'FE-005 ADR inclusion'
Require $packageBuilder 'ADR-0052-\*\.md' 'FE-007 ADR inclusion'
Require $packageBuilder 'ADR-0053-\*\.md' 'FE-007A ADR inclusion'
Require $packageBuilder 'FE-005-remote-ops-v' 'FE-005 package name'
Require $packageBuilder 'FE-007A-\*\.md first' 'FE-007A current execution entry'
if ($packageBuilder -match 'Company Ubuntu execution: read docs/development/FE-007-\*\.md first') {
    throw 'package README must not direct operators to historical FE-007 first'
}
Require $compose 'GATEWAY_BROWSER_SESSION_REAP_GRACE_SECONDS: \$\{GATEWAY_BROWSER_SESSION_REAP_GRACE_SECONDS' 'worker reaper grace configuration'
Require $compose 'GATEWAY_BROWSER_SESSION_REAP_INTERVAL_SECONDS: \$\{GATEWAY_BROWSER_SESSION_REAP_INTERVAL_SECONDS' 'worker reaper interval configuration'

$taskFiles = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-005-*.md' -File)
$runbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-005-*.md' -File)
$diagnosticTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-005A-*.md' -File)
$diagnosticRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-005A-*.md' -File)
$interactionTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-006-*.md' -File)
$interactionRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-006-*.md' -File)
$disconnectTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-007-*.md' -File)
$disconnectRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-007-*.md' -File)
$recoveryTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-007A-*.md' -File)
$recoveryRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-007A-*.md' -File)
$adrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0051-*.md' -File)
$recoveryAdrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0053-*.md' -File)
$reports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-005-*.md' -File)
$diagnosticReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-005A-*.md' -File)
$interactionReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-006-*.md' -File)
$disconnectReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-007-*.md' -File)
$recoveryReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-007A-*.md' -File)
if ($taskFiles.Count -ne 1 -or $runbooks.Count -ne 1 -or $diagnosticTasks.Count -ne 1 -or
    $diagnosticRunbooks.Count -ne 1 -or $interactionTasks.Count -ne 1 -or
    $interactionRunbooks.Count -ne 1 -or $disconnectTasks.Count -ne 1 -or
    $disconnectRunbooks.Count -ne 1 -or $recoveryTasks.Count -ne 1 -or
    $recoveryRunbooks.Count -ne 1 -or $adrs.Count -ne 1 -or $recoveryAdrs.Count -ne 1 -or $reports.Count -ne 1 -or
    $diagnosticReports.Count -ne 1 -or $interactionReports.Count -ne 1 -or
    $disconnectReports.Count -ne 1 -or $recoveryReports.Count -ne 1) {
    throw 'FE-005, FE-005A, FE-006, FE-007 and FE-007A task/runbook/report candidates plus ADR must be unique'
}
foreach ($file in @($taskFiles + $runbooks + $diagnosticTasks + $diagnosticRunbooks + $interactionTasks + $interactionRunbooks + $disconnectTasks + $disconnectRunbooks + $recoveryTasks + $recoveryRunbooks + $adrs + $recoveryAdrs + $reports + $diagnosticReports + $interactionReports + $disconnectReports + $recoveryReports)) {
    $relative = $file.FullName.Substring($repo.Length + 1)
    & git -C $repo ls-files --error-unmatch -- $relative 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "FE-005 documentation is not tracked: $relative" }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-005 region removal and name-only search contracts'
