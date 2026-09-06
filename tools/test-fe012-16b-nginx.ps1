[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$templatePath = Join-Path $repo 'deploy/p2-003/nginx/remote-ops-p2-003.conf.template'
$curl = (Get-Command curl.exe -ErrorAction Stop).Source
$docker = (Get-Command docker.exe -ErrorAction Stop).Source
$openssl = (Get-Command openssl.exe -ErrorAction Stop).Source
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$root = Join-Path $tempRoot ('fe012-16b-nginx-' + [guid]::NewGuid().ToString('N'))
$ownershipMarker = Join-Path $root '.fe012-16b-owner'
$ownershipToken = [guid]::NewGuid().ToString('N')
$network = 'fe012-16b-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$stubContainer = 'fe012-16b-stub-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$nginxContainer = 'fe012-16b-nginx-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$utf8NoBom = New-Object Text.UTF8Encoding($false)
$portAllocationMutexName = 'Local\RemoteOps-FE012-16B-NginxPort'
$portAllocationMutex = $null
$portAllocationMutexHeld = $false
$networkId = $null
$stubContainerId = $null
$nginxContainerId = $null
$rootCreated = $false
$networkCreated = $false
$stubCreated = $false
$nginxCreated = $false
$mainPassed = $false
$cleanupFailures = New-Object 'System.Collections.Generic.List[string]'

function Invoke-Docker {
    param([string[]]$Arguments)

    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & $docker @Arguments 2>&1
        [pscustomobject]@{
            ExitCode = $LASTEXITCODE
            Output = ($output -join "`n")
        }
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Get-DockerId {
    param(
        [string]$Resource,
        [pscustomobject]$Result
    )

    if ($Result.ExitCode -ne 0) {
        throw ('FE012_BLOCKED_DOCKER_ID: ' + $Resource + ' did not complete successfully')
    }
    $id = ([string]$Result.Output).Trim()
    if ($id -notmatch '^[0-9a-fA-F]{64}$') {
        throw ('FE012_BLOCKED_DOCKER_ID: ' + $Resource + ' did not return one full immutable ID')
    }
    return $id.ToLowerInvariant()
}

function Release-PortAllocationMutex {
    if ($null -eq $script:portAllocationMutex) { return }

    $mutex = $script:portAllocationMutex
    $releaseError = $null
    try {
        if ($script:portAllocationMutexHeld) { $mutex.ReleaseMutex() }
    }
    catch {
        $releaseError = $_.Exception
    }
    finally {
        $script:portAllocationMutexHeld = $false
        $script:portAllocationMutex = $null
        try { $mutex.Dispose() }
        catch {
            if ($null -eq $releaseError) { $releaseError = $_.Exception }
        }
    }
    if ($null -ne $releaseError) {
        Add-CleanupFailure 'port-allocation' 'mutex release failed'
    }
}

function Get-FreeTcpPort {
    if ($null -ne $script:portAllocationMutex) {
        throw 'FE012_BLOCKED_PORT_ALLOCATION: port mutex is already held'
    }

    $mutex = $null
    $listener = $null
    try {
        $mutex = New-Object Threading.Mutex($false, $portAllocationMutexName)
        $script:portAllocationMutex = $mutex
        $acquired = $false
        try { $acquired = $mutex.WaitOne([TimeSpan]::FromSeconds(30)) }
        catch [Threading.AbandonedMutexException] { $acquired = $true }
        if (-not $acquired) {
            throw 'FE012_BLOCKED_PORT_ALLOCATION: timed out waiting for port mutex'
        }
        $script:portAllocationMutexHeld = $true

        $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
        $listener.Start()
        return $listener.LocalEndpoint.Port
    }
    catch {
        Release-PortAllocationMutex
        throw
    }
    finally {
        if ($null -ne $listener) { $listener.Stop() }
    }
}

function Get-StubRecords {
    $path = Join-Path $root 'stub.log'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return @() }
    return @(Get-Content -LiteralPath $path | Where-Object { -not [string]::IsNullOrWhiteSpace($_) })
}

function Wait-StubRecords {
    param([int]$Count)

    for ($attempt = 0; $attempt -lt 50; $attempt++) {
        $records = @(Get-StubRecords)
        if ($records.Count -ge $Count) { return $records }
        Start-Sleep -Milliseconds 100
    }
    return @(Get-StubRecords)
}

function Invoke-Upload {
    param([string]$Url, [string]$PayloadPath)

    $arguments = @('-k', '--silent', '--show-error', '--output', 'NUL', '--write-out', '%{http_code}',
        '--request', 'POST', '--data-binary', ('@' + $PayloadPath), $Url)
    $lastOutput = @()
    $lastExitCode = 0
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        $previousPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $lastOutput = @(& $curl @arguments 2>&1)
            $lastExitCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $previousPreference
        }
        if ($lastExitCode -eq 0) { return (($lastOutput -join '').Trim()) }
        Start-Sleep -Milliseconds 250
    }
    if ($lastExitCode -ne 0) {
        throw "curl failed for $Url (exit $lastExitCode): $($lastOutput -join "`n")"
    }
}

function Add-CleanupFailure {
    param([string]$Resource, [string]$Detail)

    $message = if ([string]::IsNullOrWhiteSpace($Detail)) { $Resource } else { $Resource + ': ' + $Detail }
    [void]$script:cleanupFailures.Add($message)
    Write-Output ('CLEANUP ' + $Resource + '=BLOCKED')
}

function Assert-DockerNameAvailable {
    param(
        [ValidateSet('container', 'network')]
        [string]$ResourceType,
        [string]$Name
    )

    $inspectArguments = @($ResourceType, 'inspect', $Name)
    $inspection = Invoke-Docker -Arguments $inspectArguments
    if ($inspection.ExitCode -eq 0) {
        throw ('FE012_BLOCKED_COLLISION: Docker ' + $ResourceType + ' name already exists')
    }
    if ($inspection.ExitCode -ne 1 -or $inspection.Output -notmatch '(?i)(no such|not found|does not exist)') {
        throw ('FE012_BLOCKED_DOCKER_PROBE: cannot prove Docker ' + $ResourceType + ' name is available')
    }
}

function Test-TempRootOwnership {
    param([switch]$RequireMarker)

    try {
        if (-not (Test-Path -LiteralPath $root -PathType Container -ErrorAction Stop)) { return $false }

        $tempBase = [IO.Path]::GetFullPath($tempRoot).TrimEnd([char[]]'\/')
        $rootFull = [IO.Path]::GetFullPath($root).TrimEnd([char[]]'\/')
        $tempPrefix = $tempBase + [IO.Path]::DirectorySeparatorChar
        if (-not $rootFull.StartsWith($tempPrefix, [StringComparison]::OrdinalIgnoreCase)) { return $false }
        $relativeName = $rootFull.Substring($tempPrefix.Length)
        if ([string]::IsNullOrWhiteSpace($relativeName) -or $relativeName.IndexOfAny([char[]]'\/') -ge 0) { return $false }

        if ($RequireMarker) {
            if (-not (Test-Path -LiteralPath $ownershipMarker -PathType Leaf -ErrorAction Stop)) { return $false }
            if ([IO.File]::ReadAllText($ownershipMarker, [Text.Encoding]::ASCII) -cne $ownershipToken) {
                return $false
            }
        }
        $owner = (Get-Acl -LiteralPath $root -ErrorAction Stop).Owner
        $currentOwner = [Security.Principal.WindowsIdentity]::GetCurrent().Name
        return -not [string]::IsNullOrWhiteSpace($owner) -and
            $owner.Equals($currentOwner, [StringComparison]::OrdinalIgnoreCase)
    }
    catch {
        return $false
    }
}

function New-OwnedTempRoot {
    if (Test-Path -LiteralPath $root) {
        throw 'FE012_BLOCKED_TEMP_COLLISION: generated temporary directory already exists'
    }
    try {
        New-Item -ItemType Directory -Path $root -ErrorAction Stop | Out-Null
    }
    catch {
        throw 'FE012_BLOCKED_TEMP_CREATE: could not create an unused temporary directory'
    }
    if (-not (Test-Path -LiteralPath $root -PathType Container)) {
        throw 'FE012_BLOCKED_TEMP_CREATE: created temporary path is not a directory'
    }
    $script:rootCreated = $true
    if (-not (Test-TempRootOwnership)) {
        throw 'FE012_BLOCKED_TEMP_OWNERSHIP: created temporary directory is not owned by this invocation'
    }

    $markerStream = $null
    $markerError = $null
    try {
        $markerStream = [IO.File]::Open(
            $ownershipMarker,
            [IO.FileMode]::CreateNew,
            [IO.FileAccess]::Write,
            [IO.FileShare]::None
        )
        $markerBytes = [Text.Encoding]::ASCII.GetBytes($ownershipToken)
        $markerStream.Write($markerBytes, 0, $markerBytes.Length)
        $markerStream.Flush()
    }
    catch {
        $markerError = $_.Exception
    }
    finally {
        if ($null -ne $markerStream) { $markerStream.Dispose() }
    }
    if ($null -ne $markerError) {
        if (Test-TempRootOwnership) {
            try {
                if (Test-TempRootHasReparsePoint) {
                    throw 'temporary directory contains a reparse point'
                }
                Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop
                if (Test-Path -LiteralPath $root) {
                    throw 'temporary directory remains after owner-marker failure cleanup'
                }
                $script:rootCreated = $false
                Write-Output 'CLEANUP temporary-directory=PASS'
            }
            catch {
                Add-CleanupFailure 'temporary-directory' 'owner-marker failure cleanup failed'
            }
        }
        throw 'FE012_BLOCKED_TEMP_OWNERSHIP: could not establish the temporary directory owner marker'
    }
}

function Test-OwnedTempRoot {
    return $script:rootCreated -and (Test-TempRootOwnership -RequireMarker)
}

function Test-TempRootHasReparsePoint {
    try {
        $pending = New-Object 'System.Collections.Generic.Stack[System.IO.DirectoryInfo]'
        $rootInfo = Get-Item -LiteralPath $root -Force -ErrorAction Stop
        if (($rootInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $true }
        $pending.Push($rootInfo)

        while ($pending.Count -gt 0) {
            $directory = $pending.Pop()
            $children = @(Get-ChildItem -LiteralPath $directory.FullName -Force -ErrorAction Stop)
            foreach ($child in $children) {
                if (($child.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $true }
                if ($child -is [IO.DirectoryInfo]) { $pending.Push($child) }
            }
        }
        return $false
    }
    catch {
        throw 'FE012_BLOCKED_REPARSE_SCAN: could not inspect every temporary-directory child'
    }
}

function Stop-Nginx {
    if (-not $script:nginxCreated) { return }
    if ([string]::IsNullOrWhiteSpace($script:nginxContainerId)) {
        Add-CleanupFailure 'nginx-container' 'immutable container ID was not captured'
        return
    }
    try {
        $dockerAvailable = Test-Path -LiteralPath $docker -PathType Leaf -ErrorAction Stop
    }
    catch {
        Add-CleanupFailure 'nginx-container' 'docker executable probe failed'
        return
    }
    if (-not $dockerAvailable) {
        Add-CleanupFailure 'nginx-container' 'docker executable unavailable'
        return
    }
    try { $result = Invoke-Docker -Arguments @('rm', '-f', $script:nginxContainerId) }
    catch {
        Add-CleanupFailure 'nginx-container' 'docker rm invocation failed'
        return
    }
    if ($result.ExitCode -ne 0) {
        Add-CleanupFailure 'nginx-container' 'docker rm failed'
        return
    }
    $script:nginxCreated = $false
    $script:nginxContainerId = $null
    Write-Output 'CLEANUP nginx-container=PASS'
}

function Stop-Stub {
    if (-not $script:stubCreated) { return }
    if ([string]::IsNullOrWhiteSpace($script:stubContainerId)) {
        Add-CleanupFailure 'upstream-stub' 'immutable container ID was not captured'
        return
    }
    try {
        $dockerAvailable = Test-Path -LiteralPath $docker -PathType Leaf -ErrorAction Stop
    }
    catch {
        Add-CleanupFailure 'upstream-stub' 'docker executable probe failed'
        return
    }
    if (-not $dockerAvailable) {
        Add-CleanupFailure 'upstream-stub' 'docker executable unavailable'
        return
    }
    try { $result = Invoke-Docker -Arguments @('rm', '-f', $script:stubContainerId) }
    catch {
        Add-CleanupFailure 'upstream-stub' 'docker rm invocation failed'
        return
    }
    if ($result.ExitCode -ne 0) {
        Add-CleanupFailure 'upstream-stub' 'docker rm failed'
        return
    }
    $script:stubCreated = $false
    $script:stubContainerId = $null
    Write-Output 'CLEANUP upstream-stub=PASS'
}

function Remove-TestNetwork {
    if (-not $script:networkCreated) { return }
    if ([string]::IsNullOrWhiteSpace($script:networkId)) {
        Add-CleanupFailure 'docker-network' 'immutable network ID was not captured'
        return
    }
    try {
        $dockerAvailable = Test-Path -LiteralPath $docker -PathType Leaf -ErrorAction Stop
    }
    catch {
        Add-CleanupFailure 'docker-network' 'docker executable probe failed'
        return
    }
    if (-not $dockerAvailable) {
        Add-CleanupFailure 'docker-network' 'docker executable unavailable'
        return
    }
    try { $result = Invoke-Docker -Arguments @('network', 'rm', $script:networkId) }
    catch {
        Add-CleanupFailure 'docker-network' 'docker network rm invocation failed'
        return
    }
    if ($result.ExitCode -ne 0) {
        Add-CleanupFailure 'docker-network' 'docker network rm failed'
        return
    }
    $script:networkCreated = $false
    $script:networkId = $null
    Write-Output 'CLEANUP docker-network=PASS'
}

function Remove-OwnedTempRoot {
    if (-not $script:rootCreated) { return }
    try {
        $rootExists = Test-Path -LiteralPath $root -ErrorAction Stop
    }
    catch {
        Add-CleanupFailure 'temporary-directory' 'temporary directory probe failed; refusing recursive cleanup'
        return
    }
    if (-not $rootExists) {
        $script:rootCreated = $false
        Write-Output 'CLEANUP temporary-directory=PASS'
        return
    }
    if (-not (Test-OwnedTempRoot)) {
        Add-CleanupFailure 'temporary-directory' 'ownership guard failed; refusing recursive cleanup'
        return
    }
    try {
        $hasReparsePoint = Test-TempRootHasReparsePoint
    }
    catch {
        Add-CleanupFailure 'temporary-directory' 'reparse-point scan failed; refusing recursive cleanup'
        return
    }
    if ($hasReparsePoint) {
        Add-CleanupFailure 'temporary-directory' 'reparse point found; refusing recursive cleanup'
        return
    }
    try {
        Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction Stop
    }
    catch {
        Add-CleanupFailure 'temporary-directory' 'owned directory removal failed'
        return
    }
    try {
        $rootRemains = Test-Path -LiteralPath $root -ErrorAction Stop
    }
    catch {
        Add-CleanupFailure 'temporary-directory' 'temporary directory post-removal probe failed'
        return
    }
    if ($rootRemains) {
        Add-CleanupFailure 'temporary-directory' 'owned directory remains after removal'
        return
    }
    $script:rootCreated = $false
    Write-Output 'CLEANUP temporary-directory=PASS'
}

function Start-NginxInner {
    param([string]$Name, [string]$ConfigPath, [int]$HostPort)

    $cleanupCount = $script:cleanupFailures.Count
    Stop-Nginx
    if ($script:cleanupFailures.Count -ne $cleanupCount) {
        throw 'FE012_BLOCKED_CLEANUP: previous Nginx container cleanup failed'
    }
    $nginxMount = 'type=bind,source=' + $root + ',destination=/test,readonly'
    $configMount = 'type=bind,source=' + $ConfigPath + ',destination=/etc/nginx/conf.d/default.conf,readonly'
    $publish = '127.0.0.1:{0}:443' -f $HostPort
    $nginxResult = Invoke-Docker @('run', '--pull', 'never', '-d', '--name', $nginxContainer, '--network', $script:networkId,
        '--publish', $publish, '--mount', $nginxMount, '--mount', $configMount,
        'nginx:1.27-alpine', 'nginx', '-g', 'daemon off;')
    if ($nginxResult.ExitCode -ne 0) { throw "$Name Nginx start failed: $($nginxResult.Output)" }
    $script:nginxCreated = $true
    $script:nginxContainerId = Get-DockerId -Resource ($Name + ' Nginx container') -Result $nginxResult
    Write-Output ($Name + '_NGINX_CONTAINER_ID=' + $script:nginxContainerId)

    $nginxTest = Invoke-Docker @('exec', $script:nginxContainerId, 'nginx', '-t')
    if ($nginxTest.ExitCode -ne 0) { throw "$Name Nginx config test failed: $($nginxTest.Output)" }
    Write-Output ($Name + '_NGINX_CONFIG_TEST=PASS')
}

function Start-Nginx {
    param([string]$Name, [string]$ConfigPath, [int]$HostPort)

    if (-not $script:portAllocationMutexHeld) {
        throw 'FE012_BLOCKED_PORT_ALLOCATION: Nginx start requires the port mutex'
    }
    try {
        Start-NginxInner -Name $Name -ConfigPath $ConfigPath -HostPort $HostPort
    }
    finally {
        Release-PortAllocationMutex
    }
}

function Invoke-NginxCase {
    param(
        [string]$Name,
        [string]$ConfigPath,
        [int]$HostPort,
        [string]$ExpectedGuacamoleStatus,
        [string]$ExpectedApiStatus,
        [int]$ExpectedGuacamoleDelta,
        [int]$ExpectedApiDelta,
        [int]$ExpectedExitCode,
        [bool]$ValidateBody,
        [bool]$ExpectFailure
    )

    Start-Nginx -Name $Name -ConfigPath $ConfigPath -HostPort $HostPort
    try {
        $beforeRecords = @(Get-StubRecords)
        $guacamoleUrl = 'https://127.0.0.1:{0}/guacamole/api/session/tunnels/test/zip' -f $HostPort
        $apiUrl = 'https://127.0.0.1:{0}/api/transfer-status' -f $HostPort
        $guacamoleStatus = Invoke-Upload -Url $guacamoleUrl -PayloadPath $payloadPath
        if ($ExpectedGuacamoleStatus -eq '200') {
            $recordsAfterGuacamole = @(Wait-StubRecords -Count ($beforeRecords.Count + 1))
        }
        else {
            Start-Sleep -Milliseconds 200
            $recordsAfterGuacamole = @(Get-StubRecords)
        }
        $apiStatus = Invoke-Upload -Url $apiUrl -PayloadPath $payloadPath
        $recordsAfterApi = @(Get-StubRecords)
        $guacamoleDelta = $recordsAfterGuacamole.Count - $beforeRecords.Count
        $apiDelta = $recordsAfterApi.Count - $recordsAfterGuacamole.Count
        $recordParts = if ($guacamoleDelta -gt 0) {
            $recordsAfterGuacamole[$beforeRecords.Count] -split ' '
        }
        else { @() }

        Write-Output ($Name + '_GUACAMOLE_LARGE_STATUS=' + $guacamoleStatus)
        Write-Output ($Name + '_UPSTREAM_REQUESTS_BEFORE=' + $beforeRecords.Count)
        Write-Output ($Name + '_UPSTREAM_REQUESTS_AFTER_GUACAMOLE=' + $recordsAfterGuacamole.Count)
        Write-Output ($Name + '_UPSTREAM_REQUEST_DELTA_GUACAMOLE=' + $guacamoleDelta)
        if ($recordParts.Count -eq 4) {
            Write-Output ($Name + '_UPSTREAM_PATH=' + $recordParts[1])
            Write-Output ($Name + '_UPSTREAM_CONTENT_LENGTH=' + $recordParts[2])
            Write-Output ($Name + '_UPSTREAM_BYTES_READ=' + $recordParts[3])
        }
        Write-Output ($Name + '_API_LARGE_STATUS=' + $apiStatus)
        Write-Output ($Name + '_UPSTREAM_REQUESTS_AFTER_API=' + $recordsAfterApi.Count)
        Write-Output ($Name + '_UPSTREAM_REQUEST_DELTA_API=' + $apiDelta)

        $passed = $guacamoleStatus -eq $ExpectedGuacamoleStatus -and
            $apiStatus -eq $ExpectedApiStatus -and
            $guacamoleDelta -eq $ExpectedGuacamoleDelta -and
            $apiDelta -eq $ExpectedApiDelta
        if ($ValidateBody) {
            $passed = $passed -and $recordParts.Count -eq 4 -and
                $recordParts[0] -eq 'POST' -and
                $recordParts[1] -eq '/guacamole/api/session/tunnels/test/zip' -and
                $recordParts[2] -eq '1048577' -and
                $recordParts[3] -eq '1048577'
        }
        if (-not $passed) {
            throw "$Name assertion failed: expected Guacamole=$ExpectedGuacamoleStatus/API=$ExpectedApiStatus/GuacamoleDelta=$ExpectedGuacamoleDelta/ApiDelta=$ExpectedApiDelta"
        }
        if ($ExpectFailure) {
            Write-Output ($Name + '_OBSERVATION=PASS')
            throw 'FE012_EXPECTED_RED_FAILURE: old template reproduced the pre-fix 413 boundary'
        }
        Write-Output ($Name + '_EXIT_CODE=' + $ExpectedExitCode)
        Write-Output ($Name + '_ASSERTION=PASS')
    }
    finally {
        Stop-Nginx
    }
}

try {
    New-OwnedTempRoot
    $tlsDirectory = Join-Path $root 'tls'
    New-Item -ItemType Directory -Path $tlsDirectory -ErrorAction Stop | Out-Null
    $fixedConfigPath = Join-Path $root 'nginx-fixed.conf'
    $legacyConfigPath = Join-Path $root 'nginx-legacy.conf'
    $stubScriptPath = Join-Path $root 'stub.py'
    $stubLogPath = Join-Path $root 'stub.log'
    $payloadPath = Join-Path $root 'payload.bin'
    $certificatePath = Join-Path $tlsDirectory 'server.crt'
    $keyPath = Join-Path $tlsDirectory 'server.key'

    $opensslArguments = @(
        'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
        '-subj', '/CN=localhost', '-keyout', $keyPath, '-out', $certificatePath
    )
    $opensslConfig = Join-Path (Split-Path (Split-Path $openssl -Parent) -Parent) 'ssl/openssl.cnf'
    if (Test-Path -LiteralPath $opensslConfig -PathType Leaf) {
        $opensslArguments += @('-config', $opensslConfig)
    }
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $certificateResult = & $openssl @opensslArguments 2>&1
        $certificateExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($certificateExitCode -ne 0) {
        throw "openssl failed: $($certificateResult -join "`n")"
    }

    $payload = New-Object byte[] 1048577
    [IO.File]::WriteAllBytes($payloadPath, $payload)
    [IO.File]::WriteAllText($stubLogPath, '', [Text.Encoding]::ASCII)

    $stubScript = @'
import http.server
import pathlib
import sys

LOG = pathlib.Path(sys.argv[1])


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        length = int(self.headers.get("Content-Length", "-1"))
        remaining = length
        received = 0
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                break
            received += len(chunk)
            remaining -= len(chunk)
        with LOG.open("a", encoding="ascii") as stream:
            stream.write(f"{self.command} {self.path} {length} {received}\n")
        self.send_response(200)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format, *args):
        return


http.server.ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
'@
    [IO.File]::WriteAllText($stubScriptPath, $stubScript, $utf8NoBom)

    $template = [IO.File]::ReadAllText($templatePath)
    $stubAddress = $stubContainer + ':8080'
    $fixedConfig = $template.Replace('__REMOTE_OPS_BROWSER_SERVER_NAME__', 'localhost')
    $fixedConfig = $fixedConfig.Replace('__REMOTE_OPS_BROWSER_TLS_CERT_FILE__', '/test/tls/server.crt')
    $fixedConfig = $fixedConfig.Replace('__REMOTE_OPS_BROWSER_TLS_KEY_FILE__', '/test/tls/server.key')
    $fixedConfig = $fixedConfig.Replace('__REMOTE_OPS_INTERNAL_CA_FILE__', '/test/tls/server.crt')
    $fixedConfig = $fixedConfig.Replace('__API_BIND_PORT__', '19991')
    $fixedConfig = $fixedConfig.Replace('__GATEWAY_BIND_PORT__', '19992')
    $fixedConfig = $fixedConfig.Replace('__FRONTEND_BIND_PORT__', '19993')
    $fixedConfig = $fixedConfig.Replace('127.0.0.1:__GUACAMOLE_BIND_PORT__', $stubAddress)
    if ([regex]::Matches($fixedConfig, '(?m)^\s+client_max_body_size 0;\s*$').Count -ne 1) {
        throw 'fixed template must contain exactly one Guacamole route body-size override'
    }
    $legacyConfig = $fixedConfig -replace '(?m)^\s+client_max_body_size 0;\s*\r?\n', ''
    if ($legacyConfig -eq $fixedConfig -or $legacyConfig -match '(?m)^\s+client_max_body_size 0;\s*$') {
        throw 'legacy template fixture did not remove the Guacamole route body-size override'
    }
    [IO.File]::WriteAllText($fixedConfigPath, $fixedConfig, $utf8NoBom)
    [IO.File]::WriteAllText($legacyConfigPath, $legacyConfig, $utf8NoBom)

    Assert-DockerNameAvailable -ResourceType 'network' -Name $network
    Assert-DockerNameAvailable -ResourceType 'container' -Name $stubContainer
    Assert-DockerNameAvailable -ResourceType 'container' -Name $nginxContainer
    $networkResult = Invoke-Docker @('network', 'create', '--driver', 'bridge', $network)
    if ($networkResult.ExitCode -ne 0) { throw "docker network create failed: $($networkResult.Output)" }
    $script:networkCreated = $true
    $script:networkId = Get-DockerId -Resource 'network create' -Result $networkResult
    Write-Output ('NETWORK_ID=' + $script:networkId)

    $mount = 'type=bind,source=' + $root + ',destination=/test'
    $stubResult = Invoke-Docker @('run', '--pull', 'never', '-d', '--name', $stubContainer, '--network', $script:networkId,
        '--mount', $mount, 'python:3.12-alpine', 'python', '/test/stub.py', '/test/stub.log')
    if ($stubResult.ExitCode -ne 0) { throw "upstream stub start failed: $($stubResult.Output)" }
    $script:stubCreated = $true
    $script:stubContainerId = Get-DockerId -Resource 'upstream stub container' -Result $stubResult
    Write-Output ('UPSTREAM_STUB_CONTAINER_ID=' + $script:stubContainerId)

    $legacyRedExitCode = 0
    try {
        Invoke-NginxCase -Name 'LEGACY_RED' -ConfigPath $legacyConfigPath -HostPort (Get-FreeTcpPort) `
            -ExpectedGuacamoleStatus '413' -ExpectedApiStatus '413' -ExpectedGuacamoleDelta 0 -ExpectedApiDelta 0 `
            -ExpectedExitCode 1 -ValidateBody:$false -ExpectFailure:$true
    }
    catch {
        if ($_.Exception.Message -notlike 'FE012_EXPECTED_RED_FAILURE:*') { throw }
        $legacyRedExitCode = 1
        Write-Output ('LEGACY_RED_EXIT_CODE=' + $legacyRedExitCode)
        Write-Output 'LEGACY_RED_ASSERTION=EXPECTED_FAIL'
    }
    if ($legacyRedExitCode -ne 1) { throw 'legacy RED assertion unexpectedly returned success' }
    Invoke-NginxCase -Name 'FIXED_GREEN' -ConfigPath $fixedConfigPath -HostPort (Get-FreeTcpPort) `
        -ExpectedGuacamoleStatus '200' -ExpectedApiStatus '413' -ExpectedGuacamoleDelta 1 -ExpectedApiDelta 0 `
        -ExpectedExitCode 0 -ValidateBody:$true -ExpectFailure:$false

    $script:mainPassed = $true
}
finally {
    Stop-Nginx
    Stop-Stub
    Remove-TestNetwork
    Remove-OwnedTempRoot
    Release-PortAllocationMutex
    if ($script:cleanupFailures.Count -gt 0) {
        Write-Output ('CLEANUP_FAILURES=' + ($script:cleanupFailures -join '; '))
        Write-Output 'RESULT: BLOCKED'
        throw ('FE012_BLOCKED_CLEANUP: ' + ($script:cleanupFailures -join '; '))
    }
    if ($script:mainPassed) {
        Write-Output 'RESULT: PASS'
        Write-Output 'CHECK: FE-012-16B Nginx old-template RED to fixed-template GREEN with ordinary API bound'
    }
}
