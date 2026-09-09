[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$compose = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy/p2-003/docker-compose.yml')
$preflight = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy/p2-003/scripts/ubuntu-preflight.sh')
$validate = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy/p2-003/scripts/ubuntu-validate.sh')
$wrapperPath = Join-Path $repo 'deploy/p2-003/scripts/guacamole-entrypoint.sh'
$runtimeRegressionPath = Join-Path $repo 'tools/test-p2-003h-guacamole-runtime.ps1'
$permissionProbePath = Join-Path $repo 'tools/test-fe012-18a-supplemental-group.sh'
$priorityFixturePath = Join-Path $repo 'tools/test-p2-003i-priority.sh'
$catalogBindingFixturePath = Join-Path $repo 'tools/test-p2-003j-catalog-binding.sh'

function Require-Text([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw $Message }
}

function Require-Regex([string]$Text, [string]$Pattern, [string]$Message) {
    if ($Text -notmatch $Pattern) { throw $Message }
}

function Service-Block([string]$Name) {
    $pattern = '(?ms)^  ' + [regex]::Escape($Name) + ':\r?\n.*?(?=^  [A-Za-z0-9_.-]+:\r?$|^volumes:|^networks:|^secrets:)'
    return [regex]::Match($compose, $pattern).Value
}

$api = Service-Block 'api'
$revokeWorker = Service-Block 'revoke-worker'
$guacamole = Service-Block 'guacamole'
if ([string]::IsNullOrWhiteSpace($api) -or [string]::IsNullOrWhiteSpace($revokeWorker) -or [string]::IsNullOrWhiteSpace($guacamole)) {
    throw 'required Compose service block is missing'
}

# PVE must win the Docker default gateway deterministically.  Compose 2.40.3
# supports gw_priority on service network attachments; zero is explicit for
# all non-egress API attachments and the PVE egress receives the sole maximum.
Require-Regex $api '(?m)^      app-db:\r?\n        gw_priority: 0\s*$' 'API app-db gateway priority is not explicit'
Require-Regex $api '(?m)^      remote-ops-control:\r?\n        gw_priority: 0\s*$' 'API control gateway priority is not explicit'
Require-Regex $api '(?m)^      api-ingress:\r?\n        gw_priority: 0\s*$' 'API ingress gateway priority is not explicit'
Require-Regex $api '(?m)^      proxmox-egress:\r?\n        gw_priority: 100\s*$' 'API Proxmox gateway priority is not deterministic'
foreach ($contract in @(
    '(?m)^      app-db:\r?\n        gw_priority: 0\s*$',
    '(?m)^      remote-ops-control:\r?\n        gw_priority: 0\s*$',
    '(?m)^      proxmox-egress:\r?\n        gw_priority: 100\s*$'
)) {
    Require-Regex $revokeWorker $contract "revoke-worker gateway priority is missing: $contract"
}
Require-Text $revokeWorker 'APP_PROXMOX_API_BASE_URL:' 'revoke-worker PVE URL is not declared'
Require-Text $revokeWorker 'APP_PROXMOX_CA_CERT_FILE: /run/secrets/proxmox_ca_bundle.crt' 'revoke-worker PVE CA path is not declared'
foreach ($secret in @('proxmox_api_token', 'proxmox_ca_bundle.crt')) {
    Require-Text $revokeWorker $secret "revoke-worker PVE Secret is missing: $secret"
}
Require-Text $preflight '__DEFAULT_ZERO__' 'preflight does not accept Compose-rendered empty network options for zero priority'
Require-Text $preflight '$0 ~ "^      " target ":[[:space:]]*([{][}]|null)' 'preflight does not recognize Compose-rendered empty network options'
Require-Text $preflight 'null|\{\}' 'preflight service-network parser does not accept Compose-rendered empty network mappings'
Require-Text $validate 'assert_proxmox_default_route' 'runtime default-route gate is missing'
Require-Text $validate 'assert_proxmox_container_readonly_get' 'runtime Proxmox HTTPS GET gate is missing'
Require-Text $validate 'assert_proxmox_container_readonly_get revoke-worker' 'runtime revoke-worker Proxmox HTTPS GET gate is missing'
Require-Text $validate 'assert_controlled_egress_network proxmox-egress "api and revoke-worker"' 'runtime revoke-worker egress membership gate is missing'
Require-Text $validate 'assert_runtime_image_provenance' 'runtime image provenance gate is missing'

# The official Guacamole image supports MYSQL_PASSWORD_FILE, but a local
# Compose Secret bind mount may be root-only.  A root wrapper must normalize
# the temporary runtime-file ownership and drop to the image user.
Require-Text $guacamole 'GUACAMOLE_ENTRYPOINT_HOST_PATH' 'Guacamole wrapper host path is not declared'
Require-Text $guacamole 'entrypoint: ["/bin/bash", "/run/remote-ops/guacamole-entrypoint.sh"]' 'Guacamole wrapper entrypoint is missing'
Require-Text $guacamole 'user: "0:0"' 'Guacamole wrapper must start as root to read mode-600 Secret'
Require-Text $guacamole 'MYSQL_PASSWORD_FILE: /run/secrets/guac_db_password' 'Guacamole official MYSQL_PASSWORD_FILE contract is missing'
Require-Text $guacamole 'group_add: ["${APP_FILE_TRANSFER_DIRECTORY_GID:-1000}"]' 'Guacamole transfer group must share the application GID contract'
Require-Text $guacamole 'REMOTE_OPS_TRANSFER_GID: "${APP_FILE_TRANSFER_DIRECTORY_GID:-1000}"' 'Guacamole wrapper transfer GID is not wired to the application GID contract'
if (-not (Test-Path -LiteralPath $wrapperPath -PathType Leaf)) { throw 'Guacamole Secret wrapper script is missing' }
if (-not (Test-Path -LiteralPath $runtimeRegressionPath -PathType Leaf)) { throw 'Guacamole runtime regression script is missing' }
if (-not (Test-Path -LiteralPath $permissionProbePath -PathType Leaf)) { throw 'FE-012-18A permission probe is missing' }
if (-not (Test-Path -LiteralPath $priorityFixturePath -PathType Leaf)) { throw 'Compose priority fixture test is missing' }
if (-not (Test-Path -LiteralPath $catalogBindingFixturePath -PathType Leaf)) { throw 'Guacamole catalog binding fixture test is missing' }
$runtimeRegression = Get-Content -Raw -LiteralPath $runtimeRegressionPath
Require-Text $runtimeRegression 'missing Secret' 'Guacamole runtime regression does not cover missing Secret'
Require-Text $runtimeRegression '0:0' 'Guacamole runtime regression does not cover root'
Require-Text $runtimeRegression '1001:1001' 'Guacamole runtime regression does not cover non-root'
$permissionProbe = Get-Content -Raw -LiteralPath $permissionProbePath
foreach ($probeContract in @('baseline|candidate', 'runuser --user guacamole --group guacamole --supp-group', '0770', '/proc/', '/transfer')) {
    Require-Text $permissionProbe $probeContract "FE-012-18A permission probe is missing: $probeContract"
}
$wrapper = Get-Content -Raw -LiteralPath $wrapperPath
foreach ($contract in @('set -euo pipefail', '/run/secrets/guac_db_password', '-r "$secret_file"', 'MYSQL_PASSWORD_FILE=', 'runuser', 'guacamole', 'install -o guacamole -g guacamole -m 0400')) {
    Require-Text $wrapper $contract "Guacamole wrapper contract is missing: $contract"
}
foreach ($secretPath in @('/run/secrets/extension_key', '/run/secrets/gateway_tls_ca', '/run/secrets/guac_connection_catalog')) {
    Require-Text $wrapper $secretPath "Guacamole wrapper does not cover runtime Secret: $secretPath"
}
foreach ($identityContract in @('REMOTE_OPS_TRANSFER_GID', 'getent group "$transfer_gid"', 'id -u guacamole', 'id -g guacamole', 'id -gn guacamole', '--group "$guacamole_group"', '--supp-group "$transfer_group"')) {
    Require-Text $wrapper $identityContract "Guacamole wrapper identity contract is missing: $identityContract"
}
if ($wrapper -match '(?i)(echo|printf).*password|cat .*guac_db_password.*>&1') {
    throw 'Guacamole wrapper may print the database password'
}
Require-Regex $wrapper '(?m)^mysql_password=' 'Guacamole wrapper does not stage MYSQL_PASSWORD safely'
Require-Regex $wrapper '(?m)^export MYSQL_PASSWORD="\$mysql_password"' 'Guacamole wrapper does not pass MYSQL_PASSWORD to the official entrypoint'
$runtimeDirIndex = $wrapper.IndexOf('runtime_dir=')
$passwordExportIndex = $wrapper.IndexOf('export MYSQL_PASSWORD=')
$runuserIndex = $wrapper.IndexOf('runuser --preserve-environment')
if ($runtimeDirIndex -lt 0 -or $passwordExportIndex -lt $runtimeDirIndex -or $passwordExportIndex -gt $runuserIndex) {
    throw 'Guacamole MYSQL_PASSWORD must be exported only after setup and immediately before runuser'
}
if ($wrapper.Contains('export MYSQL_PASSWORD="$(tr')) {
    throw 'Guacamole wrapper exports MYSQL_PASSWORD while reading the Secret'
}
$transferIdentityIndex = $wrapper.IndexOf('transfer_gid=')
$passwordExportIndex = $wrapper.IndexOf('export MYSQL_PASSWORD=')
if ($transferIdentityIndex -lt 0 -or $transferIdentityIndex -gt $passwordExportIndex) {
    throw 'Guacamole transfer group must be resolved before MYSQL_PASSWORD is exported'
}
Require-Text $preflight 'GUACAMOLE_ENTRYPOINT_HOST_PATH' 'preflight does not validate Guacamole wrapper path'
foreach ($contract in @('parsed.scheme.lower() != "https"', 'parsed.path.rstrip("/") != "/api2/json"', 'parsed.username', 'parsed.password', '"?" in raw', '"#" in raw')) {
    Require-Text $preflight $contract "preflight PVE URL contract is missing: $contract"
}
Require-Text $validate 'docker exec' 'runtime validator does not inspect container helper behavior'
Require-Text $validate '/usr/local/bin/remote-ops-runtime-env' 'runtime helper path is not checked in the running sync-worker'
Require-Text $validate 'assert_guacamole_secret_runtime' 'runtime Guacamole Secret ownership gate is missing'
foreach ($runtimeIdentityContract in @('assert_guacamole_process_identity', '/proc/', 'Groups:', 'assert_guacamole_transfer_access')) {
    Require-Text $validate $runtimeIdentityContract "runtime Guacamole identity gate is missing: $runtimeIdentityContract"
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: p2-003h-runtime-compose-secret-route-and-helper-contract'
