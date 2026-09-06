[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'deploy\p2-003\runtime-results'
$validator = Join-Path $PSScriptRoot 'validate-p2-003d.ps1'
$evidenceValidator = Join-Path $root 'deploy\p2-003\scripts\validate-egress-evidence.sh'
$temporary = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-p2-003-evidence-" + [guid]::NewGuid().ToString('N'))
$evidenceCaseFile = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-p2-003-evidence-case-" + [guid]::NewGuid().ToString('N') + '.txt')
$cleanupFailures = New-Object 'System.Collections.Generic.List[string]'

function Add-CleanupFailure {
    param([string]$Resource, [string]$Detail)

    $message = if ([string]::IsNullOrWhiteSpace($Detail)) { $Resource } else { $Resource + ': ' + $Detail }
    [void]$script:cleanupFailures.Add($message)
    Write-Output ('CLEANUP ' + $Resource + '=BLOCKED')
}

function Remove-TestPath {
    param(
        [string]$Path,
        [string]$Resource,
        [switch]$Recurse
    )

    try {
        if (-not (Test-Path -LiteralPath $Path -ErrorAction Stop)) { return }
        if ($Recurse) {
            Remove-Item -LiteralPath $Path -Recurse -Force -ErrorAction Stop
        }
        else {
            Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
        }
        if (Test-Path -LiteralPath $Path -ErrorAction Stop) {
            throw 'path remains after removal'
        }
    }
    catch {
        Add-CleanupFailure $Resource 'artifact removal failed'
    }
}

try {
    $gitCommand = (Get-Command git.exe -ErrorAction Stop).Source
    $gitRoot = Split-Path (Split-Path $gitCommand -Parent) -Parent
    $bash = Join-Path $gitRoot 'bin\bash.exe'
    if (-not (Test-Path -LiteralPath $bash)) {
        throw 'Git Bash is required for structural evidence regression tests'
    }
    $syncRuntimeTest = Join-Path $PSScriptRoot 'test-p2-003-sync-runtime.sh'
    & $bash $syncRuntimeTest *> $null
    if ($LASTEXITCODE -ne 0) {
        throw 'sync-now runtime helper regression failed'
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

    $composeRoot = Join-Path $temporary 'compose-cases'
    Copy-Item -LiteralPath (Join-Path $root 'deploy\p2-003') -Destination $composeRoot -Recurse
    $composeCase = Join-Path $composeRoot 'docker-compose.yml'
    $envCase = Join-Path $composeRoot '.env.example'
    $runtimeCase = Join-Path $composeRoot 'runtime-results'

    function Assert-StaticValidatorFails([string]$Name, [string]$ComposeText) {
        [IO.File]::WriteAllText($composeCase, $ComposeText, (New-Object Text.UTF8Encoding($false)))
        & $validator -ComposeFile $composeCase -EnvFile $envCase -RuntimeResultsDirectory $runtimeCase *> $null
        if ($LASTEXITCODE -eq 0) {
            throw "negative Compose topology unexpectedly passed: $Name"
        }
    }

    $nginxCase = Join-Path $composeRoot 'nginx\remote-ops-p2-003.conf.template'
    $nginxText = [IO.File]::ReadAllText($nginxCase)
    function Assert-NginxValidatorFails([string]$Name, [string]$NginxText) {
        [IO.File]::WriteAllText($nginxCase, $NginxText, (New-Object Text.UTF8Encoding($false)))
        & $validator -ComposeFile $composeCase -EnvFile $envCase -RuntimeResultsDirectory $runtimeCase *> $null
        if ($LASTEXITCODE -eq 0) {
            throw "negative Nginx body-size topology unexpectedly passed: $Name"
        }
    }
    Assert-NginxValidatorFails 'Guacamole location missing unlimited override' (
        $nginxText -replace '(?m)^\s+client_max_body_size 0;\s*\r?\n', '')
    Assert-NginxValidatorFails 'unlimited body size moved to server scope' (
        $nginxText.Replace('client_max_body_size 1m;', 'client_max_body_size 0;'))

    $composeText = [IO.File]::ReadAllText($composeCase)
    $apiProxmoxPriorityPattern = '(?ms)(^  api:\r?\n.*?^      api-ingress:\r?\n        gw_priority: 0\r?\n)(^      proxmox-egress:\r?\n        gw_priority: 100\r?\n)'
    $apiWithoutProxmox = [regex]::Replace(
        $composeText,
        $apiProxmoxPriorityPattern,
        [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $match.Groups[1].Value })
    Assert-StaticValidatorFails 'API missing proxmox-egress' $apiWithoutProxmox
    Assert-StaticValidatorFails 'wrong proxmox-egress member' (
        $composeText.Replace('networks: [app-db, feishu-egress]', 'networks: [app-db, feishu-egress, proxmox-egress]'))
    $revokeWorkerPattern = '(?ms)(^  revoke-worker:\r?\n.*?)(?=^  gateway-db:)'
    $revokeWorkerBlock = [regex]::Match($composeText, $revokeWorkerPattern).Value
    if ([string]::IsNullOrWhiteSpace($revokeWorkerBlock)) { throw 'revoke-worker block is missing from negative test fixture' }
    function Replace-RevokeWorkerBlock([string]$Text, [string]$Replacement) {
        return [regex]::Replace($Text, $revokeWorkerPattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $Replacement })
    }
    Assert-StaticValidatorFails 'revoke-worker missing PVE URL' (
        Replace-RevokeWorkerBlock $composeText ($revokeWorkerBlock -replace '(?m)^\s+APP_PROXMOX_API_BASE_URL:.*\r?\n', ''))
    Assert-StaticValidatorFails 'revoke-worker missing PVE token' (
        Replace-RevokeWorkerBlock $composeText ($revokeWorkerBlock.Replace(', proxmox_api_token', '')))
    Assert-StaticValidatorFails 'revoke-worker missing PVE network' (
        Replace-RevokeWorkerBlock $composeText ($revokeWorkerBlock -replace '(?ms)^    networks:\r?\n.*?^      proxmox-egress:\r?\n        gw_priority: 100\r?\n', '    networks:`n      app-db:`n        gw_priority: 0`n      remote-ops-control:`n        gw_priority: 0`n'))
    $proxmoxBlockPattern = '(?ms)(^  proxmox-egress:\r?\n.*?)(?=^  [A-Za-z0-9_-]+:\r?$|^volumes:|^secrets:)'
    $proxmoxBlock = [regex]::Match($composeText, $proxmoxBlockPattern).Value
    if ([string]::IsNullOrWhiteSpace($proxmoxBlock)) { throw 'Proxmox egress network block is missing from negative test fixture' }
    function Replace-ProxmoxBlock([string]$Text, [string]$Replacement) {
        return [regex]::Replace($Text, $proxmoxBlockPattern, [System.Text.RegularExpressions.MatchEvaluator]{ param($match) $Replacement })
    }
    Assert-StaticValidatorFails 'proxmox-egress internal' (
        Replace-ProxmoxBlock $composeText ($proxmoxBlock.Replace('    driver: bridge', "    internal: true`n    driver: bridge")))
    Assert-StaticValidatorFails 'proxmox-egress masquerade disabled' (
        Replace-ProxmoxBlock $composeText ($proxmoxBlock.Replace('enable_ip_masquerade: "true"', 'enable_ip_masquerade: "false"')))
    Assert-StaticValidatorFails 'proxmox-egress ICC enabled' (
        Replace-ProxmoxBlock $composeText ($proxmoxBlock.Replace('enable_icc: "false"', 'enable_icc: "true"')))
    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: P2-003 runtime evidence, Nginx body-size, and Proxmox-egress negative cases are rejected'
    exit 0
} finally {
    Remove-TestPath -Path $temporary -Resource 'temporary-directory' -Recurse
    Remove-TestPath -Path $evidenceCaseFile -Resource 'evidence-case-file'
    if ($script:cleanupFailures.Count -gt 0) {
        Write-Output ('CLEANUP_FAILURES=' + ($script:cleanupFailures -join '; '))
        Write-Output 'RESULT: BLOCKED'
        throw ('FE012_BLOCKED_CLEANUP: ' + ($script:cleanupFailures -join '; '))
    }
}
