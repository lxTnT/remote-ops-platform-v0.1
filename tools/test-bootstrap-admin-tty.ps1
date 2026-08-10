[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$p2Deploy = Join-Path $repo 'deploy\p2-003'
$p2Compose = Get-Content -Raw -LiteralPath (Join-Path $p2Deploy 'docker-compose.yml')
$p2Script = Get-Content -Raw -LiteralPath (Join-Path $p2Deploy 'scripts\ubuntu-deploy.sh')
$appRuntimeScript = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy\app-runtime\scripts\ubuntu-deploy.sh')

function Assert-Contains([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw $Message }
}

Assert-Contains $p2Compose 'stdin_open: true' 'P2-003 admin-cli must keep stdin open'
Assert-Contains $p2Compose 'tty: true' 'P2-003 admin-cli must allocate a TTY'
Assert-Contains $p2Compose 'command: ["python", "-m", "app.cli", "bootstrap-admin", "--username", "admin"]' 'P2-003 admin-cli command contract is missing'
Assert-Contains $p2Script '[[ ! -t 0 || ! -t 1 ]]' 'P2-003 bootstrap must check both stdin and stdout TTYs'
Assert-Contains $p2Script '--profile admin run --rm --interactive --tty admin-cli' 'P2-003 bootstrap must explicitly request interactive TTY'
Assert-Contains $appRuntimeScript '[[ ! -t 0 || ! -t 1 ]]' 'app-runtime bootstrap must check both stdin and stdout TTYs'
Assert-Contains $appRuntimeScript 'compose exec --interactive --tty api python -m app.cli bootstrap-admin --username admin' 'app-runtime bootstrap must explicitly request interactive TTY'

foreach ($script in @($p2Script, $appRuntimeScript)) {
    if ($script -match '(?im)(--password|\bPASSWORD\s*=)') {
        throw 'bootstrap host scripts must not accept passwords through command-line or environment arguments'
    }
    $guardIndex = $script.IndexOf('require_interactive_tty')
    $bootstrapIndex = $script.IndexOf('bootstrap-admin)')
    if ($guardIndex -lt 0 -or $bootstrapIndex -lt 0 -or $guardIndex -gt $bootstrapIndex) {
        throw 'bootstrap TTY guard must be defined before the bootstrap dispatch'
    }
}

$gitCommand = (Get-Command git.exe -ErrorAction Stop).Source
$gitRoot = Split-Path (Split-Path $gitCommand -Parent) -Parent
$bash = Join-Path $gitRoot 'bin\bash.exe'
if (-not (Test-Path -LiteralPath $bash)) { throw 'Git Bash is required for bootstrap TTY negative regression' }

$temporary = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-bootstrap-tty-' + [guid]::NewGuid().ToString('N'))
$appTemporary = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-app-bootstrap-tty-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path (Join-Path $temporary 'deploy\p2-003\scripts') -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $appTemporary 'deploy\app-runtime\scripts') -Force | Out-Null
try {
    $temporaryScript = Join-Path $temporary 'deploy\p2-003\scripts\ubuntu-deploy.sh'
    Copy-Item -LiteralPath (Join-Path $p2Deploy 'scripts\ubuntu-deploy.sh') -Destination $temporaryScript
    [IO.File]::WriteAllText((Join-Path $temporary 'deploy\p2-003\.env'), "COMPOSE_PROJECT_NAME=bootstrap-tty-test`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText(
        (Join-Path $temporary 'deploy\p2-003\scripts\ubuntu-preflight.sh'),
        "#!/usr/bin/env bash`necho PREFLIGHT_INVOKED`nexit 0`n",
        [Text.Encoding]::ASCII
    )

    $output = (& $bash $temporaryScript bootstrap-admin 2>&1 | Out-String)
    $exitCode = $LASTEXITCODE
    if ($exitCode -eq 0) { throw 'non-interactive bootstrap unexpectedly passed' }
    if (-not $output.Contains('RESULT: FAIL') -or -not $output.Contains('real interactive TTY')) {
        throw "non-interactive bootstrap did not return the safe TTY reason: $output"
    }
    if ($output.Contains('PREFLIGHT_INVOKED') -or $output.Contains('docker compose')) {
        throw 'non-interactive bootstrap reached preflight or Compose'
    }

    $appTemporaryScript = Join-Path $appTemporary 'deploy\app-runtime\scripts\ubuntu-deploy.sh'
    Copy-Item -LiteralPath (Join-Path $repo 'deploy\app-runtime\scripts\ubuntu-deploy.sh') -Destination $appTemporaryScript
    [IO.File]::WriteAllText((Join-Path $appTemporary '.env'), "MYSQL_PASSWORD=placeholder`nMYSQL_ROOT_PASSWORD=placeholder`nAPI_IMAGE=placeholder`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText(
        (Join-Path $appTemporary 'deploy\app-runtime\scripts\ubuntu-preflight.sh'),
        "#!/usr/bin/env bash`necho PREFLIGHT_INVOKED`nexit 0`n",
        [Text.Encoding]::ASCII
    )
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $appOutput = (& $bash $appTemporaryScript bootstrap-admin 2>&1 | Out-String)
        $appExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($appExitCode -eq 0) { throw 'non-interactive app-runtime bootstrap unexpectedly passed' }
    if (-not $appOutput.Contains('RESULT: FAIL') -or -not $appOutput.Contains('real interactive TTY')) {
        throw "non-interactive app-runtime bootstrap did not return the safe TTY reason: $appOutput"
    }
    if ($appOutput.Contains('PREFLIGHT_INVOKED') -or $appOutput.Contains('docker compose')) {
        throw 'non-interactive app-runtime bootstrap reached preflight or Compose'
    }
}
finally {
    Remove-Item -LiteralPath $temporary -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $appTemporary -Recurse -Force -ErrorAction SilentlyContinue
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: bootstrap-admin interactive TTY static and non-interactive fail-closed regression'
