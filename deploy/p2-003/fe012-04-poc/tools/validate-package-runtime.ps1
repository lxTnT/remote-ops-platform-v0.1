[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$PackagePath
)

$ErrorActionPreference = 'Stop'

function Fail([string]$Message) {
    throw $Message
}

function Invoke-NativeChecked {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter(Mandatory = $true)]
        [string]$Label
    )

    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $output = @(& $FilePath @Arguments 2>&1)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($exitCode -ne 0) {
        Fail "$Label failed (exit code $exitCode)"
    }
    return @($output)
}

function Invoke-NativeTextChecked {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments,
        [Parameter(Mandatory = $true)]
        [string]$Label
    )

    $output = @(Invoke-NativeChecked -FilePath $FilePath -Arguments $Arguments -Label $Label)
    return (($output | ForEach-Object { [string]$_ }) -join [Environment]::NewLine).Trim()
}

function Assert-NativeCommand([string]$Name) {
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($null -eq $command) { Fail "required command is missing: $Name" }
    return $command.Source
}

function Get-EnvExample([string]$Path) {
    $values = @{}
    foreach ($line in Get-Content -LiteralPath $Path) {
        if ([string]::IsNullOrWhiteSpace($line) -or $line.StartsWith('#')) { continue }
        $separator = $line.IndexOf('=')
        if ($separator -le 0) { Fail "invalid package .env.example line: $line" }
        $key = $line.Substring(0, $separator)
        $values[$key] = $line.Substring($separator + 1)
    }
    return $values
}

function Write-Utf8Lf([string]$Path, [string]$Text) {
    $lf = [string][char]10
    $Text = $Text.Replace(([string][char]13 + [string][char]10), $lf).Replace([string][char]13, $lf)
    if ($Text.Length -eq 0 -or $Text[$Text.Length - 1] -ne [char]10) { $Text += $lf }
    [IO.File]::WriteAllText($Path, $Text, (New-Object Text.UTF8Encoding($false)))
}

function Set-RuntimeEnv([hashtable]$Example, [string]$Path, [string]$ProjectName, [string]$RuntimeRoot) {
    $pathKeys = @(
        'FE012_04_POC_MYSQL_PASSWORD_FILE',
        'FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE',
        'FE012_04_POC_REDEEM_SECRET_HOST_PATH',
        'FE012_04_POC_ACTIVITY_SECRET_HOST_PATH',
        'FE012_04_POC_REDEEM_CA_HOST_PATH',
        'FE012_04_POC_COMPANION_TLS_KEY_HOST_PATH',
        'FE012_04_POC_GUACAMOLE_TLS_KEY_HOST_PATH',
        'FE012_04_POC_EXTENSION_JAR_HOST_PATH',
        'FE012_04_POC_CATALOG_HOST_PATH',
        'FE012_04_POC_AUDIT_HOST_PATH',
        'FE012_04_POC_TRANSFER_ROOT_HOST_PATH',
        'FE012_04_POC_INPUT_ROOT_HOST_PATH',
        'FE012_04_POC_RDP_HOST_FILE',
        'FE012_04_POC_RDP_USERNAME_FILE',
        'FE012_04_POC_RDP_PASSWORD_FILE',
        'FE012_04_POC_RUNTIME_ROOT_HOST_PATH'
    )
    $lines = New-Object System.Collections.Generic.List[string]
    foreach ($key in $Example.Keys) {
        $value = [string]$Example[$key]
        if ($key -eq 'FE012_04_POC_COMPOSE_PROJECT_NAME') {
            $value = $ProjectName
        }
        elseif ($pathKeys -contains $key) {
            switch ($key) {
                'FE012_04_POC_RUNTIME_ROOT_HOST_PATH' { $value = $RuntimeRoot }
                'FE012_04_POC_TRANSFER_ROOT_HOST_PATH' { $value = Join-Path $RuntimeRoot 'transfer' }
                'FE012_04_POC_INPUT_ROOT_HOST_PATH' { $value = Join-Path $RuntimeRoot 'input' }
                'FE012_04_POC_MYSQL_PASSWORD_FILE' { $value = Join-Path $RuntimeRoot 'secrets/mysql_password' }
                'FE012_04_POC_MYSQL_ROOT_PASSWORD_FILE' { $value = Join-Path $RuntimeRoot 'secrets/mysql_root_password' }
                'FE012_04_POC_REDEEM_SECRET_HOST_PATH' { $value = Join-Path $RuntimeRoot 'secrets/poc_redeem_secret' }
                'FE012_04_POC_ACTIVITY_SECRET_HOST_PATH' { $value = Join-Path $RuntimeRoot 'secrets/poc_activity_secret' }
                'FE012_04_POC_REDEEM_CA_HOST_PATH' { $value = Join-Path $RuntimeRoot 'ca/companion-ca.pem' }
                'FE012_04_POC_COMPANION_TLS_KEY_HOST_PATH' { $value = Join-Path $RuntimeRoot 'ca/companion-key.pem' }
                'FE012_04_POC_GUACAMOLE_TLS_KEY_HOST_PATH' { $value = Join-Path $RuntimeRoot 'ca/guacamole-key.pem' }
                'FE012_04_POC_EXTENSION_JAR_HOST_PATH' { $value = Join-Path $RuntimeRoot 'extension/remote-ops-fe012-04-poc.jar' }
                'FE012_04_POC_CATALOG_HOST_PATH' { $value = Join-Path $RuntimeRoot 'catalog/connection-catalog.properties' }
                'FE012_04_POC_AUDIT_HOST_PATH' { $value = Join-Path $RuntimeRoot 'audit/audit.jsonl' }
                'FE012_04_POC_RDP_HOST_FILE' { $value = Join-Path $RuntimeRoot 'input/rdp_host' }
                'FE012_04_POC_RDP_USERNAME_FILE' { $value = Join-Path $RuntimeRoot 'input/rdp_username' }
                'FE012_04_POC_RDP_PASSWORD_FILE' { $value = Join-Path $RuntimeRoot 'input/rdp_password' }
            }
        }
        [void]$lines.Add("$key=$value")
    }
    Write-Utf8Lf $Path (($lines -join [string][char]10) + [string][char]10)
}

function Assert-NetworkAbsent {
    param(
        [Parameter(Mandatory = $true)]
        [string]$Docker,
        [Parameter(Mandatory = $true)]
        [string]$NetworkName
    )

    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $null = @(& $Docker network inspect $NetworkName 2>&1)
        $networkExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    if ($networkExitCode -eq 0) { Fail "candidate runtime cleanup left residual network: $NetworkName" }
    if ($networkExitCode -ne 1) { Fail "candidate runtime cleanup network check failed: $NetworkName" }
}

function Reduce-DiagnosticStage {
    param(
        [Parameter(Mandatory = $true)]
        [string]$StagePath,
        [Parameter(Mandatory = $true)]
        [string[]]$KeepPaths
    )

    if (-not (Test-Path -LiteralPath $StagePath -PathType Container)) { return }
    $keep = @($KeepPaths | ForEach-Object { [IO.Path]::GetFullPath($_) })
    foreach ($child in @(Get-ChildItem -LiteralPath $StagePath -Force)) {
        if ($keep -notcontains ([IO.Path]::GetFullPath($child.FullName))) {
            Remove-Item -LiteralPath $child.FullName -Recurse -Force
        }
    }
}

$package = (Resolve-Path -LiteralPath $PackagePath).Path
if ([IO.Path]::GetExtension($package) -ne '.zip') { Fail 'candidate package must be a ZIP' }
if ([IO.Path]::GetFileName($package) -notmatch 'POC-NON-DELIVERY-v0\.5\.5-rc1') {
    Fail 'candidate package must be the v0.5.5-rc1 POC-NON-DELIVERY package'
}

$docker = Assert-NativeCommand 'docker'
$python = Assert-NativeCommand 'python'
$stage = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-runtime-gate-' + [guid]::NewGuid().ToString('N'))
$runtimeRoot = Join-Path $stage 'runtime'
$scratch = Join-Path $stage 'gate'
$envPath = Join-Path $stage '.runtime.env'
$composePath = Join-Path $stage 'docker-compose.yml'
$imageArchive = Join-Path $stage 'images\remote-ops-fe012-04-poc-images.tar'
$projectName = 'fe012-04-runtime-gate-' + [guid]::NewGuid().ToString('N')
$composeBase = @('compose', '--project-directory', $stage, '--env-file', $envPath, '--project-name', $projectName, '-f', $composePath)
$networkNames = @(
    'remote-ops-fe012-04-poc-v0-5-5-rc1-guac-backend',
    'remote-ops-fe012-04-poc-v0-5-5-rc1-rdp-egress'
)
$composeStarted = $false
$primaryError = $null
$cleanupError = $null
$cleanupErrors = New-Object System.Collections.Generic.List[string]

New-Item -ItemType Directory -Path $stage -Force | Out-Null
New-Item -ItemType Directory -Path $scratch -Force | Out-Null

try {
    Expand-Archive -LiteralPath $package -DestinationPath $stage -Force
    if (-not (Test-Path -LiteralPath $composePath -PathType Leaf)) { Fail 'candidate Compose file is missing' }
    if (-not (Test-Path -LiteralPath $imageArchive -PathType Leaf)) { Fail 'candidate runtime image archive is missing' }

    $example = Get-EnvExample (Join-Path $stage '.env.example')
    Set-RuntimeEnv $example $envPath $projectName $runtimeRoot
    foreach ($directory in @('catalog', 'secrets', 'ca', 'audit', 'transfer', 'input', 'extension')) {
        New-Item -ItemType Directory -Path (Join-Path $runtimeRoot $directory) -Force | Out-Null
    }
    foreach ($secret in @('mysql_password', 'mysql_root_password', 'poc_redeem_secret', 'poc_activity_secret')) {
        Write-Utf8Lf (Join-Path $runtimeRoot "secrets/$secret") (('a' * 64) + [string][char]10)
    }
    foreach ($file in @(
        'ca/companion-ca.pem', 'ca/companion-key.pem', 'ca/guacamole-key.pem',
        'extension/remote-ops-fe012-04-poc.jar', 'catalog/connection-catalog.properties',
        'audit/audit.jsonl', 'input/rdp_host', 'input/rdp_username', 'input/rdp_password'
    )) {
        if ($file -like 'input/*') {
            Write-Utf8Lf (Join-Path $runtimeRoot $file) 'runtime-gate-placeholder'
        }
        else {
            [IO.File]::WriteAllBytes((Join-Path $runtimeRoot $file), [byte[]]@())
        }
    }

    # These probes are the real `docker info` and `docker compose version`
    # commands; a missing daemon or plugin is a hard failure for this gate.
    $null = Invoke-NativeChecked -FilePath $docker -Arguments @('info') -Label 'Docker daemon probe'
    $null = Invoke-NativeChecked -FilePath $docker -Arguments @('compose', 'version') -Label 'Docker Compose probe'

    foreach ($network in $networkNames) {
        $previousErrorActionPreference = $ErrorActionPreference
        try {
            $ErrorActionPreference = 'Continue'
            $networkOutput = @(& $docker network inspect $network 2>&1)
            $networkExitCode = $LASTEXITCODE
        }
        finally {
            $ErrorActionPreference = $previousErrorActionPreference
        }
        if ($networkExitCode -eq 0) { Fail "runtime gate network already exists: $network" }
        if ($networkExitCode -ne 1) { Fail "runtime gate network probe failed: $network" }
    }

    # The runtime gate intentionally executes the real `docker load` command
    # against the image archive extracted from this candidate ZIP.
    $null = Invoke-NativeChecked -FilePath $docker -Arguments @('load', '--input', $imageArchive) -Label 'candidate image archive load'

    # Only the guacd service is started; the explicit `docker compose up
    # --no-deps guacd` boundary prevents unrelated services from masking this gate.
    $composeStarted = $true
    $null = Invoke-NativeChecked -FilePath $docker -Arguments ($composeBase + @('up', '-d', '--no-deps', 'guacd')) -Label 'candidate guacd startup'
    $guacdId = Invoke-NativeTextChecked -FilePath $docker -Arguments ($composeBase + @('ps', '-q', 'guacd')) -Label 'candidate guacd lookup'
    if ($guacdId -notmatch '^[0-9a-f]{64}$') { Fail 'candidate guacd container ID is not exact' }

    $inspectPath = Join-Path $scratch 'guacd.inspect.json'
    $inspectOutput = @(Invoke-NativeChecked -FilePath $docker -Arguments @('inspect', $guacdId) -Label 'candidate guacd docker inspect')
    Write-Utf8Lf $inspectPath (($inspectOutput | ForEach-Object { [string]$_ }) -join [Environment]::NewLine)
    $transferSource = (Get-Item -LiteralPath (Join-Path $runtimeRoot 'transfer')).FullName
    $null = Invoke-NativeChecked -FilePath $python -Arguments @(
        '-B', (Join-Path $stage 'tools\validate_guacd_mounts.py'),
        '--inspect', $inspectPath,
        '--transfer-source', $transferSource,
        '--expected-network', $networkNames[0],
        '--expected-network', $networkNames[1]
    ) -Label 'candidate guacd runtime contract'

    # Docker inspect confirms the mount shape, but it cannot prove that the
    # image's uid 1000 can write the two tmpfs surfaces that FreeRDP uses.
    # Execute the probe inside the candidate container, create and remove each
    # marker immediately; no path or container detail is emitted by this gate.
$guacdWriteProbe = @'
set -eu
for path in /tmp /home/guacd; do
    mode="$(stat -c '%a' "$path")"
    [ "$mode" = "1777" ]
    probe="$path/.remoteops-fe01204-tmpfs-probe"
    (umask 077; : > "$probe")
    rm -f "$probe"
done
'@
    # Windows PowerShell 5.1 cannot safely serialize this multiline shell
    # program as one native `docker compose exec ... sh -c` argument. Stage an
    # explicitly UTF-8/LF script in the exact candidate container instead;
    # the actual checks still execute as uid/gid 1000.
    $guacdWriteProbePath = Join-Path $scratch 'guacd-write-probe.sh'
    $guacdWriteProbeContainerPath = '/tmp/.remoteops-fe01204-write-probe.sh'
    Write-Utf8Lf $guacdWriteProbePath $guacdWriteProbe
    $null = Invoke-NativeChecked -FilePath $docker -Arguments ($composeBase + @(
        'cp', $guacdWriteProbePath, "guacd:$guacdWriteProbeContainerPath"
    )) -Label 'candidate guacd tmpfs write probe staging'
    $null = Invoke-NativeChecked -FilePath $docker -Arguments ($composeBase + @(
        'exec', '-T', '--user', '1000:1000', 'guacd', '/bin/sh', $guacdWriteProbeContainerPath
    )) -Label 'candidate guacd uid1000 tmpfs write probe'
}
catch {
    $primaryError = $_.Exception.Message
}
finally {
    $cleanupErrors.Clear()
    if ($composeStarted) {
        try {
            $null = Invoke-NativeChecked -FilePath $docker -Arguments ($composeBase + @('down', '--remove-orphans')) -Label 'candidate runtime cleanup'
        }
        catch {
            [void]$cleanupErrors.Add("down: $($_.Exception.Message)")
        }
    }

    try {
        $remainingContainers = Invoke-NativeTextChecked -FilePath $docker -Arguments @('ps', '-aq', '--filter', "label=com.docker.compose.project=$projectName") -Label 'candidate container residue check'
        if (-not [string]::IsNullOrEmpty($remainingContainers)) {
            [void]$cleanupErrors.Add('containers: candidate runtime cleanup left residual containers')
        }
    }
    catch {
        [void]$cleanupErrors.Add("containers: $($_.Exception.Message)")
    }

    foreach ($network in $networkNames) {
        try {
            Assert-NetworkAbsent -Docker $docker -NetworkName $network
        }
        catch {
            [void]$cleanupErrors.Add("network ${network}: $($_.Exception.Message)")
        }
    }

    if ($cleanupErrors.Count -eq 0) {
        try {
            if (Test-Path -LiteralPath $stage) {
                Remove-Item -LiteralPath $stage -Recurse -Force
            }
        }
        catch {
            [void]$cleanupErrors.Add("stage removal: $($_.Exception.Message)")
        }
    }

    if ($cleanupErrors.Count -gt 0) {
        try {
            # Keep only the Compose/env contract and inspect scratch needed to
            # diagnose cleanup; generated runtime data and image archives are removed.
            Reduce-DiagnosticStage -StagePath $stage -KeepPaths @($composePath, $envPath, $scratch)
        }
        catch {
            [void]$cleanupErrors.Add("diagnostic stage reduction: $($_.Exception.Message)")
        }
        $cleanupError = ($cleanupErrors.ToArray() -join '; ')
        # The stage contains only the candidate and non-sensitive placeholders;
        # retaining it makes cleanup failures diagnosable without printing data.
        Write-Output "RUNTIME_GATE_DIAGNOSTIC_STAGE=$stage"
    }
}

if ($null -ne $cleanupError -and $null -ne $primaryError) {
    Fail "candidate ZIP runtime gate failed: $primaryError; cleanup failed: $cleanupError"
}
if ($null -ne $cleanupError) { Fail "candidate runtime cleanup failed: $cleanupError" }
if ($null -ne $primaryError) { Fail "candidate ZIP runtime gate failed: $primaryError" }
Write-Output 'PACKAGE_RUNTIME_GATE=PASS'
Write-Output 'REASON: candidate ZIP image archive started only guacd and real Docker inspect matched the exact mounts, hardening and network contract; cleanup left no project resources'
