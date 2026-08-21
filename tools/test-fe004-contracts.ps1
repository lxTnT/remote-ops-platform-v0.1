[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Read-Repo([string]$Path) {
    $resolved = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) { throw "missing FE-004 file: $Path" }
    return [IO.File]::ReadAllText($resolved)
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "FE-004 contract missing: $Reason" }
}

$compose = Read-Repo 'deploy/p2-003/docker-compose.yml'
$env = Read-Repo 'deploy/p2-003/.env.example'
$nginx = Read-Repo 'deploy/p2-003/nginx/remote-ops-p2-003.conf.template'
$frontendDockerfile = Read-Repo 'frontend/Dockerfile'
$frontendNginx = Read-Repo 'frontend/nginx.conf'
$platform = Read-Repo 'frontend/src/api/platform.ts'
$health = Read-Repo 'frontend/src/api/health.ts'
$preflight = Read-Repo 'deploy/p2-003/scripts/ubuntu-preflight.sh'
$validate = Read-Repo 'deploy/p2-003/scripts/ubuntu-validate.sh'
$packageBuilder = Read-Repo 'tools/build-p2-003-package.ps1'

Require $env '(?m)^FRONTEND_IMAGE=remote-ops/frontend:REPLACE_WITH_FROZEN_IMAGE_TAG$' 'FRONTEND_IMAGE placeholder'
Require $env '(?m)^FRONTEND_BIND_PORT=8088$' 'frontend loopback port placeholder'
Require $compose '(?ms)^  frontend:\s+.*?image: \$\{FRONTEND_IMAGE:\?set FRONTEND_IMAGE\}.*?networks: \[frontend-ingress\].*?ports: \["127\.0\.0\.1:\$\{FRONTEND_BIND_PORT:-8088\}:8080"\]' 'frontend service isolation and loopback publication'
Require $compose '(?ms)^  frontend-ingress:\s+.*?enable_ip_masquerade: "false".*?enable_icc: "false"' 'frontend-ingress options'
Require $compose '(?ms)^  frontend:\s+.*?security_opt: \[no-new-privileges:true\]' 'frontend no-new-privileges'
Require $nginx '(?ms)location / \{\s+proxy_pass http://127\.0\.0\.1:__FRONTEND_BIND_PORT__;' 'host Nginx frontend proxy'
Require $nginx '(?ms)location = /api/health\s+.*?proxy_pass https://127\.0\.0\.1:__API_BIND_PORT__/health;' 'same-origin health alias'
Require $nginx '(?ms)location \^~ /api/|location \^~ /v1/browser/|location \^~ /guacamole/' 'existing control-plane routes retained'
Require $frontendDockerfile '(?m)^FROM nginx:1\.27-alpine$' 'pinned frontend static server base'
Require $frontendDockerfile '(?m)^COPY dist/ /usr/share/nginx/html/$' 'frozen production assets only'
Require $frontendNginx 'try_files \$uri \$uri/ /index\.html;' 'SPA fallback inside frontend container'
Require $frontendNginx 'Cache-Control "no-store, no-cache, must-revalidate"' 'index no-cache contract'
Require $platform "const apiBaseUrl = import\.meta\.env\.VITE_API_BASE_URL \?\? ''" 'same-origin API default'
Require $health 'const healthPath = apiBaseUrl' 'health path helper'
Require $health "'/api/health'" 'same-origin health default'
Require $preflight 'Manifest must bind all \$expected_image_count images' 'dynamic FE-004 Manifest count'
Require $preflight 'expected_image_count=6' 'legacy six-image compatibility path'
Require $preflight 'frontend_enabled=0' 'frontend manifest feature switch'
Require $preflight 'FRONTEND_IMAGE' 'frontend image Manifest binding'
Require $validate 'assert_network_set frontend frontend-ingress' 'runtime frontend network set'
Require $validate 'if \(\( frontend_enabled \)\)' 'runtime frontend conditional path'
Require $validate 'assert_runtime_image_provenance frontend "\$frontend_id" FRONTEND_IMAGE' 'runtime frontend provenance'
Require $validate 'assert_loopback_port frontend 8080 "\$frontend_bind_port"' 'runtime frontend loopback port'
Require $validate 'frontend host HTTP health check failed' 'runtime frontend static health check'
Require $packageBuilder "ADR-0050-\*\.md" 'r4 ADR included in FE-004 package'
Require $packageBuilder "FE-004D-\*\.md" 'r4 company supplement included in FE-004 package'
$r4Supplements = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-004D-*.md' -File)
if ($r4Supplements.Count -ne 1) { throw 'FE-004D company supplement must have exactly one tracked candidate' }
$tracked = & git -C $repo ls-files --error-unmatch -- $r4Supplements[0].FullName.Substring($repo.Length + 1) 2>$null
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($tracked)) {
    throw 'FE-004D company supplement is not tracked'
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-004 static deployment contracts'
