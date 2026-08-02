[CmdletBinding()]
param(
    [string] $Destination = ''
)

# P2-003B local/source probe only. It downloads no credentials and never
# contacts a company, hospital, Proxmox, Guacamole, or RDP environment.
$ErrorActionPreference = 'Stop'

if ([string]::IsNullOrWhiteSpace($Destination)) {
    $scriptRoot = $PSScriptRoot
    if ([string]::IsNullOrWhiteSpace($scriptRoot)) {
        $scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Definition
    }
    $Destination = Join-Path $scriptRoot 'runtime/p2-003b-source'
}

$version = '1.6.0'
$archiveName = "guacamole-client-$version.tar.gz"
$archiveUrl = "https://archive.apache.org/dist/guacamole/$version/source/$archiveName"
$expectedSha256 = '81f9fd5a7b4377fb0ee295d0d4fec92e9667f2aafaa3d0ed8937f535deabdee4'

$destinationPath = [System.IO.Path]::GetFullPath($Destination)
New-Item -ItemType Directory -Force -Path $destinationPath | Out-Null
$archivePath = Join-Path $destinationPath $archiveName

if (-not (Test-Path -LiteralPath $archivePath)) {
    Write-Output "Downloading official Apache source archive: $archiveUrl"
    Invoke-WebRequest -Uri $archiveUrl -OutFile $archivePath -UseBasicParsing
}

$actualSha256 = (Get-FileHash -LiteralPath $archivePath -Algorithm SHA256).Hash.ToLowerInvariant()
if ($actualSha256 -ne $expectedSha256) {
    throw "SHA-256 mismatch for $archiveName. Expected $expectedSha256, got $actualSha256."
}

$sourceRoot = Join-Path $destinationPath "src/guacamole-client-$version"
if (-not (Test-Path -LiteralPath $sourceRoot)) {
    $extractRoot = Join-Path $destinationPath 'src'
    New-Item -ItemType Directory -Force -Path $extractRoot | Out-Null
    tar -xzf $archivePath -C $extractRoot
}

$requiredFiles = @(
    'guacamole-ext/src/main/java/org/apache/guacamole/net/auth/AuthenticationProvider.java',
    'guacamole-ext/src/main/java/org/apache/guacamole/net/auth/Credentials.java',
    'guacamole-ext/src/main/java/org/apache/guacamole/net/event/TunnelConnectEvent.java',
    'guacamole-ext/src/main/java/org/apache/guacamole/net/event/TunnelCloseEvent.java',
    'guacamole-ext/src/main/java/org/apache/guacamole/net/event/listener/Listener.java',
    'guacamole-common/src/main/java/org/apache/guacamole/net/GuacamoleTunnel.java',
    'guacamole/src/main/java/org/apache/guacamole/tunnel/TunnelRequestService.java'
)

foreach ($relativePath in $requiredFiles) {
    $path = Join-Path $sourceRoot $relativePath
    if (-not (Test-Path -LiteralPath $path)) {
        throw "Required Guacamole 1.6.0 source path is missing: $relativePath"
    }
}

$connectEvent = Get-Content -Raw (Join-Path $sourceRoot $requiredFiles[2])
$closeEvent = Get-Content -Raw (Join-Path $sourceRoot $requiredFiles[3])
$tunnel = Get-Content -Raw (Join-Path $sourceRoot $requiredFiles[5])
$requestService = Get-Content -Raw (Join-Path $sourceRoot $requiredFiles[6])

if ($connectEvent -notmatch 'getTunnel\(\)' -or
    $closeEvent -notmatch 'getTunnel\(\)' -or
    $tunnel -notmatch 'UUID getUUID\(\)' -or
    $requestService -notmatch 'new TunnelConnectEvent' -or
    $requestService -notmatch 'new TunnelCloseEvent') {
    throw 'One or more expected public event/tunnel declarations were not found.'
}

Write-Output "PASS Guacamole source version=$version"
Write-Output "PASS archive=$archiveName"
Write-Output "PASS sha256=$actualSha256"
Write-Output "PASS sourceRoot=$sourceRoot"
Write-Output 'PASS public AuthenticationProvider/Credentials/Listener/event/tunnel paths present'
Write-Output 'PASS TunnelRequestService constructs connect and close events'
