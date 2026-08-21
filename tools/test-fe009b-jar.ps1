[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$gitBash = Join-Path ${env:ProgramFiles} 'Git\bin\bash.exe'
if (-not (Test-Path -LiteralPath $gitBash -PathType Leaf)) {
    throw 'FE-009B JAR behavior test requires Git Bash or Ubuntu bash'
}

function Convert-ToGitPath([string]$Path) {
    return $Path.Replace('\', '/')
}

function Quote-BashPath([string]$Path) {
    $escaped = (Convert-ToGitPath $Path).Replace([string][char]39, "'\''")
    return "'$escaped'"
}

function Invoke-Bash([string]$Command, [int]$ExpectedExitCode, [string]$Label) {
    $previousErrorAction = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $gitBash -lc $Command 1>$null 2>$null
        $actualExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }
    if ($actualExitCode -ne $ExpectedExitCode) {
        throw "FE-009B JAR behavior failed: $Label (exit $actualExitCode, expected $ExpectedExitCode)"
    }
}

function Assert-BashPass([string]$Command, [string]$Label) {
    Invoke-Bash $Command 0 $Label
}

function Assert-BashFail([string]$Command, [string]$Label) {
    Invoke-Bash $Command 1 $Label
}

function New-TestPackage([string]$Root, [string]$Version, [string]$Payload) {
    $packageRoot = Join-Path $Root $Version
    $scriptRoot = Join-Path $packageRoot 'deploy/p2-003/scripts'
    $extensionsRoot = Join-Path $packageRoot 'extensions'
    New-Item -ItemType Directory -Force -Path $scriptRoot, $extensionsRoot | Out-Null
    foreach ($script in @('bind-extension-jar.sh', 'validate-extension-jar.sh')) {
        Copy-Item -LiteralPath (Join-Path $repo "deploy/p2-003/scripts/$script") `
            -Destination (Join-Path $scriptRoot $script) -Force
    }

    $jarPath = Join-Path $extensionsRoot 'remote-ops-guacamole.jar'
    $jarBytes = [Text.Encoding]::UTF8.GetBytes($Payload)
    [IO.File]::WriteAllBytes($jarPath, $jarBytes)
    $jarSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarPath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText(
        (Join-Path $extensionsRoot 'remote-ops-guacamole.jar.sha256'),
        "$jarSha  remote-ops-guacamole.jar`n",
        [Text.Encoding]::ASCII
    )
    [IO.File]::WriteAllText(
        (Join-Path $packageRoot 'MANIFEST-SHA256.txt'),
        "$jarSha  extensions/remote-ops-guacamole.jar`n",
        [Text.Encoding]::ASCII
    )
    $envText = "GUACAMOLE_EXTENSION_JAR_HOST_PATH=../../extensions/remote-ops-guacamole.jar`n" +
        "GUACAMOLE_EXTENSION_JAR_SHA256=$jarSha`n"
    $envPath = Join-Path $scriptRoot '..\.env'
    [IO.File]::WriteAllText($envPath, $envText, [Text.Encoding]::ASCII)
    return [pscustomobject]@{
        Version = $Version
        PackageRoot = $packageRoot
        DeployRoot = Join-Path $packageRoot 'deploy/p2-003'
        JarPath = $jarPath
        JarBytes = $jarBytes
        EnvPath = $envPath
        OriginalEnv = $envText
    }
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe009b-jar-' + [guid]::NewGuid().ToString('N'))
try {
    New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
    $r3 = New-TestPackage $tempRoot 'r3' 'FE009B r3 controlled JAR fixture'
    $r2 = New-TestPackage $tempRoot 'r2' 'FE009B r2 controlled JAR fixture'

    $r3Bind = Quote-BashPath (Join-Path $r3.DeployRoot 'scripts/bind-extension-jar.sh')
    $r3Validate = Quote-BashPath (Join-Path $r3.DeployRoot 'scripts/validate-extension-jar.sh')
    $r2Bind = Quote-BashPath (Join-Path $r2.DeployRoot 'scripts/bind-extension-jar.sh')
    $r2Validate = Quote-BashPath (Join-Path $r2.DeployRoot 'scripts/validate-extension-jar.sh')

    Assert-BashPass "bash $r3Bind" 'r3 bind'
    Assert-BashPass "bash $r3Validate" 'r3 validate after bind'
    Assert-BashPass "bash $r2Bind" 'r2 bind'
    Assert-BashPass "bash $r2Validate" 'r2 validate after bind'
    Assert-BashPass "bash $r3Bind" 'r3 rebind after r2'
    Assert-BashPass "bash $r3Validate" 'r3 validate after r2'

    $r3Env = [IO.File]::ReadAllText($r3.EnvPath)
    if ($r3Env -match 'GUACAMOLE_EXTENSION_JAR_HOST_PATH=\.\./\.\.') {
        throw 'FE-009B JAR behavior failed: bind did not replace relative JAR path'
    }

    [IO.File]::WriteAllText(
        $r3.EnvPath,
        ($r3Env -replace '(?m)^GUACAMOLE_EXTENSION_JAR_HOST_PATH=.*$', 'GUACAMOLE_EXTENSION_JAR_HOST_PATH=/etc/remote-ops/p2-003/extensions/remote-ops-guacamole.jar'),
        [Text.Encoding]::ASCII
    )
    Assert-BashFail "bash $r3Validate" 'shared host JAR path rejected'
    [IO.File]::WriteAllText($r3.EnvPath, $r3.OriginalEnv, [Text.Encoding]::ASCII)
    Assert-BashPass "bash $r3Bind" 'r3 restore after shared path negative'

    $badSha = ('0' * 64)
    [IO.File]::WriteAllText(
        $r3.EnvPath,
        ($r3.OriginalEnv -replace '(?m)^GUACAMOLE_EXTENSION_JAR_SHA256=.*$', "GUACAMOLE_EXTENSION_JAR_SHA256=$badSha"),
        [Text.Encoding]::ASCII
    )
    Assert-BashFail "bash $r3Validate" 'wrong configured JAR SHA rejected'
    [IO.File]::WriteAllText($r3.EnvPath, $r3.OriginalEnv, [Text.Encoding]::ASCII)
    Assert-BashPass "bash $r3Bind" 'r3 restore after SHA negative'

    $outsideJar = Join-Path $tempRoot 'outside.jar'
    [IO.File]::WriteAllBytes($outsideJar, [Text.Encoding]::UTF8.GetBytes('outside controlled JAR fixture'))
    $escapePath = Join-Path $r3.PackageRoot 'escape.jar'
    Invoke-Bash "ln -s $(Quote-BashPath $outsideJar) $(Quote-BashPath $escapePath)" 0 'symlink fixture creation'
    $escapeGitPath = Convert-ToGitPath $escapePath
    [IO.File]::WriteAllText(
        $r3.EnvPath,
        ($r3.OriginalEnv -replace '(?m)^GUACAMOLE_EXTENSION_JAR_HOST_PATH=.*$', "GUACAMOLE_EXTENSION_JAR_HOST_PATH=$escapeGitPath"),
        [Text.Encoding]::ASCII
    )
    Assert-BashFail "bash $r3Validate" 'symlink escape rejected'
    [IO.File]::WriteAllText($r3.EnvPath, $r3.OriginalEnv, [Text.Encoding]::ASCII)
    Assert-BashPass "bash $r3Bind" 'r3 restore after symlink negative'

    [IO.File]::WriteAllBytes($r3.JarPath, [Text.Encoding]::UTF8.GetBytes('tampered JAR fixture'))
    Assert-BashFail "bash $r3Validate" 'tampered JAR rejected'
    [IO.File]::WriteAllBytes($r3.JarPath, $r3.JarBytes)
    Assert-BashPass "bash $r3Validate" 'r3 validate after tamper restore'

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-009B temporary r3->r2->r3 JAR binding, SHA, shared-path and symlink negatives'
}
finally {
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
}
