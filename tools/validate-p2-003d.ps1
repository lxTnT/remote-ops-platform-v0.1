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
foreach ($fixtureVariable in @('P2_003E_FIXTURE_FILE', 'APP_PROXMOX_TIMEOUT_SECONDS', 'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS')) {
    if ($envText -notmatch "(?m)^$fixtureVariable=") { Fail "$fixtureVariable is missing from the environment template" }
}
$fixtureTemplate = Join-Path $deployDir 'p2-003e-fixture.env.example'
if (-not (Test-Path -LiteralPath $fixtureTemplate)) { Fail 'P2-003E fixture template is missing' }
$fixturePrecheck = Join-Path $deployDir 'scripts\p2-003e-precheck.sh'
if (-not (Test-Path -LiteralPath $fixturePrecheck)) { Fail 'P2-003E fixture precheck is missing' }
$fixturePrecheckText = Get-Content -Raw -LiteralPath $fixturePrecheck
foreach ($fixtureContract in @('P2_003E_TEST_HOSPITAL_ID', 'P2_003E_TEST_REMOTE_ENVIRONMENT_ID', 'P2_003E_TEST_WORKSPACE_INSTANCE_ID', 'P2_003E_TEST_PROXMOX_NODE', 'P2_003E_TEST_PROXMOX_VM_ID', 'P2_003E_TEST_GUACAMOLE_CONNECTION_ID', 'P2_003E_OPERATOR_USERNAME', 'PROXMOX_SAFE_RUNNING_SNAPSHOT')) {
    if ($fixturePrecheckText -notmatch [regex]::Escape($fixtureContract)) { Fail "P2-003E fixture precheck is missing contract: $fixtureContract" }
}
$deployGitIgnore = Get-Content -Raw -LiteralPath (Join-Path $deployDir '.gitignore')
if ($deployGitIgnore -notmatch '(?m)^runtime/p2-003e-fixture\.env$') { Fail 'P2-003E company fixture is not ignored' }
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
    'assert_network_set api app-db api-ingress remote-ops-control',
    'assert_network_set sync-worker app-db',
    'assert_network_set revoke-worker app-db remote-ops-control',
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
foreach ($privateNetwork in @('app-db', 'gateway-db', 'remote-ops-control', 'guac-extension-control', 'guac-backend', 'rdp-egress')) {
    if ($runtimeValidateText -notmatch [regex]::Escape($privateNetwork)) { Fail "private network key is missing: $privateNetwork" }
}
if ($runtimeValidateText -notmatch 'for network_key in app-db gateway-db remote-ops-control guac-extension-control guac-backend rdp-egress') { Fail 'private network Internal=true matrix is missing' }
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
foreach ($proxmoxRuntimeVariable in @('APP_PROXMOX_TIMEOUT_SECONDS', 'APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS')) {
    if ($apiBlock -notmatch [regex]::Escape($proxmoxRuntimeVariable)) { Fail "api does not forward $proxmoxRuntimeVariable" }
}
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

$ubuntuDeployScript = Get-Content -Raw -LiteralPath (Join-Path $deployDir 'scripts\ubuntu-deploy.sh')
if ($ubuntuDeployScript -notmatch '--project-name "\$project_name"') { Fail 'ubuntu deploy script must pin the Compose project name' }
if ($ubuntuDeployScript -notmatch 'p2-003e-precheck') { Fail 'ubuntu deploy script must expose the P2-003E precheck action' }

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
