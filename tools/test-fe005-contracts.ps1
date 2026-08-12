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
Require $packageBuilder 'FE-007B-\*\.md' 'FE-007B recovery task inclusion'
Require $packageBuilder 'FE-007C-\*\.md' 'FE-007C tunnel/status task inclusion'
Require $packageBuilder 'FE-007D-\*\.md' 'FE-007D listener/portable-ZIP task inclusion'
Require $packageBuilder 'FE-007E-\*\.md' 'FE-007E runtime fallback/browser task inclusion'
Require $packageBuilder 'ADR-0047-\*\.md' 'frontend deployment ADR inclusion'
Require $packageBuilder 'ADR-0048-\*\.md' 'release lifecycle ADR inclusion'
Require $packageBuilder 'ADR-0051-\*\.md' 'FE-005 ADR inclusion'
Require $packageBuilder 'ADR-0052-\*\.md' 'FE-007 ADR inclusion'
Require $packageBuilder 'ADR-0054-\*\.md' 'FE-007B ADR inclusion'
Require $packageBuilder 'ADR-0055-\*\.md' 'FE-007C ADR inclusion'
Require $packageBuilder 'ADR-0056-\*\.md' 'FE-007D ADR inclusion'
Require $packageBuilder 'ADR-0057-\*\.md' 'FE-007E ADR inclusion'
Require $packageBuilder 'FE-007E-\*\.md first' 'FE-007E current execution entry'
Require $packageBuilder 'FE-005-remote-ops-v' 'FE-005 package name'
if ($packageBuilder -match 'Company Ubuntu execution: read docs/development/FE-007A-\*\.md first') {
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
$recoveryTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-007B-*.md' -File)
$recoveryRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-007B-*.md' -File)
$lifecycleTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-007C-*.md' -File)
$lifecycleRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-007C-*.md' -File)
$listenerTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-007D-*.md' -File)
$listenerRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-007D-*.md' -File)
$runtimeTasks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'FE-007E-*.md' -File)
$runtimeRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-007E-*.md' -File)
$recoveryRunbookText = if ($recoveryRunbooks.Count -eq 1) { Get-Content -Raw -LiteralPath $recoveryRunbooks[0].FullName } else { '' }
$adrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0051-*.md' -File)
$recoveryAdrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0054-*.md' -File)
$lifecycleAdrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0055-*.md' -File)
$listenerAdrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0056-*.md' -File)
$runtimeAdrs = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/adr') -Filter 'ADR-0057-*.md' -File)
$reports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-005-*.md' -File)
$diagnosticReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-005A-*.md' -File)
$interactionReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-006-*.md' -File)
$recoveryReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-007B-*.md' -File)
$lifecycleReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-007C-*.md' -File)
$listenerReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-007D-*.md' -File)
$runtimeReports = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/reports') -Filter 'FE-007E-*.md' -File)
if ($taskFiles.Count -ne 1 -or $runbooks.Count -ne 1 -or $diagnosticTasks.Count -ne 1 -or
    $diagnosticRunbooks.Count -ne 1 -or $interactionTasks.Count -ne 1 -or
    $interactionRunbooks.Count -ne 1 -or $recoveryTasks.Count -ne 1 -or
    $recoveryRunbooks.Count -ne 1 -or $lifecycleTasks.Count -ne 1 -or $lifecycleRunbooks.Count -ne 1 -or
    $listenerTasks.Count -ne 1 -or $listenerRunbooks.Count -ne 1 -or
    $runtimeTasks.Count -ne 1 -or $runtimeRunbooks.Count -ne 1 -or
    $adrs.Count -ne 1 -or $recoveryAdrs.Count -ne 1 -or $lifecycleAdrs.Count -ne 1 -or $listenerAdrs.Count -ne 1 -or $runtimeAdrs.Count -ne 1 -or $reports.Count -ne 1 -or
    $diagnosticReports.Count -ne 1 -or $interactionReports.Count -ne 1 -or
    $recoveryReports.Count -ne 1 -or $lifecycleReports.Count -ne 1 -or $listenerReports.Count -ne 1 -or $runtimeReports.Count -ne 1) {
    throw 'FE-005 through FE-007E task/runbook/report candidates plus ADR must be unique'
}
foreach ($file in @($taskFiles + $runbooks + $diagnosticTasks + $diagnosticRunbooks + $interactionTasks + $interactionRunbooks + $recoveryTasks + $recoveryRunbooks + $lifecycleTasks + $lifecycleRunbooks + $listenerTasks + $listenerRunbooks + $runtimeTasks + $runtimeRunbooks + $adrs + $recoveryAdrs + $lifecycleAdrs + $listenerAdrs + $runtimeAdrs + $reports + $diagnosticReports + $interactionReports + $recoveryReports + $lifecycleReports + $listenerReports + $runtimeReports)) {
    $relative = $file.FullName.Substring($repo.Length + 1)
    & git -C $repo ls-files --error-unmatch -- $relative 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "FE-005 documentation is not tracked: $relative" }
}
if ($recoveryRunbookText -notmatch 'OLD_IDEMPOTENCY_KEY=GUACAMOLE_NEW_INTENT_REQUIRED' -or
    $recoveryRunbookText -notmatch 'REVOKE_WORKER_CONSUMED=PASS\|FAIL\|PENDING') {
    throw 'FE-007B runbook must include stale-key and revoke-worker evidence fields'
}
$lifecycleRunbookText = if ($lifecycleRunbooks.Count -eq 1) { Get-Content -Raw -LiteralPath $lifecycleRunbooks[0].FullName } else { '' }
if ($lifecycleRunbookText -notmatch 'SESSION_STATUS_REQUESTS=PASS\|FAIL\|PENDING' -or
    $lifecycleRunbookText -notmatch 'SERVER_TUNNEL_CLOSE=PASS\|FAIL\|PENDING' -or
    $lifecycleRunbookText -notmatch 'TAB_SWITCH_PROMPT=PASS\|FAIL\|PENDING' -or
    $lifecycleRunbookText -notmatch 'AUTO_STATUS_REFRESH=PASS\|FAIL\|PENDING') {
    throw 'FE-007C runbook must include tunnel/status-refresh evidence fields'
}
$listenerRunbookText = if ($listenerRunbooks.Count -eq 1) { Get-Content -Raw -LiteralPath $listenerRunbooks[0].FullName } else { '' }
if ($listenerRunbookText -notmatch 'HISTORICAL / SUPERSEDED_BY_FE-007E' -or
    $listenerRunbookText -match '当前入口') {
    throw 'FE-007D runbook must be historical and cannot remain a current execution entry'
}
if ($listenerRunbookText -notmatch 'LISTENER_REGISTERED=PASS\|FAIL' -or
    $listenerRunbookText -notmatch 'ZIP_ENTRY_EXTRACTION=PASS\|FAIL' -or
    $listenerRunbookText -notmatch 'SESSION_STATUS_REQUESTS=PASS\|FAIL\|PENDING') {
    throw 'FE-007D runbook must include listener and portable-ZIP evidence fields'
}
$runtimeRunbookText = if ($runtimeRunbooks.Count -eq 1) { Get-Content -Raw -LiteralPath $runtimeRunbooks[0].FullName } else { '' }
if ($runtimeRunbookText -notmatch 'REVOKE_OUTBOX_CONSUMED=PASS\|FAIL\|PENDING' -or
    $runtimeRunbookText -notmatch 'OLD_TICKET_NEW_EVENT=409\|OTHER\|PENDING' -or
    $runtimeRunbookText -notmatch 'SYNC_API_WORKER_ONLY=PASS\|FAIL\|PENDING' -or
    $runtimeRunbookText -notmatch 'FAILED_LEASE_LABEL=PASS\|FAIL\|PENDING') {
    throw 'FE-007E runbook must include expiry, stale-ticket, worker-only and failed-lease evidence fields'
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-005 region removal and name-only search contracts'
