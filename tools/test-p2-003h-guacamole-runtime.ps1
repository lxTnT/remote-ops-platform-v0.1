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
} finally {
    Remove-Item -LiteralPath $probeOutput -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $probeError -Force -ErrorAction SilentlyContinue
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: guacamole-wrapper-missing-secret-fails-closed-for-root-and-non-root'
