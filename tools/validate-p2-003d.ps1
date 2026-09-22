[CmdletBinding()]
param(
    [string]$ComposeFile,
    [string]$EnvFile,
    [string]$RuntimeResultsDirectory
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repoRoot = (Resolve-Path (Join-Path $scriptRoot '..')).Path
if ([string]::IsNullOrWhiteSpace($ComposeFile)) { $ComposeFile = Join-Path $scriptRoot '..\\deploy\\p2-003\\docker-compose.yml' }
if ([string]::IsNullOrWhiteSpace($EnvFile)) { $EnvFile = Join-Path $scriptRoot '..\\deploy\\p2-003\\.env.example' }
$compose = (Resolve-Path $ComposeFile).Path
$deployDir = Split-Path $compose -Parent
if ([string]::IsNullOrWhiteSpace($RuntimeResultsDirectory)) {
    $RuntimeResultsDirectory = Join-Path $deployDir 'runtime-results'
}
$runtimeResults = (Resolve-Path $RuntimeResultsDirectory).Path

function Fail([string]$Reason) {
    Write-Output 'RESULT: FAIL'
    Write-Output "REASON: $Reason"
    exit 1
}

function Remove-OwnedCustomEnv([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { return }
    try {
        if (-not (Test-Path -LiteralPath $Path)) { return }
        Remove-Item -LiteralPath $Path -Force -ErrorAction Stop
        if (Test-Path -LiteralPath $Path) {
            throw "custom env file remains after cleanup: $Path"
        }
    }
    catch {
        Write-Output 'BLOCKED_CODE=CUSTOM_ENV_CLEANUP_FAILED'
        throw "BLOCKED: custom env cleanup failed: $($_.Exception.Message)"
    }
}

function Test-SyncWorkerTopology([string]$Text) {
    $block = [regex]::Match($Text, '(?ms)^  sync-worker:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
    if ([string]::IsNullOrWhiteSpace($block)) { return $false }
    return $block -match 'networks:\s*\[app-db, feishu-egress\]'
}

function Test-ApiTopology([string]$Text) {
    $block = [regex]::Match($Text, '(?ms)^  api:\r?\n.*?(?=^  [A-Za-z0-9_-]+:\r?$|^  sync-worker:)').Value
    if ([string]::IsNullOrWhiteSpace($block)) { return $false }
    if ($block -match 'networks:\s*\[app-db, remote-ops-control, api-ingress, proxmox-egress\]') { return $true }
    return ($block -match '(?ms)^      app-db:\s*\r?\n\s+gw_priority:\s*0\s*$' -and
        $block -match '(?ms)^      remote-ops-control:\s*\r?\n\s+gw_priority:\s*0\s*$' -and
        $block -match '(?ms)^      api-ingress:\s*\r?\n\s+gw_priority:\s*0\s*$' -and
        $block -match '(?ms)^      proxmox-egress:\s*\r?\n\s+gw_priority:\s*100\s*$')
}

function Test-RevokeWorkerTopology([string]$Text) {
    $block = [regex]::Match($Text, '(?ms)^  revoke-worker:\r?\n.*?(?=^  [A-Za-z0-9_-]+:\r?$|^volumes:|^networks:|^secrets:)').Value
    if ([string]::IsNullOrWhiteSpace($block)) { return $false }
    $exactList = $block -match 'networks:\s*\[app-db, remote-ops-control, proxmox-egress\]'
    $exactMap = $block -match '(?ms)^    networks:\r?\n      app-db:\r?\n        gw_priority:\s*0\s*\r?\n      remote-ops-control:\r?\n        gw_priority:\s*0\s*\r?\n      proxmox-egress:\r?\n        gw_priority:\s*100\s*$'
    if (-not ($exactList -or $exactMap)) { return $false }
    foreach ($forbidden in @('api-ingress', 'gateway-ingress', 'operator-ingress', 'guac-backend', 'rdp-egress', 'feishu-egress')) {
        if ($block -match [regex]::Escape($forbidden)) { return $false }
    }
    foreach ($variable in @('APP_PROXMOX_API_BASE_URL', 'APP_PROXMOX_CA_CERT_FILE', 'APP_PROXMOX_TIMEOUT_SECONDS', 'APP_PROXMOX_REFRESH_BUDGET_SECONDS', 'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS')) {
        if ($block -notmatch [regex]::Escape($variable)) { return $false }
    }
    foreach ($secret in @('proxmox_api_token', 'proxmox_ca_bundle.crt')) {
        if ($block -notmatch [regex]::Escape($secret)) { return $false }
    }
    return $true
}

function Test-ProxmoxRefreshWorkerTopology([string]$Text) {
    $block = [regex]::Match($Text, '(?ms)^  proxmox-refresh-worker:\r?\n.*?(?=^  [A-Za-z0-9_-]+:\r?$|^volumes:|^networks:|^secrets:)').Value
    if ([string]::IsNullOrWhiteSpace($block)) { return $false }
    if ($block -notmatch 'command:\s*\["python",\s*"-m",\s*"app\.tasks\.proxmox_refresh_scheduler"\]') { return $false }
    if ($block -notmatch '(?m)^    stop_grace_period:\s*5s\s*$') { return $false }
    if ($block -notmatch 'networks:\s*\r?\n\s+app-db:\r?\n\s+gw_priority:\s*0\r?\n\s+proxmox-egress:\r?\n\s+gw_priority:\s*100') { return $false }
    if ($block -notmatch 'secrets:\s*\[app_db_password,\s*proxmox_api_token,\s*proxmox_ca_bundle\.crt\]') { return $false }
    foreach ($variable in @(
        'APP_PROXMOX_API_BASE_URL',
        'APP_PROXMOX_CA_CERT_FILE',
        'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED',
        'APP_PROXMOX_BACKGROUND_REFRESH_TARGET_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_LEAD_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_INTERVAL_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_BATCH_SIZE',
        'APP_PROXMOX_BACKGROUND_REFRESH_ROUND_BUDGET_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_REQUEST_TIMEOUT_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_CONCURRENCY',
        'APP_PROXMOX_BACKGROUND_REFRESH_MIN_START_GAP_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_CLAIM_LEASE_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_BASE_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_MAX_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_SUCCESS_JITTER_SECONDS',
        'APP_PROXMOX_BACKGROUND_REFRESH_FAILURE_JITTER_RATIO'
    )) {
        if ($block -notmatch [regex]::Escape($variable)) { return $false }
    }
    foreach ($forbidden in @(
        'ports:', 'volumes:', 'docker.sock', 'gateway', 'feishu', 'guacamole',
        'guac-transfer', 'app_gateway_key', 'app_control_key', 'app_event_key',
        'feishu_app_secret', 'feishu_base_app_token', 'gateway_tls_ca'
    )) {
        if ($block -match [regex]::Escape($forbidden)) { return $false }
    }
    if ($block -notmatch '(?ms)healthcheck:\r?\n\s+test:\s*\["CMD",\s*"/usr/local/bin/remote-ops-runtime-env",\s*"python",\s*"-m",\s*"app\.tasks\.proxmox_refresh_scheduler",\s*"--health"\]') { return $false }
    return $true
}

function Test-ProxmoxTopology([string]$Text) {
    if (-not (Test-ApiTopology $Text)) { return $false }
    if (-not (Test-RevokeWorkerTopology $Text)) { return $false }
    foreach ($service in @('sync-worker','gateway-migrate','gateway','gateway-worker','guacamole','guac-db','guac-db-init','guacd')) {
        $block = [regex]::Match($Text, '(?ms)^  ' + [regex]::Escape($service) + ':\r?\n.*?(?=^  [A-Za-z0-9_-]+:\r?$|^volumes:|^networks:|^secrets:)').Value
        if ($block -match 'proxmox-egress') { return $false }
    }
    return $true
}

function Test-ProxmoxNetworkBlock([string]$Block) {
    if ([string]::IsNullOrWhiteSpace($Block)) { return $false }
    if ($Block -notmatch '(?m)^\s+internal:\s*false\s*$') { return $false }
    if ($Block -match '(?m)^\s+internal:\s*true\s*$') { return $false }
    if ($Block -notmatch '(?m)^\s+driver:\s*bridge\s*$') { return $false }
    if ($Block -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_ip_masquerade:\s*["'']?true["'']?\s*$') { return $false }
    if ($Block -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_icc:\s*["'']?false["'']?\s*$') { return $false }
    return $true
}

# This validator must parse identically in Windows PowerShell 5.1.  Keep its
# source ASCII-only; runtime payload values are exercised through a UTF-8 env
# file instead of embedding non-ASCII literals in this script.
$selfBytes = [IO.File]::ReadAllBytes($MyInvocation.MyCommand.Path)
if (@($selfBytes | Where-Object { $_ -gt 127 }).Count -ne 0) {
    Fail 'validator source must remain ASCII-only for PowerShell 5.1'
}

if (-not (Test-Path $compose)) { Fail 'compose file is missing' }
if (-not (Test-Path $EnvFile)) { Fail 'environment template is missing' }
$envText = Get-Content -Raw -LiteralPath (Resolve-Path $EnvFile)
$browserOriginValidator = Join-Path $deployDir 'scripts\validate-browser-origin.py'
$ubuntuPreflightScript = Join-Path $deployDir 'scripts\ubuntu-preflight.sh'
foreach ($originFile in @($browserOriginValidator, $ubuntuPreflightScript)) {
    if (-not (Test-Path -LiteralPath $originFile -PathType Leaf)) { Fail "browser-origin gate file is missing: $originFile" }
}
$browserOriginValidatorText = Get-Content -Raw -LiteralPath $browserOriginValidator
$ubuntuPreflightText = Get-Content -Raw -LiteralPath $ubuntuPreflightScript
foreach ($originContract in @('APP_CORS_ORIGINS', 'GATEWAY_BROWSER_ALLOWED_ORIGINS', 'GATEWAY_GUACAMOLE_BROWSER_ORIGIN', 'urlsplit', 'https', 'PLACEHOLDER_MARKERS', 'values must match exactly')) {
    if ($browserOriginValidatorText -notmatch [regex]::Escape($originContract)) { Fail "browser-origin validator contract is missing: $originContract" }
}
if ($ubuntuPreflightText -notmatch 'validate-browser-origin\.py') { Fail 'Ubuntu preflight must run the browser-origin validator' }
foreach ($originVariable in @('APP_CORS_ORIGINS', 'GATEWAY_BROWSER_ALLOWED_ORIGINS', 'GATEWAY_GUACAMOLE_BROWSER_ORIGIN')) {
    if ($envText -notmatch [regex]::Escape($originVariable)) { Fail "browser-origin variable is missing from the environment template: $originVariable" }
}
foreach ($egressVariable in @('P2_003_INGRESS_EGRESS_EVIDENCE_FILE', 'P2_003_FEISHU_EGRESS_EVIDENCE_FILE', 'P2_003_RDP_EGRESS_EVIDENCE_FILE', 'P2_003_PROXMOX_EGRESS_EVIDENCE_FILE')) {
    if ($envText -notmatch "(?m)^$egressVariable=") { Fail "$egressVariable is missing from the environment template" }
}
foreach ($fixtureVariable in @('P2_003E_FIXTURE_FILE', 'APP_PROXMOX_TIMEOUT_SECONDS', 'APP_PROXMOX_REFRESH_BUDGET_SECONDS', 'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS', 'APP_FEISHU_BASE_FIELD_MAPPING', 'APP_FEISHU_SYNC_PAGE_SIZE', 'APP_FEISHU_SYNC_TIMEOUT_SECONDS', 'APP_FEISHU_SYNC_MAX_RETRIES', 'APP_FEISHU_SYNC_INTERVAL_SECONDS', 'APP_P2_003E_ACCEPTANCE_UI_ENABLED', 'APP_P2_003E_ACCEPTANCE_GATE_TTL_SECONDS', 'GUACAMOLE_ENTRYPOINT_HOST_PATH')) {
    if ($envText -notmatch "(?m)^$fixtureVariable=") { Fail "$fixtureVariable is missing from the environment template" }
}
if ($envText -notmatch '(?m)^GATEWAY_HANDOFF_ALLOWED_PATHS=\[\]\s*$') { Fail 'environment template must fail closed with an empty handoff allowlist' }
$acceptanceGateScript = Join-Path $deployDir 'scripts\p2-003e-record-readiness.sh'
if (-not (Test-Path -LiteralPath $acceptanceGateScript)) { Fail 'P2-003E readiness gate script is missing' }
$acceptanceGateText = Get-Content -Raw -LiteralPath $acceptanceGateScript
foreach ($gateContract in @('--profile acceptance', 'p2-003e-readiness-gate', '--no-deps')) {
    if ($acceptanceGateText -notmatch [regex]::Escape($gateContract)) { Fail "P2-003E readiness gate must only orchestrate application readiness: $gateContract" }
}
if ($acceptanceGateText -match 'SELECT |mysql_scalar|app-mysql') { Fail 'P2-003E readiness gate Shell must not query the database directly' }
$fixtureTemplate = Join-Path $deployDir 'p2-003e-fixture.env.example'
if (-not (Test-Path -LiteralPath $fixtureTemplate)) { Fail 'P2-003E fixture template is missing' }
$fixturePrecheck = Join-Path $deployDir 'scripts\p2-003e-precheck.sh'
if (-not (Test-Path -LiteralPath $fixturePrecheck)) { Fail 'P2-003E fixture precheck is missing' }
$fixturePrecheckText = Get-Content -Raw -LiteralPath $fixturePrecheck
foreach ($fixtureContract in @('--profile acceptance', 'p2-003e-readiness', '--no-deps')) {
    if ($fixturePrecheckText -notmatch [regex]::Escape($fixtureContract)) { Fail "P2-003E fixture precheck must only orchestrate application readiness: $fixtureContract" }
}
if ($fixturePrecheckText -match 'SELECT |mysql_scalar|app-mysql') { Fail 'P2-003E Shell precheck must not query the database directly' }
$catalogBindingVerifier = Join-Path $deployDir 'scripts\verify-guacamole-catalog-binding.sh'
if (-not (Test-Path -LiteralPath $catalogBindingVerifier)) { Fail 'running Guacamole catalog binding verifier is missing' }
$catalogBindingVerifierText = Get-Content -Raw -LiteralPath $catalogBindingVerifier
foreach ($catalogBindingContract in @('REMOTE_OPS_CONNECTION_CATALOG_FILE', 'sha256sum', 'Guacamole must be running', 'reload-guacamole-catalog', 'guacamole-running-catalog-matches-host')) {
    if ($catalogBindingVerifierText -notmatch [regex]::Escape($catalogBindingContract)) { Fail "running Guacamole catalog binding contract is missing: $catalogBindingContract" }
}
$ubuntuPreflightText = Get-Content -Raw -LiteralPath $ubuntuPreflightScript
foreach ($imageReferenceContract in @('API_IMAGE', 'GATEWAY_IMAGE', 'runtime-image-references-match-manifest', 'must match the frozen offline image Manifest')) {
    if ($ubuntuPreflightText -notmatch [regex]::Escape($imageReferenceContract)) { Fail "Ubuntu preflight image reference contract is missing: $imageReferenceContract" }
}
foreach ($readinessText in @($fixturePrecheckText, $acceptanceGateText)) {
    if ($readinessText -notmatch 'verify-guacamole-catalog-binding\.sh') { Fail 'P2-003E readiness entrypoints must reject a stale running Guacamole catalog' }
}
$deployGitIgnore = Get-Content -Raw -LiteralPath (Join-Path $deployDir '.gitignore')
if ($deployGitIgnore -notmatch '(?m)^runtime/p2-003e-fixture\.env\r?$') { Fail 'P2-003E company fixture is not ignored' }
$composeText = Get-Content -Raw -LiteralPath $compose
$textExtensions = @('.yml', '.yaml', '.env', '.example', '.sh', '.ps1', '.md', '.json', '.txt')
$allFiles = Get-ChildItem -LiteralPath $deployDir -Recurse -File | Where-Object {
    $_.FullName -notlike '*\offline-images\*' -and $_.FullName -notlike '*\dist\*' -and
    ($textExtensions -contains $_.Extension.ToLowerInvariant() -or $_.Name -like 'Dockerfile*')
}
foreach ($file in $allFiles) {
    $bytes = [IO.File]::ReadAllBytes($file.FullName)
    if ($bytes -contains 13) { Fail "CRLF detected in $($file.FullName)" }
}

$runtimeValidateScript = Join-Path $deployDir 'scripts\ubuntu-validate.sh'
if (-not (Test-Path -LiteralPath $runtimeValidateScript)) { Fail 'runtime validate script is missing' }
$runtimeValidateText = Get-Content -Raw -LiteralPath $runtimeValidateScript
$provenanceScript = Join-Path $deployDir 'scripts\validate-image-provenance.sh'
if (-not (Test-Path -LiteralPath $provenanceScript)) { Fail 'image provenance validator is missing' }
$provenanceText = Get-Content -Raw -LiteralPath $provenanceScript
foreach ($contract in @('baseline_image_id', 'baseline_original_revision', 'baseline_reference', 'build_mode', 'loaded image ID differs from Manifest', 'loaded custom image revision differs')) {
    if ($provenanceText -notmatch [regex]::Escape($contract)) { Fail "image provenance contract is missing: $contract" }
}
foreach ($entrypoint in @('ubuntu-deploy.sh', 'ubuntu-preflight.sh', 'ubuntu-validate.sh')) {
    $entrypointText = Get-Content -Raw -LiteralPath (Join-Path $deployDir "scripts\$entrypoint")
    if ($entrypointText -notmatch [regex]::Escape('bash "$ROOT_DIR/scripts/validate-image-provenance.sh"')) {
        Fail "$entrypoint must enforce image provenance"
    }
}

# Runtime validator contract checks.  These are deliberately textual guards
# for regressions that previously escaped local Compose-only validation.
if ($runtimeValidateText -notmatch '--project-name "\$project_name"') { Fail 'runtime validator must pin the Compose project name' }
if ($runtimeValidateText -match 'head -n 1') { Fail 'runtime network discovery must not select an arbitrary first match' }
if ($runtimeValidateText -notmatch 'HostConfig\.PortBindings') { Fail 'runtime validator must inspect HostConfig.PortBindings' }
if ($runtimeValidateText -notmatch 'https_proxy=|http_proxy=|all_proxy=') { Fail 'runtime health checks must clear lowercase proxy variables' }
if ($runtimeValidateText -notmatch '--noproxy ''\*''') { Fail 'runtime health checks must force direct curl access' }

$noHostPortBlock = [regex]::Match($runtimeValidateText, '(?ms)^assert_no_host_ports\(\).*?(?=^for service in app-mysql)').Value
if ([string]::IsNullOrWhiteSpace($noHostPortBlock)) { Fail 'no-host-port runtime assertion is missing' }
if ($noHostPortBlock -match 'NetworkSettings\.Ports') { Fail 'no-host-port assertion must not use NetworkSettings.Ports' }
if ($runtimeValidateText -notmatch '(?ms)^host_port_bindings\(\).*?HostConfig\.PortBindings') { Fail 'no-host-port assertion must use HostConfig.PortBindings' }

foreach ($serviceNetworkAssertion in @(
    'assert_network_set app-mysql app-db',
    'assert_network_set app-migrate app-db',
    'assert_network_set api app-db api-ingress proxmox-egress remote-ops-control',
    'assert_network_set sync-worker app-db feishu-egress',
    'assert_network_set revoke-worker app-db proxmox-egress remote-ops-control',
    'assert_network_set gateway-db gateway-db',
    'assert_network_set gateway-migrate gateway-db',
    'assert_network_set gateway gateway-db gateway-ingress guac-extension-control remote-ops-control',
    'assert_network_set gateway-worker gateway-db remote-ops-control',
    'assert_network_set guac-db guac-backend',
    'assert_network_set guac-db-init guac-backend',
    'assert_network_set guacd guac-backend rdp-egress',
    'assert_network_set guacamole guac-backend guac-extension-control operator-ingress'
)) {
    if ($runtimeValidateText -notmatch [regex]::Escape($serviceNetworkAssertion)) { Fail "runtime network matrix is missing: $serviceNetworkAssertion" }
}
foreach ($privateNetwork in @('app-db', 'gateway-db', 'remote-ops-control', 'guac-extension-control', 'guac-backend')) {
    if ($runtimeValidateText -notmatch [regex]::Escape($privateNetwork)) { Fail "private network key is missing: $privateNetwork" }
}
if ($runtimeValidateText -notmatch 'for network_key in app-db gateway-db remote-ops-control guac-extension-control guac-backend; do') { Fail 'private network Internal=true matrix is missing' }
if ($runtimeValidateText -notmatch 'assert_network_properties "\$network_key" true') { Fail 'private network Internal=true assertion is missing' }
if ($runtimeValidateText -notmatch 'running_services=\(' -or
    $runtimeValidateText -notmatch 'sync-worker revoke-worker' -or
    $runtimeValidateText -notmatch 'gateway-worker') {
    Fail 'all worker services must be included in the running-state matrix'
}
if ($runtimeValidateText -notmatch '\[\[ "\$running" == false \]\]' -or $runtimeValidateText -notmatch '\[\[ "\$status" == exited \]\]') {
    Fail 'one-shot validation must require stopped/exited state before ExitCode=0'
}

$extensionMembersLine = [regex]::Match($runtimeValidateText, '(?m)^extension_members=.*$').Value
$expectedMembersLine = [regex]::Match($runtimeValidateText, '(?m)^expected_members=.*$').Value
foreach ($line in @($extensionMembersLine, $expectedMembersLine)) {
    if ($line -notmatch "sed 's/\\r\$//'" -or $line -notmatch "sed '/\^\[\[:space:\]\]\*\$/d'" -or $line -notmatch 'sort -u') {
        Fail 'extension control member comparison must normalize CRLF, blank lines, and ordering'
    }
}

# Network labels are shared with the Phase 0 Guacamole POC.  Runtime discovery
# must scope every label lookup to the active Compose project and reject
# duplicates; the shared network_name_for helper is the single contract.
$networkNameFunction = [regex]::Match($runtimeValidateText, '(?ms)^network_name_for\(\).*?(?=^\}\r?$)').Value
if ([string]::IsNullOrWhiteSpace($networkNameFunction)) { Fail 'network_name_for helper is missing' }
foreach ($needle in @('--filter "label=com.docker.compose.project=${project_name}"', '--filter "label=com.docker.compose.network=${key}"', 'count=', 'not unique')) {
    if ($networkNameFunction -notlike "*$needle*") { Fail "network discovery contract is incomplete: $needle" }
}
if ($runtimeValidateText -notmatch 'extension_network="\$\(network_name_for guac-extension-control\)"') { Fail 'extension network must use project-scoped network_name_for' }
if ($runtimeValidateText -notmatch 'assert_ingress_network\(\)') { Fail 'ingress network assertion helper is missing' }
if ($runtimeValidateText -notmatch 'assert_controlled_egress_network\(\)' -or $runtimeValidateText -notmatch 'assert_controlled_egress_network feishu-egress sync-worker' -or $runtimeValidateText -notmatch 'assert_controlled_egress_network rdp-egress guacd' -or $runtimeValidateText -notmatch 'assert_controlled_egress_network proxmox-egress "api and revoke-worker"') { Fail 'controlled egress runtime network gate is missing' }
foreach ($evidenceVariable in @('P2_003_FEISHU_EGRESS_EVIDENCE_FILE', 'P2_003_RDP_EGRESS_EVIDENCE_FILE', 'P2_003_PROXMOX_EGRESS_EVIDENCE_FILE')) {
    if ($runtimeValidateText -notmatch [regex]::Escape($evidenceVariable)) { Fail "runtime egress evidence contract is missing: $evidenceVariable" }
}

# Minimal regression simulation: if a same-label P0 network exists first, the
# project-scoped selector must still choose the P2 network and read its options.
$simulatedNetworks = @(
    [pscustomobject]@{ Project = 'guacamole-poc'; Key = 'operator-ingress'; Name = 'guacamole-poc_operator-ingress'; Masquerade = 'unset' },
    [pscustomobject]@{ Project = 'remote-ops-p2'; Key = 'operator-ingress'; Name = 'remote-ops-p2_operator-ingress'; Masquerade = 'false' }
)
$selectedNetwork = @($simulatedNetworks | Where-Object { $_.Project -eq 'remote-ops-p2' -and $_.Key -eq 'operator-ingress' })
if ($selectedNetwork.Count -ne 1 -or $selectedNetwork[0].Name -ne 'remote-ops-p2_operator-ingress' -or $selectedNetwork[0].Masquerade -ne 'false') {
    Fail 'project-scoped network selection regression simulation failed'
}

if ($composeText -match '(?m)^\s+env_file\s*:') { Fail 'env_file is forbidden' }
if ($composeText -match '(?m)^\s+-\s*["'']?[^"'']*:3306:') { Fail 'database host port is published' }
if ($composeText -match '(?m)^\s+-\s*["'']?[^"'']*:4822:') { Fail 'guacd host port is published' }

$gatewayBlock = [regex]::Match($composeText, '(?ms)^  gateway:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($gatewayBlock)) { Fail 'gateway service block is missing' }
if ($gatewayBlock -match 'guac-backend') { Fail 'gateway joins guac-backend' }
if ($gatewayBlock -notmatch 'networks:\s*\[gateway-db, remote-ops-control, guac-extension-control, gateway-ingress\]') { Fail 'gateway network set is not exact' }
$apiBlock = [regex]::Match($composeText, '(?ms)^  api:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^  sync-worker:)').Value
if ([string]::IsNullOrWhiteSpace($apiBlock)) { Fail 'api service block is missing' }
if (-not (Test-ProxmoxTopology $composeText)) { Fail 'api/proxmox-egress network topology is not exact' }
foreach ($priorityContract in @(
    '(?ms)^      app-db:\r?\n\s+gw_priority:\s*0\s*$',
    '(?ms)^      remote-ops-control:\r?\n\s+gw_priority:\s*0\s*$',
    '(?ms)^      api-ingress:\r?\n\s+gw_priority:\s*0\s*$',
    '(?ms)^      proxmox-egress:\r?\n\s+gw_priority:\s*100\s*$'
)) {
    if ($apiBlock -notmatch $priorityContract) { Fail "api default gateway priority contract is missing: $priorityContract" }
}
foreach ($proxmoxRuntimeVariable in @('APP_PROXMOX_TIMEOUT_SECONDS', 'APP_PROXMOX_REFRESH_BUDGET_SECONDS', 'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS')) {
    if ($apiBlock -notmatch [regex]::Escape($proxmoxRuntimeVariable)) { Fail "api does not forward $proxmoxRuntimeVariable" }
}
$revokeWorkerBlock = [regex]::Match($composeText, '(?ms)^  revoke-worker:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($revokeWorkerBlock)) { Fail 'revoke-worker service block is missing' }
if (-not (Test-RevokeWorkerTopology $composeText)) { Fail 'revoke-worker PVE topology is not exact' }
if (-not (Test-ProxmoxRefreshWorkerTopology $composeText)) { Fail 'proxmox-refresh-worker topology is not exact' }
foreach ($proxmoxRuntimeVariable in @('APP_PROXMOX_API_BASE_URL', 'APP_PROXMOX_CA_CERT_FILE', 'APP_PROXMOX_TIMEOUT_SECONDS', 'APP_PROXMOX_REFRESH_BUDGET_SECONDS', 'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS')) {
    if ($revokeWorkerBlock -notmatch [regex]::Escape($proxmoxRuntimeVariable)) { Fail "revoke-worker does not forward $proxmoxRuntimeVariable" }
}
foreach ($requiredWorkerSecret in @('app_db_password', 'app_gateway_key', 'gateway_tls_ca', 'proxmox_api_token', 'proxmox_ca_bundle.crt')) {
    if ($revokeWorkerBlock -notmatch [regex]::Escape($requiredWorkerSecret)) { Fail "revoke-worker is missing required Secret: $requiredWorkerSecret" }
}
foreach ($forbiddenWorkerSecret in @('app_control_key', 'app_event_key', 'extension_key', 'api_tls_ca', 'api_tls_cert', 'api_tls_key', 'guac_db_password', 'guac_db_root_password', 'feishu_app_secret', 'feishu_base_app_token')) {
    if ($revokeWorkerBlock -match [regex]::Escape($forbiddenWorkerSecret)) { Fail "revoke-worker receives forbidden Secret: $forbiddenWorkerSecret" }
}
foreach ($workerPriorityContract in @(
    '(?ms)^      app-db:\r?\n\s+gw_priority:\s*0\s*$',
    '(?ms)^      remote-ops-control:\r?\n\s+gw_priority:\s*0\s*$',
    '(?ms)^      proxmox-egress:\r?\n\s+gw_priority:\s*100\s*$'
)) {
    if ($revokeWorkerBlock -notmatch $workerPriorityContract) { Fail "revoke-worker default gateway priority contract is missing: $workerPriorityContract" }
}
$refreshWorkerBlock = [regex]::Match($composeText, '(?ms)^  proxmox-refresh-worker:\r?\n.*?(?=^  [A-Za-z0-9_-]+:\r?$|^volumes:|^networks:|^secrets:)').Value
if ($refreshWorkerBlock -notmatch 'APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:\s*\$\{APP_PROXMOX_BACKGROUND_REFRESH_ENABLED:-false\}') { Fail 'refresh worker must default to disabled' }
$refreshSchedulerPath = Join-Path $repoRoot 'backend\app\tasks\proxmox_refresh_scheduler.py'
if (-not (Test-Path -LiteralPath $refreshSchedulerPath -PathType Leaf)) { Fail 'refresh scheduler module is missing' }
$refreshSchedulerText = Get-Content -Raw -LiteralPath $refreshSchedulerPath
foreach ($refreshCliMode in @('--health', '--settle-only')) {
    if ($refreshSchedulerText -notmatch [regex]::Escape($refreshCliMode)) { Fail "refresh scheduler mode contract is missing: $refreshCliMode" }
}
foreach ($refreshVariable in @(
    'APP_PROXMOX_BACKGROUND_REFRESH_TARGET_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_LEAD_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_INTERVAL_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_BATCH_SIZE',
    'APP_PROXMOX_BACKGROUND_REFRESH_ROUND_BUDGET_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_REQUEST_TIMEOUT_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_CONCURRENCY',
    'APP_PROXMOX_BACKGROUND_REFRESH_MIN_START_GAP_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_CLAIM_LEASE_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_BASE_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_BACKOFF_MAX_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_SUCCESS_JITTER_SECONDS',
    'APP_PROXMOX_BACKGROUND_REFRESH_FAILURE_JITTER_RATIO'
)) {
    if ($envText -notmatch "(?m)^$refreshVariable=") { Fail "refresh worker variable is missing from the environment template: $refreshVariable" }
}
$syncWorkerBlock = [regex]::Match($composeText, '(?ms)^  sync-worker:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($syncWorkerBlock)) { Fail 'sync-worker service block is missing' }
if (-not (Test-SyncWorkerTopology $composeText)) { Fail 'sync-worker must use only app-db and feishu-egress' }
if ($composeText -match '(?m)^  sync-once:\s*$') { Fail 'a second Feishu-egress service is forbidden' }
$feishuMembershipDeclarations = [regex]::Matches($composeText, 'networks:\s*\[app-db, feishu-egress\]').Count
if ($feishuMembershipDeclarations -ne 1) { Fail 'only persistent sync-worker may declare Feishu egress membership' }
# Negative regression: an accidental removal of the dedicated Feishu egress
# network must make the same topology assertion fail before a package can be
# frozen.  This avoids relying on an otherwise-successful Compose render alone.
$missingFeishuEgress = $composeText.Replace('networks: [app-db, feishu-egress]', 'networks: [app-db]')
if (Test-SyncWorkerTopology $missingFeishuEgress) { Fail 'sync-worker missing-Feishu-egress negative regression was not detected' }
foreach ($syncVariable in @('APP_FEISHU_API_BASE_URL', 'APP_FEISHU_BASE_FIELD_MAPPING', 'APP_FEISHU_SYNC_PAGE_SIZE', 'APP_FEISHU_SYNC_TIMEOUT_SECONDS', 'APP_FEISHU_SYNC_MAX_RETRIES', 'APP_FEISHU_SYNC_INTERVAL_SECONDS')) {
    if ($syncWorkerBlock -notmatch [regex]::Escape($syncVariable)) { Fail "sync-worker does not forward $syncVariable" }
}
if ($apiBlock -match 'feishu_app_secret|feishu_base_app_token|APP_FEISHU_BASE_|APP_FEISHU_SYNC_|APP_FEISHU_APP_ID') { Fail 'API receives out-of-scope Feishu sync configuration or Secret' }
if ($apiBlock -match 'guac_connection_catalog|GUACAMOLE_CONNECTION_CATALOG') { Fail 'API must not mount or read the company-only Guacamole catalog' }
$readinessGateBlock = [regex]::Match($composeText, '(?ms)^  p2-003e-readiness-gate:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($readinessGateBlock)) { Fail 'P2-003E readiness gate service is missing' }
if ($readinessGateBlock -notmatch 'profiles:\s*\["acceptance"\]' -or $readinessGateBlock -notmatch 'networks:\s*\[app-db\]') { Fail 'P2-003E readiness gate must remain on app-db only' }
foreach ($forbiddenGateInput in @('proxmox_api_token', 'gateway_tls_ca', 'app_gateway_key', 'feishu_app_secret', 'feishu_base_app_token')) {
    if ($readinessGateBlock -match [regex]::Escape($forbiddenGateInput)) { Fail "P2-003E readiness gate receives forbidden input: $forbiddenGateInput" }
}
if ($readinessGateBlock -notmatch 'guac_connection_catalog') { Fail 'P2-003E readiness gate must read the company-only catalog Secret' }
$catalogGenerator = Join-Path $deployDir 'scripts\p2-003e-generate-catalog.py'
if (-not (Test-Path -LiteralPath $catalogGenerator)) { Fail 'company-only catalog generator is missing' }
$catalogGeneratorText = Get-Content -Raw -LiteralPath $catalogGenerator
foreach ($catalogContract in @('getpass.getpass', 'encoding="iso-8859-1"', 'os.chmod(temporary, 0o600)', 'properties_escape')) {
    if ($catalogGeneratorText -notmatch [regex]::Escape($catalogContract)) { Fail "catalog generator contract is missing: $catalogContract" }
}
foreach ($certificateExceptionContract in @('parameter.ignore-cert=true', 'choice must be yes or no', 'TEST/DEDICATED')) {
    if ($catalogGeneratorText -notmatch [regex]::Escape($certificateExceptionContract)) { Fail "controlled RDP certificate exception generator contract is missing: $certificateExceptionContract" }
}
if ($catalogGeneratorText -match 'argparse|--password|--username|--hostname') { Fail 'catalog generator must not accept target or credential command-line arguments' }
if ($catalogGeneratorText -notmatch [regex]::Escape('^[A-Za-z0-9._-]{1,255}$')) { Fail 'catalog connection ID alphabet must be Java Properties key-safe' }
if ($catalogGeneratorText -match [regex]::Escape('^[A-Za-z0-9._:-]{1,255}$')) { Fail 'catalog connection ID must not allow the Java Properties colon delimiter' }
$readinessModule = Join-Path $repoRoot 'backend\app\p2_003e_readiness.py'
$readinessModuleText = Get-Content -Raw -LiteralPath $readinessModule
foreach ($certificateExceptionContract in @('parameter.ignore-cert', 'CATALOG_IGNORE_CERT_VALUE_INVALID', 'CATALOG_IGNORE_CERT_SCOPE_INVALID', 'EnvironmentType.TEST', 'WorkspacePolicy.DEDICATED', 'RemoteEnvironmentStatus.ENABLED')) {
    if ($readinessModuleText -notmatch [regex]::Escape($certificateExceptionContract)) { Fail "controlled RDP certificate exception readiness contract is missing: $certificateExceptionContract" }
}
$guacamoleBlock = [regex]::Match($composeText, '(?ms)^  guacamole:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($guacamoleBlock)) { Fail 'guacamole service block is missing' }
if ($guacamoleBlock -notmatch 'networks:\s*\[guac-backend, operator-ingress, guac-extension-control\]') { Fail 'guacamole network set is not exact' }
if ($guacamoleBlock -match 'app_db_password|gateway_db_password|gateway_key|control_key|event_key|api_tls_ca') { Fail 'guacamole receives an out-of-scope secret' }
$guacamoleWrapper = Join-Path $deployDir 'scripts\guacamole-entrypoint.sh'
if (-not (Test-Path -LiteralPath $guacamoleWrapper -PathType Leaf)) { Fail 'Guacamole Secret wrapper is missing' }
$guacamoleWrapperText = Get-Content -Raw -LiteralPath $guacamoleWrapper
foreach ($wrapperContract in @('MYSQL_PASSWORD_FILE=', 'REMOTE_OPS_EXTENSION_KEY_FILE=', 'REMOTE_OPS_GATEWAY_CA_FILE=', 'REMOTE_OPS_CONNECTION_CATALOG_FILE=', 'install -o guacamole -g guacamole -m 0400', 'runuser')) {
    if ($guacamoleWrapperText -notmatch [regex]::Escape($wrapperContract)) { Fail "Guacamole Secret wrapper contract is missing: $wrapperContract" }
}
if ($guacamoleWrapperText -notmatch '(?m)^export MYSQL_PASSWORD=') { Fail 'Guacamole wrapper must pass MYSQL_PASSWORD to the official entrypoint' }
foreach ($guacamoleServiceContract in @('user: "0:0"', 'entrypoint: ["/bin/bash", "/run/remote-ops/guacamole-entrypoint.sh"]', 'MYSQL_PASSWORD_FILE: /run/secrets/guac_db_password', 'GUACAMOLE_ENTRYPOINT_HOST_PATH')) {
    if ($guacamoleBlock -notmatch [regex]::Escape($guacamoleServiceContract)) { Fail "Guacamole service Secret contract is missing: $guacamoleServiceContract" }
}
if ($ubuntuPreflightText -notmatch 'GUACAMOLE_ENTRYPOINT_HOST_PATH') { Fail 'Ubuntu preflight must validate Guacamole Secret wrapper path' }
if (-not $ubuntuPreflightText.Contains('__DEFAULT_ZERO__') -or -not $ubuntuPreflightText.Contains('([{][}]|null)')) { Fail 'Ubuntu preflight must accept Compose-rendered empty zero-priority options' }
$migrationBlock = [regex]::Match($composeText, '(?ms)^  gateway-migrate:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
foreach ($forbiddenSecret in @('remote-ops-control','extension_key','api_tls_ca','gateway_tls_ca','api_tls_cert','api_tls_key','proxmox_api_token','proxmox_ca_bundle.crt','guac_db_password','guac_db_root_password','feishu_app_secret','feishu_base_app_token')) {
    if ($migrationBlock -match [regex]::Escape($forbiddenSecret)) { Fail "gateway-migrate has forbidden network or secret: $forbiddenSecret" }
}
if ($migrationBlock -notmatch 'gateway_db_password|gateway_key|control_key|event_key') { Fail 'gateway-migrate is missing required Gateway migration secrets' }
if ($composeText -notmatch '(?m)^  guac-extension-control:\s*\{[^}\r\n]*internal:\s*true[^}\r\n]*\}\s*$') { Fail 'extension control network is not internal' }
foreach ($networkName in @('api-ingress', 'gateway-ingress', 'operator-ingress')) {
    $networkBlock = [regex]::Match($composeText, "(?ms)^  ${networkName}:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:|^secrets:)").Value
    if ([string]::IsNullOrWhiteSpace($networkBlock)) { Fail "$networkName network definition is missing" }
    if ($networkBlock -match '(?m)^\s+internal:\s*true\s*$') { Fail "$networkName must be non-internal" }
    if ($networkBlock -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_ip_masquerade:\s*["'']?false["'']?\s*$') { Fail "$networkName must disable bridge IP masquerading" }
    if ($networkBlock -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_icc:\s*["'']?false["'']?\s*$') { Fail "$networkName must disable bridge inter-container connectivity" }
}
foreach ($networkName in @('feishu-egress', 'rdp-egress', 'proxmox-egress')) {
    $networkBlock = [regex]::Match($composeText, "(?ms)^  ${networkName}:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:|^secrets:)").Value
    if ([string]::IsNullOrWhiteSpace($networkBlock)) { Fail "$networkName network definition is missing" }
    if ($networkBlock -match '(?m)^\s+internal:\s*true\s*$') { Fail "$networkName must be non-internal" }
    if ($networkBlock -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_ip_masquerade:\s*["'']?true["'']?\s*$') { Fail "$networkName must explicitly enable bridge IP masquerading" }
    if ($networkBlock -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_icc:\s*["'']?false["'']?\s*$') { Fail "$networkName must disable bridge inter-container connectivity" }
    if ($networkBlock -notmatch '(?m)^\s+driver:\s*bridge\s*$') { Fail "$networkName must use the bridge driver" }
}
$proxmoxNetworkBlock = [regex]::Match($composeText, '(?ms)^  proxmox-egress:\r?\n.*?(?=^  [A-Za-z0-9_-]+:\r?$|^volumes:|^secrets:)').Value
if (-not (Test-ProxmoxNetworkBlock $proxmoxNetworkBlock)) { Fail 'proxmox-egress network properties are not fail-closed' }
$missingProxmoxEgress = [regex]::Replace($composeText, '(?ms)^      proxmox-egress:\r?\n\s+gw_priority:\s*100\r?\n', '')
if (Test-ApiTopology $missingProxmoxEgress) { Fail 'api missing-Proxmox-egress negative regression was not detected' }
$wrongProxmoxMember = $composeText.Replace('networks: [app-db, feishu-egress]', 'networks: [app-db, feishu-egress, proxmox-egress]')
if (Test-ProxmoxTopology $wrongProxmoxMember) { Fail 'wrong Proxmox-egress member negative regression was not detected' }
$lineBreak = [Environment]::NewLine
$badProxmoxBlocks = @(
    $proxmoxNetworkBlock.Replace('    driver: bridge', "    internal: true$lineBreak    driver: bridge"),
    $proxmoxNetworkBlock.Replace('com.docker.network.bridge.enable_ip_masquerade: "true"', 'com.docker.network.bridge.enable_ip_masquerade: "false"'),
    $proxmoxNetworkBlock.Replace('com.docker.network.bridge.enable_icc: "false"', 'com.docker.network.bridge.enable_icc: "true"')
)
foreach ($badProxmoxBlock in $badProxmoxBlocks) {
    if (Test-ProxmoxNetworkBlock $badProxmoxBlock) { Fail 'invalid Proxmox-egress network property negative regression was not detected' }
}
if ($apiBlock -notmatch 'ports:\s*\["127\.0\.0\.1:\$\{API_BIND_PORT:-8010\}:8443"\]') { Fail 'api must publish loopback-only host port' }
if ($gatewayBlock -notmatch 'ports:\s*\["127\.0\.0\.1:\$\{GATEWAY_BIND_PORT:-8090\}:8443"\]') { Fail 'gateway must publish loopback-only host port' }
if ($guacamoleBlock -notmatch 'ports:\s*\["127\.0\.0\.1:\$\{GUACAMOLE_BIND_PORT:-8180\}:8080"\]') { Fail 'guacamole must publish loopback-only host port' }
$schemaBlock = [regex]::Match($composeText, '(?ms)^  guac-schema:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($schemaBlock)) { Fail 'guac-schema service block is missing' }
if ($schemaBlock -notmatch '(?m)^\s+user:\s*["'']?0:0') { Fail 'guac-schema must run as root for deterministic schema initialization' }
if ($schemaBlock -notmatch '(?m)^\s+network_mode:\s*none') { Fail 'guac-schema must use network_mode: none' }
if ($schemaBlock -match '(?m)^\s+networks:') { Fail 'guac-schema must not declare a Docker network' }
$gatewayEntrypoint = Join-Path $deployDir 'scripts\gateway-entrypoint.sh'
if (-not (Test-Path -LiteralPath $gatewayEntrypoint)) { Fail 'gateway entrypoint is missing' }
$gatewayEntrypointText = Get-Content -Raw -LiteralPath $gatewayEntrypoint
foreach ($secretName in @('gateway_key','control_key','event_key')) {
    if ($gatewayEntrypointText -notmatch "read_secret /run/secrets/$secretName") { Fail "gateway entrypoint does not export migration secret: $secretName" }
}

$ubuntuDeployScript = Get-Content -Raw -LiteralPath (Join-Path $deployDir 'scripts\ubuntu-deploy.sh')
if ($ubuntuDeployScript -notmatch '--project-name "\$project_name"') { Fail 'ubuntu deploy script must pin the Compose project name' }
if ($ubuntuDeployScript -notmatch 'p2-003e-precheck') { Fail 'ubuntu deploy script must expose the P2-003E precheck action' }
$refreshControlWrapperPath = Join-Path $deployDir 'scripts\proxmox-refresh-control.sh'
if (-not (Test-Path -LiteralPath $refreshControlWrapperPath -PathType Leaf)) { Fail 'root-only Proxmox refresh control wrapper is missing' }
$refreshControlWrapper = Get-Content -Raw -LiteralPath $refreshControlWrapperPath
foreach ($controlContract in @(
    'proxmox-refresh-control-attestation-v2',
    'REMOTE_OPS_CONTROL_INPUT_FINGERPRINT',
    'REMOTE_OPS_CONTROL_PREFLIGHT_WORKER_ID',
    'def read_trusted_input(',
    'def inflight_record(',
    '"version": 2',
    'src_dir_fd=directory_fd',
    'def compute_drain_deadline(',
    'config", "--format", "json',
    'scripts/ubuntu-preflight.sh',
    'FLOCK\s+ADVISORY\s+WRITE',
    'stat.S_ISVTX',
    '/run/lock/remote-ops-p2-003-proxmox-refresh-control.lock',
    '/var/lib/remote-ops',
    'residual_present = marker in {"PRESENT", "MALFORMED"}',
    'if residual_present and action != "status":',
    'CONTROL_OPERATION_IN_PROGRESS',
    'CONTROL_COMMIT_UNKNOWN',
    'DRAIN_OWNER_ATTESTATION',
    'DISABLE_DRAIN_CONFIRMED'
)) {
    if ($refreshControlWrapper -notmatch [regex]::Escape($controlContract)) { Fail "Proxmox refresh control contract is missing: $controlContract" }
}
if ($refreshControlWrapper -match 'chmod 700 /run/lock|chown root:root /run/lock') { Fail 'Proxmox refresh control must not rewrite lock-parent permissions' }
foreach ($deployGuardContract in @(
    'REMOTE_OPS_DEPLOY_INVOCATION_ID',
    'REMOTE_OPS_DEPLOY_DEADLINE_NS',
    'FLOCK[[:space:]]+ADVISORY[[:space:]]+WRITE',
    'stat.S_ISVTX',
    '[[ -f "$DEPLOY_LOCK_PATH" && ! -L "$DEPLOY_LOCK_PATH" ]]',
    'run_bounded 300 docker load',
    'run_bounded 180 docker compose',
    'run_bounded 1800 bash',
    'deploy_guard_update "ROLLBACK_STARTED"',
    'def make_inflight_payload(',
    'DEPLOY_OPERATION_UNKNOWN',
    'src_dir_fd=directory_fd',
    'pass_fds'
)) {
    if ($ubuntuDeployScript -notmatch [regex]::Escape($deployGuardContract)) { Fail "Ubuntu deployment guard contract is missing: $deployGuardContract" }
}
if ($ubuntuDeployScript -notmatch '\[\[ ! -t 0 \|\| ! -t 1 \]\]') { Fail 'bootstrap-admin must fail closed without real stdin/stdout TTYs' }
if ($ubuntuDeployScript -notmatch '--profile admin run --rm --interactive --tty admin-cli') { Fail 'bootstrap-admin must explicitly allocate interactive Compose TTY' }
if ($ubuntuDeployScript -match '(?im)(--password|\bPASSWORD\s*=)') { Fail 'bootstrap host script must not accept a password through CLI or environment' }
$adminCliBlock = [regex]::Match($composeText, '(?ms)^  admin-cli:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:|^networks:|^secrets:)').Value
if ([string]::IsNullOrWhiteSpace($adminCliBlock)) { Fail 'profile-only admin bootstrap service is missing' }
foreach ($adminTtyContract in @('stdin_open: true', 'tty: true', 'bootstrap-admin', '--username", "admin')) {
    if ($adminCliBlock -notmatch [regex]::Escape($adminTtyContract)) { Fail "admin bootstrap TTY contract is missing: $adminTtyContract" }
}
$appRuntimeDeployScript = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\deploy\app-runtime\scripts\ubuntu-deploy.sh')
if ($appRuntimeDeployScript -notmatch '\[\[ ! -t 0 \|\| ! -t 1 \]\]') { Fail 'app-runtime bootstrap-admin must fail closed without real TTYs' }
if ($appRuntimeDeployScript -notmatch 'exec --interactive --tty api python -m app\.cli bootstrap-admin --username admin') { Fail 'app-runtime bootstrap-admin must explicitly allocate interactive Compose TTY' }
if ($appRuntimeDeployScript -match '(?im)(--password|\bPASSWORD\s*=)') { Fail 'app-runtime bootstrap host script must not accept a password through CLI or environment' }
foreach ($syncContract in @('--pull never --no-build --no-deps --force-recreate sync-worker', 'exec -T sync-worker /usr/local/bin/remote-ops-runtime-env', 'python -m app.tasks.feishu_sync')) {
    if ($ubuntuDeployScript -notmatch [regex]::Escape($syncContract)) { Fail "controlled manual sync contract is missing: $syncContract" }
}
if ($ubuntuDeployScript -match 'exec\s+-T\s+sync-worker\s+python\s+-m\s+app\.tasks\.feishu_sync') { Fail 'sync-now must not bypass the runtime environment helper' }
$runtimeEnvScript = Join-Path $deployDir 'scripts\runtime-env.sh'
$appEntrypointScript = Join-Path $deployDir 'scripts\app-entrypoint.sh'
$appDockerfile = Join-Path $deployDir 'Dockerfile.app'
foreach ($requiredRuntimeFile in @($runtimeEnvScript, $appEntrypointScript, $appDockerfile)) {
    if (-not (Test-Path -LiteralPath $requiredRuntimeFile -PathType Leaf)) { Fail "runtime environment delivery file is missing: $requiredRuntimeFile" }
}
$runtimeEnvText = Get-Content -Raw -LiteralPath $runtimeEnvScript
$appEntrypointText = Get-Content -Raw -LiteralPath $appEntrypointScript
$appDockerfileText = Get-Content -Raw -LiteralPath $appDockerfile
foreach ($runtimeContract in @('load_database_and_feishu_runtime_env', 'APP_DATABASE_URL=', 'url_encode', '/run/secrets/app_db_password', '/run/secrets/feishu_app_secret', '/run/secrets/feishu_base_app_token', 'exec "$@"')) {
    if ($runtimeEnvText -notmatch [regex]::Escape($runtimeContract)) { Fail "runtime environment helper contract is missing: $runtimeContract" }
}
if ($runtimeEnvText -match '(?i)(echo|printf).*APP_DATABASE_URL|APP_FEISHU_APP_SECRET.*echo|APP_FEISHU_BASE_APP_TOKEN.*echo') { Fail 'runtime environment helper may print a secret' }
if ($appEntrypointText -notmatch '\. /usr/local/bin/remote-ops-runtime-env' -or $appEntrypointText -notmatch 'load_database_and_feishu_runtime_env') { Fail 'API entrypoint must reuse the shared runtime environment helper' }
foreach ($pveEntrypointContract in @('/run/secrets/proxmox_api_token', 'read_secret', 'APP_PROXMOX_API_TOKEN=')) {
    if ($appEntrypointText -notmatch [regex]::Escape($pveEntrypointContract)) { Fail "app entrypoint PVE Secret contract is missing: $pveEntrypointContract" }
}
if ($appEntrypointText -match '(?i)(echo|printf).*APP_PROXMOX_API_TOKEN|APP_PROXMOX_API_TOKEN.*echo') { Fail 'app entrypoint may print the PVE token' }
if ($runtimeEnvText -match 'ssl-certfile|ssl-keyfile') { Fail 'runtime environment helper must not inject API TLS arguments' }
foreach ($dockerContract in @('COPY deploy/p2-003/scripts/runtime-env.sh /usr/local/bin/remote-ops-runtime-env', 'chmod 0555 /usr/local/bin/remote-ops-app-entrypoint /usr/local/bin/remote-ops-runtime-env')) {
    if ($appDockerfileText -notmatch [regex]::Escape($dockerContract)) { Fail "API image runtime helper contract is missing: $dockerContract" }
}
foreach ($catalogReloadContract in @('reload-guacamole-catalog', '--pull never --no-build --no-deps --force-recreate guacamole', 'CHECK: guacamole-catalog-reloaded', 'curl --noproxy')) {
    if ($ubuntuDeployScript -notmatch [regex]::Escape($catalogReloadContract)) { Fail "controlled Guacamole catalog reload contract is missing: $catalogReloadContract" }
}
if ($ubuntuDeployScript -match '(?s)reload_guacamole_catalog\(\).*?docker\s+pull') { Fail 'catalog reload must not pull images' }
$evidenceValidator = Join-Path $deployDir 'scripts\validate-egress-evidence.sh'
if (-not (Test-Path -LiteralPath $evidenceValidator)) { Fail 'structural egress evidence validator is missing' }
$evidenceValidatorText = Get-Content -Raw -LiteralPath $evidenceValidator
foreach ($evidenceContract in @('[[ "${#lines[@]}" -eq 3 ]]', '"RESULT: PASS"', 'METHOD: IT_APPROVED_FIREWALL', 'METHOD: IT_APPROVED_PROXY', 'METHOD: IT_APPROVED_PROBE', '^[A-Za-z0-9._:-]{1,128}$', '(PENDING|REPLACE)')) {
    if ($evidenceValidatorText -notmatch [regex]::Escape($evidenceContract)) { Fail "structural egress evidence contract is missing: $evidenceContract" }
}
if ($evidenceValidatorText -notmatch [regex]::Escape('APPROVAL_REF: ')) { Fail 'structural egress evidence approval reference contract is missing' }
if ($runtimeValidateText -notmatch [regex]::Escape('bash "$ROOT_DIR/scripts/validate-egress-evidence.sh"')) { Fail 'Ubuntu runtime validator must invoke the structural evidence validator through Bash' }
foreach ($emptyDatabaseContract in @('p2-003e-empty-db-test', '--profile validation up -d --pull never --no-build', '--profile validation run --rm --no-deps --pull never', 'CHECK: p2-003e-empty-mysql84-fail-closed')) {
    if ($ubuntuDeployScript -notmatch [regex]::Escape($emptyDatabaseContract)) { Fail "disposable MySQL empty-data gate is missing: $emptyDatabaseContract" }
}
$emptyMysqlBlock = [regex]::Match($composeText, '(?ms)^  p2-003e-empty-mysql:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
$emptyValidatorBlock = [regex]::Match($composeText, '(?ms)^  p2-003e-empty-validator:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($emptyMysqlBlock) -or [string]::IsNullOrWhiteSpace($emptyValidatorBlock)) { Fail 'disposable P2-003E MySQL validation services are missing' }
foreach ($emptyDbContract in @('profiles: ["validation"]', 'image: mysql:8.4', 'tmpfs: [/var/lib/mysql]', 'networks: [p2-003e-validation-db]')) {
    if ($emptyMysqlBlock -notmatch [regex]::Escape($emptyDbContract)) { Fail "disposable MySQL isolation contract is missing: $emptyDbContract" }
}
foreach ($emptyValidatorContract in @('profiles: ["validation"]', 'alembic upgrade head', 'python -m app.cli p2-003e-empty-mysql84-probe', 'networks: [p2-003e-validation-db]')) {
    if ($emptyValidatorBlock -notmatch [regex]::Escape($emptyValidatorContract)) { Fail "empty-data validator contract is missing: $emptyValidatorContract" }
}
foreach ($forbiddenValidationInput in @('app-mysql-data', 'feishu_app_secret', 'feishu_base_app_token', 'proxmox_api_token', 'gateway_key', 'extension_key')) {
    if ($emptyMysqlBlock -match [regex]::Escape($forbiddenValidationInput) -or $emptyValidatorBlock -match [regex]::Escape($forbiddenValidationInput)) { Fail "empty-data validation receives forbidden input: $forbiddenValidationInput" }
}
if ($composeText -notmatch '(?ms)^  p2-003e-readiness:.*?profiles:\s*\["?acceptance"?\]') { Fail 'profile-only application readiness service is missing' }

$nginxTemplate = Join-Path $deployDir 'nginx\remote-ops-p2-003.conf.template'
$nginxReadme = Join-Path $deployDir 'nginx\README.md'
if (-not (Test-Path -LiteralPath $nginxTemplate) -or -not (Test-Path -LiteralPath $nginxReadme)) { Fail 'P2-003F Nginx template or instructions are missing' }
$nginxText = Get-Content -Raw -LiteralPath $nginxTemplate
$nginxReadmeText = Get-Content -Raw -LiteralPath $nginxReadme
foreach ($location in @('/api/', '/v1/browser/', '/guacamole/', '/p2-003e/')) {
    if ($nginxText -notmatch [regex]::Escape($location)) { Fail "Nginx template is missing controlled location: $location" }
}
foreach ($contract in @('proxy_ssl_verify on', 'proxy_set_header Upgrade', 'proxy_set_header Connection', '__REMOTE_OPS_BROWSER_TLS_CERT_FILE__', '__REMOTE_OPS_BROWSER_TLS_KEY_FILE__', '__REMOTE_OPS_INTERNAL_CA_FILE__')) {
    if ($nginxText -notmatch [regex]::Escape($contract)) { Fail "Nginx template is missing required TLS or WebSocket contract: $contract" }
}
$nginxServerPrefix = [regex]::Match($nginxText, '(?ms)^server \{.*?(?=^\s*location = /api/health)').Value
$nginxGuacamoleLocation = [regex]::Match($nginxText, '(?ms)^\s*location \^~ /guacamole/ \{.*?(?=^\s*# Formal Vue frontend)').Value
if ($nginxServerPrefix -notmatch '(?m)^\s+client_max_body_size 1m;\s*$') { Fail 'Nginx server must retain the bounded 1m default' }
if ($nginxServerPrefix -match '(?m)^\s+client_max_body_size 0;\s*$') { Fail 'Nginx unlimited body size must not be configured at server scope' }
if ([string]::IsNullOrWhiteSpace($nginxGuacamoleLocation) -or
    [regex]::Matches($nginxGuacamoleLocation, '(?m)^\s+client_max_body_size 0;\s*$').Count -ne 1) {
    Fail 'Guacamole proxy location must explicitly disable only its product single-file body limit'
}
foreach ($nginxReadmeContract in @('client_max_body_size 0', 'client_max_body_size 1m', 'no platform single-file or lease quota', 'outer enterprise proxy')) {
    if ($nginxReadmeText -notmatch [regex]::Escape($nginxReadmeContract)) { Fail "Nginx instructions are missing body-size boundary: $nginxReadmeContract" }
}

$gatewayMain = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\gateway\app\main.py')
$gatewayService = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\gateway\app\service.py')
if ($gatewayService -notmatch 'location="/v1/browser/handoff"') { Fail 'Gateway redemption must redirect only to fixed handoff path' }
if ($gatewayMain -match 'location=f"/v1/browser/sessions/\{result\.ticket\}"') { Fail 'Gateway must not place browser ticket in a redirect URL' }

foreach ($needle in @('app_db_password','gateway_key','control_key','event_key','extension_key','api_tls_ca','gateway_tls_ca','guac_connection_catalog')) {
    if ($composeText -notmatch [regex]::Escape($needle)) { Fail "required secret is missing: $needle" }
}

if ([regex]::Matches($composeText, [regex]::Escape('APP_FEISHU_BASE_FIELD_MAPPING: ${APP_FEISHU_BASE_FIELD_MAPPING:-')).Count -gt 0) {
    Fail 'Compose must not embed a fallback Feishu field mapping'
}
if ([regex]::Matches($composeText, [regex]::Escape('APP_FEISHU_BASE_FIELD_MAPPING: ${APP_FEISHU_BASE_FIELD_MAPPING:?set APP_FEISHU_BASE_FIELD_MAPPING}')).Count -lt 3) {
    Fail 'Compose must require the single .env Feishu field mapping for every sync/readiness consumer'
}

$acceptanceApi = Join-Path $scriptRoot '..\backend\app\api\p2_003e_acceptance.py'
$acceptanceHtml = Join-Path $scriptRoot '..\backend\app\static\p2-003e-acceptance.html'
$acceptanceJs = Join-Path $scriptRoot '..\backend\app\static\p2-003e-acceptance.js'
$acceptanceCss = Join-Path $scriptRoot '..\backend\app\static\p2-003e-acceptance.css'
foreach ($asset in @($acceptanceApi, $acceptanceHtml, $acceptanceJs, $acceptanceCss)) {
    if (-not (Test-Path -LiteralPath $asset)) { Fail "P2-003E same-origin acceptance asset is missing: $asset" }
}
$acceptanceApiText = Get-Content -Raw -LiteralPath $acceptanceApi
$acceptanceHtmlText = Get-Content -Raw -LiteralPath $acceptanceHtml
$backendDockerfile = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\backend\Dockerfile')
if ($backendDockerfile -notmatch 'COPY backend/app ./app') { Fail 'backend image does not copy the acceptance static assets' }
if ($acceptanceApiText -match 'ruff:\s*noqa') { Fail 'P2-003E acceptance API must not suppress file-wide linting' }
foreach ($inlineTag in @('<style>', '<script>')) {
    if ($acceptanceApiText -match [regex]::Escape($inlineTag) -or $acceptanceHtmlText -match [regex]::Escape($inlineTag)) { Fail 'P2-003E acceptance HTML must not embed inline executable assets' }
}
foreach ($cspContract in @("script-src 'self'", "style-src 'self'")) {
    if ($acceptanceApiText -notmatch [regex]::Escape($cspContract)) { Fail "P2-003E acceptance CSP contract is missing: $cspContract" }
}
foreach ($staticContract in @('/p2-003e/static/p2-003e-acceptance.js', '/p2-003e/static/p2-003e-acceptance.css')) {
    if ($acceptanceHtmlText -notmatch [regex]::Escape($staticContract)) { Fail "P2-003E acceptance static contract is missing: $staticContract" }
}
if ($acceptanceApiText -match '(?m)^_PAGE\s*=') { Fail 'acceptance HTML must not remain embedded in Python' }
if ($acceptanceApiText -notmatch 'current_readiness_gate' -or $acceptanceApiText -notmatch 'environment_id=gate\.remote_environment_id') { Fail 'P2-003E acceptance launch is not server-bound to the readiness gate' }
foreach ($bindingContract in @('catalog_digest=gate.catalog_digest', 'lease_id=lease.id')) {
    if ($acceptanceApiText -notmatch [regex]::Escape($bindingContract)) { Fail "P2-003E acceptance binding is missing: $bindingContract" }
}
$acceptanceJsText = Get-Content -Raw -LiteralPath $acceptanceJs
foreach ($forbiddenClientControl in @('environment_id', 'workspace_instance_id', 'operator_user_id', '/api/v1/remote-environments')) {
    if ($acceptanceJsText -match [regex]::Escape($forbiddenClientControl)) { Fail "P2-003E browser aid must not select an environment or operator: $forbiddenClientControl" }
}
if ($acceptanceJsText -notmatch 'remote_ops_p2_003e_lease_id') { Fail 'acceptance page must retain the exact lease ID for controlled closure' }

$readinessText = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\backend\app\p2_003e_readiness.py')
foreach ($bindingContract in @('guacamole_connection_id == gate.guacamole_connection_id', 'proxmox_node == gate.proxmox_node', 'proxmox_vm_id == gate.proxmox_vm_id', 'vm_ip == gate.vm_ip', 'current_digest != gate.fixture_digest')) {
    if ($readinessText -notmatch [regex]::Escape($bindingContract)) { Fail "readiness exact binding is missing: $bindingContract" }
}
$gatewayServiceText = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\gateway\app\service.py')
$extensionClientText = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\gateway\guacamole-extension\production\src\main\java\org\apache\guacamole\remoteops\HttpGatewayClient.java')
$extensionCatalogText = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\gateway\guacamole-extension\production\src\main\java\org\apache\guacamole\remoteops\ConnectionCatalog.java')
if ($gatewayServiceText -notmatch 'GUACAMOLE_CATALOG_BINDING_MISMATCH') { Fail 'Gateway catalog digest mismatch must fail closed' }
if ($extensionClientText -notmatch '"catalog_digest"' -or $extensionCatalogText -notmatch 'MessageDigest.getInstance\("SHA-256"\)') { Fail 'production extension must prove the exact loaded catalog digest' }

$companyRunbookName = 'P2-003F-' + [char]0x516C + [char]0x53F8 + 'Ubuntu' + [char]0x53D7 + [char]0x63A7 + [char]0x95ED + [char]0x73AF + [char]0x624B + [char]0x518C + '.md'
$companyRunbook = Join-Path (Join-Path $scriptRoot '..\docs\development') $companyRunbookName
if (-not (Test-Path -LiteralPath $companyRunbook)) { Fail 'P2-003F company runbook is missing' }
$packageBuilder = Join-Path $scriptRoot 'build-p2-003-package.ps1'
$packageBuilderText = Get-Content -Raw -LiteralPath $packageBuilder
foreach ($imageTagContract in @('Set-P2PackageImageTag', 'Assert-P2PackageEnvImageManifest', '[Parameter(Mandatory = $true)]')) {
    if ($packageBuilderText -notmatch [regex]::Escape($imageTagContract)) { Fail "frozen package ImageTag contract is missing: $imageTagContract" }
}
if ($packageBuilderText -match 'Get-Command pwsh' -or $packageBuilderText -notmatch 'Publish-P2ValidatedPackage') {
    Fail 'P2-003 package builder must use the validated publish transaction'
}
$packagePublishModule = Join-Path $scriptRoot 'P2PackagePublish.psm1'
if (-not (Test-Path -LiteralPath $packagePublishModule -PathType Leaf)) { Fail 'validated package publish module is missing' }
$packagePublishText = Get-Content -Raw -LiteralPath $packagePublishModule
foreach ($publishContract in @('& $validator -ZipPath $candidateZip', '[IO.FileMode]::CreateNew', 'final package already exists', 'Move-Item -LiteralPath $candidateZip -Destination $finalZip')) {
    if ($packagePublishText -notmatch [regex]::Escape($publishContract)) { Fail "validated package publish contract is missing: $publishContract" }
}
$imageBuilderText = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot 'build-p2-003-offline-images.ps1')
foreach ($frozenSourceContract in @('New-P2FrozenSourceContext', '-Repository $repo -SourceCommit $SourceCommit')) {
    if ($imageBuilderText -notmatch [regex]::Escape($frozenSourceContract)) { Fail "frozen image source contract is missing: $frozenSourceContract" }
}
if (-not (Test-Path -LiteralPath $packageBuilder)) { Fail 'P2-003 package builder is missing' }
$packageBuilderText = Get-Content -Raw -LiteralPath $packageBuilder
foreach ($packageDocument in @(
    "Copy-DocsByPattern 'docs/adr' 'ADR-0043-*.md'",
    "Copy-DocsByPattern 'docs/adr' 'ADR-0045-*.md'",
    "Copy-DocsByPattern 'docs/adr' 'ADR-0046-*.md'",
    "Copy-DocsByPattern 'docs/tasks' 'P2-003K-*.md'"
)) {
    if ($packageBuilderText -notmatch [regex]::Escape($packageDocument)) { Fail "P2-003 package builder is missing controlled release document: $packageDocument" }
}
$companyRunbookText = Get-Content -Raw -LiteralPath $companyRunbook
$catalogSequence = '(?s)p2-003e-generate-catalog\.py.*?ubuntu-deploy\.sh reload-guacamole-catalog.*?ubuntu-deploy\.sh p2-003e-precheck.*?ubuntu-deploy\.sh p2-003e-record-readiness'
if ($companyRunbookText -notmatch $catalogSequence) { Fail 'company runbook must reload Guacamole after catalog generation and before readiness recording' }
if ($companyRunbookText -notmatch [regex]::Escape('A-Z') -or $companyRunbookText -notmatch [regex]::Escape('Java Properties key')) { Fail 'company runbook is missing the opaque catalog key alphabet boundary' }
$legacyDisplayField = 'display' + '_' + 'name'
if ($companyRunbookText -match [regex]::Escape($legacyDisplayField)) { Fail 'company runbook contains the legacy OPERATOR display field' }
$operatorRequest = [regex]::Match($companyRunbookText, '(?s)OPERATOR request template.*?```json\r?\n(.*?)\r?\n```').Groups[1].Value
if ([string]::IsNullOrWhiteSpace($operatorRequest)) { Fail 'company runbook is missing the OPERATOR request template' }
foreach ($operatorField in @('username', 'name', 'password', 'role')) {
    if ($operatorRequest -notmatch ('(?m)^\s*"' + [regex]::Escape($operatorField) + '"\s*:')) { Fail "OPERATOR request template is missing API field: $operatorField" }
}
if ($operatorRequest -notmatch '(?m)^\s*"role"\s*:\s*"OPERATOR"\s*,?\s*$') { Fail 'OPERATOR request template must use role OPERATOR' }
$localAuthText = Get-Content -Raw -LiteralPath (Join-Path $scriptRoot '..\backend\app\api\local_auth.py')
if ($localAuthText -notmatch '(?s)class CreateUserRequest.*?model_config\s*=\s*ConfigDict\(extra="forbid"\).*?name:\s*str\s*=') { Fail 'CreateUserRequest no longer proves strict name field contract' }

foreach ($template in Get-ChildItem -LiteralPath $runtimeResults -Filter '*.example' -File) {
    $templateText = Get-Content -Raw -LiteralPath $template.FullName
    if ($templateText -match '(?m)^RESULT:\s*PASS\s*$') { Fail "runtime evidence template must not self-pass: $($template.Name)" }
    foreach ($pendingContract in @('RESULT: PENDING', 'METHOD: REPLACE_WITH_APPROVED_METHOD', 'APPROVAL_REF: REPLACE_WITH_APPROVAL_REFERENCE')) {
        if ($templateText -notmatch [regex]::Escape($pendingContract)) { Fail "runtime evidence template is not fail-closed: $($template.Name)" }
    }
}

if ($composeText -match '(?i)(password|token|private[_-]?key)\s*:\s*[^$\r\n]+') {
    # A placeholder variable reference is allowed; a literal value is not.
    $matches = [regex]::Matches($composeText, '(?im)^\s*[A-Za-z0-9_.-]*(password|token|private[_-]?key)[A-Za-z0-9_.-]*\s*:\s*([^$\r\n]+)$')
    foreach ($match in $matches) {
        if ($match.Groups[2].Value.Trim() -notmatch '^(\"\$|\x27\$|/run/secrets|\[|\{|null|$)') {
            Fail "possible literal secret in compose: $($match.Value.Trim())"
        }
    }
}

if (Get-Command docker -ErrorAction SilentlyContinue) {
    $renderedComposeText = (& docker compose --project-directory $deployDir --env-file $EnvFile -f $compose config 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0) { Fail 'docker compose config failed' }
    $customEnv = Join-Path ([System.IO.Path]::GetTempPath()) ("remote-ops-p2-003-" + [guid]::NewGuid().ToString('N') + '.env')
    try {
        Copy-Item -LiteralPath $EnvFile -Destination $customEnv
        Add-Content -LiteralPath $customEnv -Encoding utf8 -Value 'APP_FEISHU_BASE_FIELD_MAPPING={"record_id":"custom_record_key","external_hospital_id":"custom_external_key","name":"custom_name_key","source_status":"custom_status_key","source_updated_at":"custom_updated_key"}'
        $customRenderedComposeText = (& docker compose --project-directory $deployDir --env-file $customEnv -f $compose config 2>&1 | Out-String)
        if ($LASTEXITCODE -ne 0) { Fail 'docker compose config failed with custom Feishu field mapping' }
        foreach ($fieldName in @('custom_record_key', 'custom_external_key', 'custom_name_key', 'custom_status_key', 'custom_updated_key')) {
            if ($customRenderedComposeText -notmatch [regex]::Escape($fieldName)) { Fail "rendered Compose lost custom Feishu field mapping value: $fieldName" }
        }
    } finally {
        Remove-OwnedCustomEnv $customEnv
    }
    $renderedSchemaBlock = [regex]::Match($renderedComposeText, '(?ms)^  guac-schema:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
    if ([string]::IsNullOrWhiteSpace($renderedSchemaBlock)) { Fail 'rendered guac-schema service block is missing' }
    if ($renderedSchemaBlock -notmatch '(?m)^\s+network_mode:\s*none') { Fail 'rendered guac-schema must use network_mode: none' }
    if ($renderedSchemaBlock -match '(?m)^\s+networks:') { Fail 'rendered guac-schema must not declare a Docker network' }
    foreach ($networkName in @('api-ingress', 'gateway-ingress', 'operator-ingress')) {
        $renderedNetworkBlock = [regex]::Match($renderedComposeText, "(?ms)^  ${networkName}:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:|^secrets:)").Value
        if ([string]::IsNullOrWhiteSpace($renderedNetworkBlock)) { Fail "rendered $networkName network definition is missing" }
        if ($renderedNetworkBlock -match '(?m)^\s+internal:\s*true\s*$') { Fail "rendered $networkName must be non-internal" }
        if ($renderedNetworkBlock -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_ip_masquerade:\s*["'']?false["'']?\s*$') { Fail "rendered $networkName must disable bridge IP masquerading" }
        if ($renderedNetworkBlock -notmatch '(?m)^\s+com\.docker\.network\.bridge\.enable_icc:\s*["'']?false["'']?\s*$') { Fail "rendered $networkName must disable bridge inter-container connectivity" }
    }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: P2-003F compose/secret/network/browser-handoff/LF static invariants'
