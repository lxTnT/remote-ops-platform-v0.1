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

if ($composeText -match '(?m)^\s+env_file\s*:') { Fail 'env_file is forbidden' }
if ($composeText -match '(?m)^\s+-\s*["'']?[^"'']*:3306:') { Fail 'database host port is published' }
if ($composeText -match '(?m)^\s+-\s*["'']?[^"'']*:4822:') { Fail 'guacd host port is published' }

$gatewayBlock = [regex]::Match($composeText, '(?ms)^  gateway:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($gatewayBlock)) { Fail 'gateway service block is missing' }
if ($gatewayBlock -match 'guac-backend') { Fail 'gateway joins guac-backend' }
if ($gatewayBlock -notmatch 'networks:\s*\[gateway-db, remote-ops-control, guac-extension-control\]') { Fail 'gateway network set is not exact' }
$guacamoleBlock = [regex]::Match($composeText, '(?ms)^  guacamole:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ([string]::IsNullOrWhiteSpace($guacamoleBlock)) { Fail 'guacamole service block is missing' }
if ($guacamoleBlock -notmatch 'networks:\s*\[guac-backend, operator-ingress, guac-extension-control\]') { Fail 'guacamole network set is not exact' }
if ($guacamoleBlock -match 'app_db_password|gateway_db_password|gateway_key|control_key|event_key|api_tls_ca') { Fail 'guacamole receives an out-of-scope secret' }
$migrationBlock = [regex]::Match($composeText, '(?ms)^  gateway-migrate:\r?\n.*?(?=^  [A-Za-z0-9_-]+:|^volumes:)').Value
if ($migrationBlock -match 'remote-ops-control|extension_key|gateway_key|control_key|event_key|api_tls_ca') { Fail 'gateway-migrate has excessive network or secrets' }
if ($composeText -notmatch '(?m)^\s+guac-extension-control:\s*\{internal:\s*true\}') { Fail 'extension control network is not internal' }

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
    & docker compose --project-directory $deployDir --env-file $EnvFile -f $compose config --quiet
    if ($LASTEXITCODE -ne 0) { Fail 'docker compose config failed' }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: P2-003D compose/secret/network/LF static invariants'
