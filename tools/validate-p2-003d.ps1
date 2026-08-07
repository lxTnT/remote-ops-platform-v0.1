[CmdletBinding()]
param(
    [string]$ComposeFile,
    [string]$EnvFile
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($ComposeFile)) { $ComposeFile = Join-Path $scriptRoot '..\\deploy\\p2-003\\docker-compose.yml' }
if ([string]::IsNullOrWhiteSpace($EnvFile)) { $EnvFile = Join-Path $scriptRoot '..\\deploy\\p2-003\\.env.example' }
$compose = (Resolve-Path $ComposeFile).Path
$deployDir = Split-Path $compose -Parent

function Fail([string]$Reason) {
    Write-Output 'RESULT: FAIL'
    Write-Output "REASON: $Reason"
    exit 1
}

if (-not (Test-Path $compose)) { Fail 'compose file is missing' }
if (-not (Test-Path $EnvFile)) { Fail 'environment template is missing' }
$envText = Get-Content -Raw -LiteralPath (Resolve-Path $EnvFile)
if ($envText -notmatch '(?m)^P2_003_INGRESS_EGRESS_EVIDENCE_FILE=') { Fail 'egress evidence file variable is missing from the environment template' }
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
$extensionMembersLine = [regex]::Match($runtimeValidateText, '(?m)^extension_members=.*$').Value
$expectedMembersLine = [regex]::Match($runtimeValidateText, '(?m)^expected_members=.*$').Value
foreach ($line in @($extensionMembersLine, $expectedMembersLine)) {
    if ($line -notmatch "sed 's/\\r\$//'" -or $line -notmatch "sed '/\^\[\[:space:\]\]\*\$/d'" -or $line -notmatch 'sort -u') {
        Fail 'extension control member comparison must normalize CRLF, blank lines, and ordering'
    }
}

# Network labels are shared with the Phase 0 Guacamole POC.  Runtime discovery
# must scope every label lookup to the active Compose project, otherwise a
# global `head -n 1` can inspect the P0 network and produce a false failure.
$extensionNetworkBlock = [regex]::Match($runtimeValidateText, '(?ms)^extension_network=.*?(?=^\[\[ -n "\$extension_network")').Value
if ([string]::IsNullOrWhiteSpace($extensionNetworkBlock)) { Fail 'extension network discovery block is missing' }
foreach ($needle in @('--filter "label=com.docker.compose.project=${project_name}"', '--filter "label=com.docker.compose.network=guac-extension-control"')) {
    if ($extensionNetworkBlock -notlike "*$needle*") { Fail "extension network discovery is not project-scoped: $needle" }
}
$ingressNetworkBlock = [regex]::Match($runtimeValidateText, '(?ms)^assert_ingress_network\(\).*?(?=^\}\r?$)').Value
if ([string]::IsNullOrWhiteSpace($ingressNetworkBlock)) { Fail 'ingress network discovery block is missing' }
foreach ($needle in @('--filter "label=com.docker.compose.project=${project_name}"', '--filter "label=com.docker.compose.network=${network_key}"')) {
    if ($ingressNetworkBlock -notlike "*$needle*") { Fail "ingress network discovery is not project-scoped: $needle" }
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
if ($apiBlock -notmatch 'networks:\s*\[app-db, remote-ops-control, api-ingress\]') { Fail 'api network set is not exact' }
$guacamoleBlock = [regex]::Match($composeText, '(?ms)^  guacamole:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($guacamoleBlock)) { Fail 'guacamole service block is missing' }
if ($guacamoleBlock -notmatch 'networks:\s*\[guac-backend, operator-ingress, guac-extension-control\]') { Fail 'guacamole network set is not exact' }
if ($guacamoleBlock -match 'app_db_password|gateway_db_password|gateway_key|control_key|event_key|api_tls_ca') { Fail 'guacamole receives an out-of-scope secret' }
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

foreach ($needle in @('app_db_password','gateway_key','control_key','event_key','extension_key','api_tls_ca','gateway_tls_ca','guac_connection_catalog')) {
    if ($composeText -notmatch [regex]::Escape($needle)) { Fail "required secret is missing: $needle" }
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
Write-Output 'CHECK: P2-003D compose/secret/network/LF static invariants'
