[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$templatePath = Join-Path $repo 'deploy/p2-003/nginx/remote-ops-p2-003.conf.template'
$curl = (Get-Command curl.exe -ErrorAction Stop).Source
$docker = (Get-Command docker.exe -ErrorAction Stop).Source
$openssl = (Get-Command openssl.exe -ErrorAction Stop).Source
$root = Join-Path ([IO.Path]::GetTempPath()) ('fe012-16b-nginx-' + [guid]::NewGuid().ToString('N'))
$network = 'fe012-16b-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$stubContainer = 'fe012-16b-stub-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$nginxContainer = 'fe012-16b-nginx-' + [guid]::NewGuid().ToString('N').Substring(0, 12)
$utf8NoBom = New-Object Text.UTF8Encoding($false)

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

function Get-FreeTcpPort {
    $listener = New-Object Net.Sockets.TcpListener([Net.IPAddress]::Loopback, 0)
    try {
        $listener.Start()
        return $listener.LocalEndpoint.Port
    }
    finally {
        $listener.Stop()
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

try {
    New-Item -ItemType Directory -Force -Path $root | Out-Null
    $tlsDirectory = Join-Path $root 'tls'
    New-Item -ItemType Directory -Force -Path $tlsDirectory | Out-Null
    $configPath = Join-Path $root 'nginx.conf'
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
    $config = $template.Replace('__REMOTE_OPS_BROWSER_SERVER_NAME__', 'localhost')
    $config = $config.Replace('__REMOTE_OPS_BROWSER_TLS_CERT_FILE__', '/test/tls/server.crt')
    $config = $config.Replace('__REMOTE_OPS_BROWSER_TLS_KEY_FILE__', '/test/tls/server.key')
    $config = $config.Replace('__REMOTE_OPS_INTERNAL_CA_FILE__', '/test/tls/server.crt')
    $config = $config.Replace('__API_BIND_PORT__', '19991')
    $config = $config.Replace('__GATEWAY_BIND_PORT__', '19992')
    $config = $config.Replace('__FRONTEND_BIND_PORT__', '19993')
    $config = $config.Replace('127.0.0.1:__GUACAMOLE_BIND_PORT__', $stubAddress)
    [IO.File]::WriteAllText($configPath, $config, $utf8NoBom)

    $networkResult = Invoke-Docker @('network', 'create', '--driver', 'bridge', $network)
    if ($networkResult.ExitCode -ne 0) { throw "docker network create failed: $($networkResult.Output)" }

    $mount = 'type=bind,source=' + $root + ',destination=/test'
    $stubResult = Invoke-Docker @('run', '--pull', 'never', '-d', '--name', $stubContainer, '--network', $network,
        '--mount', $mount, 'python:3.12-alpine', 'python', '/test/stub.py', '/test/stub.log')
    if ($stubResult.ExitCode -ne 0) { throw "upstream stub start failed: $($stubResult.Output)" }

    $nginxMount = $mount + ',readonly'
    $configMount = 'type=bind,source=' + $configPath + ',destination=/etc/nginx/conf.d/default.conf,readonly'
    $hostPort = Get-FreeTcpPort
    $publish = '127.0.0.1:{0}:443' -f $hostPort
    $nginxResult = Invoke-Docker @('run', '--pull', 'never', '-d', '--name', $nginxContainer, '--network', $network,
        '--publish', $publish, '--mount', $nginxMount, '--mount', $configMount,
        'nginx:1.27-alpine', 'nginx', '-g', 'daemon off;')
    if ($nginxResult.ExitCode -ne 0) { throw "Nginx start failed: $($nginxResult.Output)" }

    $nginxTest = Invoke-Docker @('exec', $nginxContainer, 'nginx', '-t')
    if ($nginxTest.ExitCode -ne 0) { throw "Nginx config test failed: $($nginxTest.Output)" }
    Write-Output 'OBSERVED_NGINX_CONFIG_TEST=PASS'

    $guacamoleUrl = 'https://127.0.0.1:{0}/guacamole/api/session/tunnels/test/zip' -f $hostPort
    $apiUrl = 'https://127.0.0.1:{0}/api/transfer-status' -f $hostPort
    $guacamoleStatus = Invoke-Upload -Url $guacamoleUrl -PayloadPath $payloadPath
    $recordsAfterGuacamole = @(Wait-StubRecords -Count 1)
    $apiStatus = Invoke-Upload -Url $apiUrl -PayloadPath $payloadPath
    $recordsAfterApi = @(Get-StubRecords)
    $recordParts = if ($recordsAfterGuacamole.Count -gt 0) { $recordsAfterGuacamole[0] -split ' ' } else { @() }
    $apiUpstreamDelta = $recordsAfterApi.Count - $recordsAfterGuacamole.Count

    Write-Output ('OBSERVED_GUACAMOLE_LARGE_STATUS=' + $guacamoleStatus)
    Write-Output ('OBSERVED_UPSTREAM_REQUESTS_AFTER_GUACAMOLE=' + $recordsAfterGuacamole.Count)
    if ($recordParts.Count -eq 4) {
        Write-Output ('OBSERVED_UPSTREAM_PATH=' + $recordParts[1])
        Write-Output ('OBSERVED_UPSTREAM_CONTENT_LENGTH=' + $recordParts[2])
        Write-Output ('OBSERVED_UPSTREAM_BYTES_READ=' + $recordParts[3])
    }
    Write-Output ('OBSERVED_API_LARGE_STATUS=' + $apiStatus)
    Write-Output ('OBSERVED_UPSTREAM_REQUESTS_AFTER_API=' + $recordsAfterApi.Count)
    Write-Output ('OBSERVED_API_UPSTREAM_REQUEST_DELTA=' + $apiUpstreamDelta)

    if ($guacamoleStatus -ne '200') {
        throw "large Guacamole upload did not reach upstream: expected HTTP 200 from stub, got HTTP $guacamoleStatus"
    }
    if ($recordsAfterGuacamole.Count -ne 1) {
        throw "large Guacamole upload upstream request count was $($recordsAfterGuacamole.Count), expected 1"
    }
    if ($recordParts.Count -ne 4 -or $recordParts[0] -ne 'POST' -or $recordParts[1] -ne '/guacamole/api/session/tunnels/test/zip' `
        -or $recordParts[2] -ne '1048577' -or $recordParts[3] -ne '1048577') {
        throw "upstream did not receive the expected Guacamole request/body: $($recordsAfterGuacamole[0])"
    }
    if ($apiStatus -ne '413') {
        throw "large ordinary API request was not rejected by the bounded server policy: expected HTTP 413, got HTTP $apiStatus"
    }
    if ($apiUpstreamDelta -ne 0) {
        throw "ordinary API rejection reached the Guacamole upstream: request delta is $apiUpstreamDelta, expected 0"
    }

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-012-16B Nginx HTTPS stub route-scoped body-size and ordinary API bound'
}
finally {
    if (Get-Command docker.exe -ErrorAction SilentlyContinue) {
        $cleanupPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & $docker rm -f $nginxContainer $stubContainer 2>$null | Out-Null
            & $docker network rm $network 2>$null | Out-Null
        }
        finally {
            $ErrorActionPreference = $cleanupPreference
        }
    }
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
