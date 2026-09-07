$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Require-Text([string]$Path, [string]$Pattern, [string]$Message) {
    $text = (Get-Content -Raw -LiteralPath $Path).Replace("`r`n", "`n").Replace("`r", "`n")
    if ($text -notmatch $Pattern) { throw $Message }
}

$volume = Join-Path $repo 'deploy\p2-003\scripts\fe012-16a-transfer-volume-diagnostic.sh'
$probe = Join-Path $repo 'deploy\p2-003\scripts\fe012-16a-guacd-probe.sh'
$observer = Join-Path $repo 'deploy\p2-003\scripts\fe012-16d-control-path-observer.sh'
$builder = Join-Path $repo 'tools\build-fe012-16ad-diagnostic-candidate.ps1'
$manualMatches = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs\development') -Filter 'FE-012-16AD-*.md' -File)
$taskMatches = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs\tasks') -Filter 'FE-012-17-16A-16D*.md' -File)
if ($manualMatches.Count -ne 1 -or $taskMatches.Count -ne 1) { throw 'diagnostic manual/task discovery must resolve exactly one file each' }
$manual = $manualMatches[0].FullName
$task = $taskMatches[0].FullName
foreach ($path in @($volume, $probe, $observer, $builder, $manual, $task)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "missing diagnostic contract file: $path" }
}

Require-Text $volume 'GUACD_RUNTIME_IDENTITY_MISMATCH' '16A must verify the actual guacd uid/gid'
Require-Text $volume 'TRANSFER_MOUNT_CONTRACT_MISMATCH' '16A must verify the exact rw volume mount'
Require-Text $volume 'GUACD_EXTRA_MOUNT_REJECTED' '16A must reject additional guacd mounts'
Require-Text $volume 'LEASE_NUMERIC_PERMISSION_MISMATCH' '16A must reject wrong lease numeric permissions'
Require-Text $volume 'DOWNLOAD_NUMERIC_PERMISSION_MISMATCH' '16A must reject wrong Download numeric permissions'
Require-Text $volume 'create/open/write/close/delete=PASS' '16A must exercise the real numeric identity boundary'
Require-Text $volume 'LEASE_ID_DIGEST:' '16A output must correlate an opaque lease digest'
Require-Text $volume 'DRIVE_PATH_DIGEST:' '16A must bind the authorized drive path without returning it'
Require-Text $volume 'docker exec -i' '16A must pass the bounded probe over stdin'
Require-Text $volume 'CONNECTION_GENERATION:' '16A must bind the production connection generation'
Require-Text $probe 'TRANSFER_ROOT_REALPATH_MISMATCH' 'guacd probe must reject a non-canonical root'
Require-Text $probe 'DOWNLOAD_DIRECTORY_SYMLINK' 'guacd probe must reject a symlinked Download directory'
Require-Text $observer 'duration >= 60 && duration <= 600' '16D observation must be bounded'
Require-Text $observer 'GATEWAY_TO_API_HEALTH' '16D must distinguish Gateway to API health'
Require-Text $observer 'event=STATUS_POLL' '16D must correlate production monitor events'
Require-Text $observer 'OBSERVED_EPOCH_MS' '16D must provide an absolute comparable observation time'
Require-Text $observer '/proc/uptime' '16D must retain a monotonic observation clock'
Require-Text $observer 'LAYER=GATEWAY_ROUTE' '16D must capture the Gateway extension route status'
Require-Text $observer 'LAYER=API_CONTROL' '16D must capture the API control route status'
Require-Text $observer 'protocol=\$lease_digest' '16D must filter Java events to the target lease digest'
Require-Text $observer 'hmac\.new' 'low-entropy network addresses must use a per-run HMAC'
Require-Text $builder 'DIAGNOSTIC_ONLY' 'candidate must be visibly diagnostic-only'
Require-Text $builder 'NOT_RELEASE' 'candidate must be visibly non-release'
Require-Text $builder '--pull=never' 'candidate build must not pull dependencies'
Require-Text $builder 'status --porcelain --untracked-files=all' 'candidate must reject untracked source inputs'
Require-Text $builder 'FE012_DIAGNOSTIC_JAR_PATH' 'override must bind the candidate JAR read-only'
Require-Text $builder 'Expand-Archive' 'candidate must be extracted and read back'
Require-Text $builder 'CreateEntryFromFile' 'candidate ZIP entries must use portable forward-slash names'
Require-Text $builder 'Assert-JarSourceCommit' 'candidate must verify JAR source binding'
Require-Text $builder 'Assert-Utf8Lf' 'candidate text contracts must be LF-only without BOM'
Require-Text $manual 'deploy/validate/rollback' 'manual must forbid broad release operations'
Require-Text $task '16C' 'task must retain the post-freeze Docker 29 evidence ordering'

$bytes = [IO.File]::ReadAllBytes($builder)
if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xEF -and $bytes[1] -eq 0xBB -and $bytes[2] -eq 0xBF) {
    throw 'builder must be UTF-8 without BOM'
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE012_16AD_DIAGNOSTIC_CANDIDATE_CONTRACT'
