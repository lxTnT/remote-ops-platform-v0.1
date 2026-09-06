[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$scriptPath = Join-Path $repo 'tools/test-fe012-16b-nginx.ps1'
if (-not (Test-Path -LiteralPath $scriptPath -PathType Leaf)) {
    throw 'FE-012-16B Nginx runtime test is missing'
}
$scriptText = [IO.File]::ReadAllText($scriptPath)
$p2NegativePath = Join-Path $repo 'tools/test-p2-003d-negative.ps1'
if (-not (Test-Path -LiteralPath $p2NegativePath -PathType Leaf)) {
    throw 'P2-003D negative regression is missing'
}
$p2NegativeText = [IO.File]::ReadAllText($p2NegativePath)

function Require([string]$Pattern, [string]$Reason) {
    if ($scriptText -notmatch $Pattern) {
        throw "FE-012-16B cleanup contract missing: $Reason"
    }
}

Require '\$networkId\s*=\s*\$null' 'network ID state'
Require '\$stubContainerId\s*=\s*\$null' 'upstream stub container ID state'
Require '\$nginxContainerId\s*=\s*\$null' 'Nginx container ID state'
Require 'Get-DockerId' 'immutable Docker ID parser'
Require "'\^\[0-9a-fA-F\]\{64\}\$'" 'full Docker ID validation'
Require 'did not return one full immutable ID' 'malformed Docker ID fail-closed reason'
Require 'ReparsePoint' 'temporary tree reparse-point inspection'
Require 'Get-ChildItem[^\r\n]*-Force' 'recursive temporary tree scan before removal'
Require 'Threading\.Mutex|System\.Threading\.Mutex' 'process-level port allocation mutex'
Require 'WaitOne' 'port allocation mutex acquisition'
Require 'ReleaseMutex' 'port allocation mutex release'
Require '\$script:networkId\s*=\s*Get-DockerId[^\r\n]*network' 'network create output is captured as an ID'
Require '\$script:stubContainerId\s*=\s*Get-DockerId[^\r\n]*stub' 'stub docker run output is captured as an ID'
Require '\$script:nginxContainerId\s*=\s*Get-DockerId[^\r\n]*nginx' 'Nginx docker run output is captured as an ID'
Require "'--network', \`$script:networkId" 'container attachment uses the immutable network ID'
Require 'NETWORK_ID=' 'network ID is recorded in test output'
Require 'UPSTREAM_STUB_CONTAINER_ID=' 'stub container ID is recorded in test output'
Require 'NGINX_CONTAINER_ID=' 'Nginx container ID is recorded in test output'

Require "'exec', \`$script:nginxContainerId" 'Nginx exec uses the immutable ID'
Require "'rm', '-f', \`$script:nginxContainerId" 'Nginx cleanup uses the immutable ID'
Require "'rm', '-f', \`$script:stubContainerId" 'stub cleanup uses the immutable ID'
Require "'network', 'rm', \`$script:networkId" 'network cleanup uses the immutable ID'

if ($scriptText -match "'exec', \`$nginxContainer\b") {
    throw 'FE-012-16B negative contract failed: Nginx exec still targets a replaceable name'
}
if ($scriptText -match "'rm', '-f', \`$nginxContainer\b") {
    throw 'FE-012-16B negative contract failed: Nginx cleanup still targets a replaceable name'
}
if ($scriptText -match "'rm', '-f', \`$stubContainer\b") {
    throw 'FE-012-16B negative contract failed: stub cleanup still targets a replaceable name'
}
if ($scriptText -match "'network', 'rm', \`$network\b") {
    throw 'FE-012-16B negative contract failed: network cleanup still targets a replaceable name'
}
if ($scriptText -match "'--network', \`$network\b") {
    throw 'FE-012-16B negative contract failed: container attachment still targets a replaceable network name'
}
Require 'Write-Output .+RESULT: BLOCKED|Write-Output ''RESULT: BLOCKED''' 'cleanup failures report BLOCKED'
Require "throw \('FE012_BLOCKED_CLEANUP:" 'cleanup failures return nonzero'

if ($p2NegativeText -match 'SilentlyContinue') {
    throw 'FE-012-16B negative contract failed: P2-003D cleanup still suppresses errors'
}
if ($p2NegativeText -notmatch 'RESULT: BLOCKED' -or $p2NegativeText -notmatch 'FE012_BLOCKED_CLEANUP') {
    throw 'FE-012-16B cleanup contract missing: P2-003D cleanup failure BLOCKED/nonzero path'
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-012-16B immutable Docker ID capture and replacement-name cleanup negatives'
