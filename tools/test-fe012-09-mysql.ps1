[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$mysqlImage = 'mysql@sha256:b3b90af2a6552ae30c266fdb7d5dd55f3afb72404bb78d37fe8a23eb857fd3fb'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$suffix = [guid]::NewGuid().ToString('N').Substring(0, 12)
$network = "remoteops-fe012-09-mysql-net-$suffix"
$container = "remoteops-fe012-09-mysql-$suffix"
$database = 'remote_ops'
$user = "fe01209_$suffix"
$rootPassword = "Root-Fe01209-$suffix"
$userPassword = "User-Fe01209-$suffix"
$networkCreated = $false
$containerCreated = $false
$cleanupFailures = @()
$gatePassed = $false
$oldGatewayDatabaseUrl = $env:GATEWAY_RUNTIME_DATABASE_URL
$oldRunGateway = $env:RUN_GATEWAY_MYSQL_RUNTIME_TESTS
$oldPythonPath = $env:PYTHONPATH

function Invoke-Docker([string[]]$Arguments) {
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = & docker @Arguments 2>&1 | Out-String
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $oldPreference }
    return [pscustomobject]@{ ExitCode = $exitCode; Output = $output }
}

function Require-Docker([string[]]$Arguments, [string]$Failure) {
    $result = Invoke-Docker $Arguments
    if ($result.ExitCode -ne 0) { throw $Failure }
    return $result.Output.Trim()
}

try {
    $null = Get-Command docker -ErrorAction Stop
    $inspect = Invoke-Docker @('image', 'inspect', $mysqlImage)
    if ($inspect.ExitCode -ne 0) {
        throw 'Fixed MySQL 8.4 image is unavailable; refusing implicit pull'
    }
    $digests = Require-Docker @('image', 'inspect', $mysqlImage, '--format', '{{json .RepoDigests}}') `
        'Fixed MySQL 8.4 digest could not be verified'
    if ($digests -notmatch [regex]::Escape($mysqlImage)) {
        throw 'Fixed MySQL 8.4 digest could not be verified'
    }

    $null = Require-Docker @('network', 'create', '--driver', 'bridge', $network) `
        'Unable to create the isolated Gateway MySQL network'
    $networkCreated = $true
    $containerId = Require-Docker @(
        'run', '--pull=never', '--detach', '--platform', 'linux/amd64', '--name', $container,
        '--network', $network, '--env', "MYSQL_ROOT_PASSWORD=$rootPassword",
        '--env', "MYSQL_DATABASE=$database", '--env', "MYSQL_USER=$user",
        '--env', "MYSQL_PASSWORD=$userPassword", '--publish', '127.0.0.1::3306', $mysqlImage
    ) 'Unable to start the isolated Gateway MySQL 8.4 container'
    if ([string]::IsNullOrWhiteSpace($containerId)) { throw 'MySQL container did not return an ID' }
    $containerCreated = $true

    $portOutput = Require-Docker @('port', $container, '3306/tcp') `
        'Unable to resolve the isolated Gateway MySQL loopback port'
    if ($portOutput -notmatch '127\.0\.0\.1:(\d+)') {
        throw 'Isolated MySQL container did not publish a loopback port'
    }
    $port = $Matches[1]
    $ready = $false
    for ($attempt = 0; $attempt -lt 45; $attempt++) {
        $ping = Invoke-Docker @(
            'exec', $container, 'mysqladmin', 'ping', '-h127.0.0.1', '-uroot',
            "-p$rootPassword", '--silent'
        )
        if ($ping.ExitCode -eq 0) {
            $ready = $true
            break
        }
        Start-Sleep -Seconds 2
    }
    if (-not $ready) { throw 'Isolated Gateway MySQL 8.4 did not become ready within 90 seconds' }

    $env:GATEWAY_RUNTIME_DATABASE_URL = "mysql+pymysql://$user`:$userPassword@127.0.0.1`:$port/$database`?charset=utf8mb4"
    $env:RUN_GATEWAY_MYSQL_RUNTIME_TESTS = '1'
    $env:PYTHONPATH = Join-Path $repo 'gateway'
    Push-Location $repo
    try {
        & python -m pytest -q `
            gateway/tests/test_migrations.py::test_gateway_migration_upgrade_downgrade_and_reupgrade_on_mysql84
        if ($LASTEXITCODE -ne 0) { throw 'FE-012-09 Gateway MySQL migration gate failed' }
        & python -m pytest -q `
            gateway/tests/test_extension_contract.py::test_mysql_store_lock_conflict_is_retryable_then_exactly_once
        if ($LASTEXITCODE -ne 0) { throw 'FE-012-09 Gateway MySQL lock gate failed' }
    }
    finally { Pop-Location }

    $gatePassed = $true
}
finally {
    if ($containerCreated) {
        $containerCleanup = Invoke-Docker @('rm', '--force', $container)
        if ($containerCleanup.ExitCode -ne 0) {
            $cleanupFailures += 'container removal'
            Write-Output 'CLEANUP container=FAIL'
        }
        else {
            Write-Output 'CLEANUP container=PASS'
        }
    }
    if ($networkCreated) {
        $networkCleanup = Invoke-Docker @('network', 'rm', $network)
        if ($networkCleanup.ExitCode -ne 0) {
            $cleanupFailures += 'network removal'
            Write-Output 'CLEANUP network=FAIL'
        }
        else {
            Write-Output 'CLEANUP network=PASS'
        }
    }
    if ($null -eq $oldGatewayDatabaseUrl) { Remove-Item Env:GATEWAY_RUNTIME_DATABASE_URL -ErrorAction SilentlyContinue }
    else { $env:GATEWAY_RUNTIME_DATABASE_URL = $oldGatewayDatabaseUrl }
    if ($null -eq $oldRunGateway) { Remove-Item Env:RUN_GATEWAY_MYSQL_RUNTIME_TESTS -ErrorAction SilentlyContinue }
    else { $env:RUN_GATEWAY_MYSQL_RUNTIME_TESTS = $oldRunGateway }
    if ($null -eq $oldPythonPath) { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    else { $env:PYTHONPATH = $oldPythonPath }
    if ($cleanupFailures.Count -gt 0) {
        Write-Output 'RESULT: FAIL'
        throw ('MySQL gate cleanup failed: ' + ($cleanupFailures -join ', '))
    }
    if ($gatePassed) {
        Write-Output 'RESULT: PASS'
        Write-Output "MYSQL_IMAGE=$mysqlImage"
        Write-Output 'MYSQL_PLATFORM=linux/amd64'
        Write-Output 'CHECK: Gateway MySQL 8.4 advisory-lock conflict, exact replay, and migration gates'
    }
    else {
        Write-Output 'RESULT: FAIL'
    }
}
