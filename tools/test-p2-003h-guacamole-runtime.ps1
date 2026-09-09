[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$wrapper = (Resolve-Path (Join-Path $repo 'deploy/p2-003/scripts/guacamole-entrypoint.sh')).Path
$docker = (Get-Command docker.exe -ErrorAction Stop).Source
$image = 'guacamole/guacamole:1.6.0'

& $docker info *> $null
if ($LASTEXITCODE -ne 0) { throw 'Docker daemon is unavailable for the Guacamole runtime regression' }
& $docker image inspect $image *> $null
if ($LASTEXITCODE -ne 0) { throw "Required local image is unavailable: $image" }

$mount = "type=bind,source=$wrapper,target=/run/remote-ops/guacamole-entrypoint.sh,readonly"
$probeOutput = Join-Path ([IO.Path]::GetTempPath()) ("remote-ops-guacamole-probe-" + [guid]::NewGuid().ToString('N') + '.out')
$probeError = Join-Path ([IO.Path]::GetTempPath()) ("remote-ops-guacamole-probe-" + [guid]::NewGuid().ToString('N') + '.err')
$positiveRoot = Join-Path ([IO.Path]::GetTempPath()) ("remote-ops-guacamole-positive-" + [guid]::NewGuid().ToString('N'))
$fakeEntrypoint = Join-Path $positiveRoot 'entrypoint.sh'
$secretNames = @('guac_db_password', 'extension_key', 'gateway_tls_ca', 'guac_connection_catalog')
try {
foreach ($user in @('0:0', '1001:1001')) {
    $arguments = @(
        'run', '--rm', '--user', $user, '--entrypoint', '/bin/bash',
        '--mount', $mount, $image, '/run/remote-ops/guacamole-entrypoint.sh'
    )
    $process = Start-Process -FilePath $docker -ArgumentList $arguments -Wait -PassThru `
        -RedirectStandardOutput $probeOutput -RedirectStandardError $probeError
    if ($process.ExitCode -ne 78) {
        throw "Guacamole wrapper did not fail closed for missing Secret as user $user (exit $($process.ExitCode))"
    }
}

# Positive seam: the controlled wrapper must pass the database password to the
# official child process after dropping privileges.  The probe reports only
# presence/readability markers and never prints a Secret value.
New-Item -ItemType Directory -Path $positiveRoot -Force | Out-Null
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$probeScript = @'
#!/bin/sh
if [ -n "$MYSQL_PASSWORD" ]; then password_present=true; else password_present=false; fi
if [ -r "$MYSQL_PASSWORD_FILE" ]; then file_readable=true; else file_readable=false; fi
printf 'MYSQL_PASSWORD_PRESENT=%s\n' "$password_present"
printf 'MYSQL_PASSWORD_FILE_READABLE=%s\n' "$file_readable"
printf 'CHILD_UID=%s\n' "$(id -u)"
printf 'CHILD_GROUPS=%s\n' "$(id -G)"
exit 0
'@
[IO.File]::WriteAllText(
    $fakeEntrypoint,
    ($probeScript -replace "`r`n", "`n"),
    $utf8NoBom
)
foreach ($secretName in $secretNames) {
    [IO.File]::WriteAllText((Join-Path $positiveRoot $secretName), "probe-$secretName`n", $utf8NoBom)
}
$positiveArguments = @('run', '--rm', '--user', '0:0', '--group-add', '1000', '--env', 'REMOTE_OPS_TRANSFER_GID=1000')
$positiveArguments += @('--mount', $mount)
$positiveArguments += @('--mount', "type=bind,source=$fakeEntrypoint,target=/opt/guacamole/bin/entrypoint.sh,readonly")
foreach ($secretName in $secretNames) {
    $secretPath = (Resolve-Path (Join-Path $positiveRoot $secretName)).Path
    $positiveArguments += @('--mount', "type=bind,source=$secretPath,target=/run/secrets/$secretName,readonly")
}
$positiveArguments += @('--entrypoint', '/bin/bash', $image, '/run/remote-ops/guacamole-entrypoint.sh')
$positive = Start-Process -FilePath $docker -ArgumentList $positiveArguments -Wait -PassThru `
    -RedirectStandardOutput $probeOutput -RedirectStandardError $probeError
if ($positive.ExitCode -ne 0) {
    throw "Guacamole wrapper did not complete the positive environment probe (exit $($positive.ExitCode))"
}
$positiveText = Get-Content -Raw -LiteralPath $probeOutput
if ($positiveText -notmatch 'MYSQL_PASSWORD_PRESENT=true' -or $positiveText -notmatch 'MYSQL_PASSWORD_FILE_READABLE=true') {
    throw 'Guacamole wrapper did not pass readable password environment/file markers to the child process'
}
if ($positiveText -notmatch 'CHILD_UID=1001' -or $positiveText -notmatch 'CHILD_GROUPS=.*\b1000\b') {
    throw 'Guacamole wrapper did not preserve the controlled transfer supplementary group'
}
} finally {
    Remove-Item -LiteralPath $probeOutput -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $probeError -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $positiveRoot -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: guacamole-wrapper-secret-boundary-and-password-environment'
