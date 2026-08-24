[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ZipPath,
    [string]$DockerImage = 'maven:3.9-eclipse-temurin-8'
)

$ErrorActionPreference = 'Stop'
$zip = (Resolve-Path -LiteralPath $ZipPath).Path
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
    throw 'Docker is required for the Linux shell extension validator gate'
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe011-linux-extension-' + [guid]::NewGuid().ToString('N'))
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $tempRoot -Force
    $deployRoot = Join-Path $tempRoot 'deploy/p2-003'
    $jarPath = Join-Path $tempRoot 'extensions/remote-ops-guacamole.jar'
    $validator = Join-Path $deployRoot 'scripts/validate-extension-jar.sh'
    foreach ($path in @($deployRoot, $jarPath, $validator, (Join-Path $tempRoot 'MANIFEST-SHA256.txt'))) {
        if (-not (Test-Path -LiteralPath $path)) { throw "Package entry is missing: $path" }
    }

    $jarSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarPath).Hash.ToLowerInvariant()
    $envText = @(
        'GUACAMOLE_EXTENSION_JAR_HOST_PATH=../../extensions/remote-ops-guacamole.jar',
        "GUACAMOLE_EXTENSION_JAR_SHA256=$jarSha"
    ) -join "`n"
    [IO.File]::WriteAllText((Join-Path $deployRoot '.env'), "$envText`n", $utf8NoBom)

    $mountSource = $tempRoot.Replace([char]92, [char]47)
    & docker run --rm --mount "type=bind,source=$mountSource,target=/workspace" `
        -w /workspace/deploy/p2-003 $DockerImage bash scripts/validate-extension-jar.sh
    if ($LASTEXITCODE -ne 0) { throw 'package validate-extension-jar.sh returned a failure' }

    $sourceCommit = (Get-Content -Raw -LiteralPath (Join-Path $tempRoot 'SOURCE-COMMIT.txt')).Trim()
    Write-Output 'RESULT: PASS'
    Write-Output 'SHELL_SCRIPT_EXECUTED=deploy/p2-003/scripts/validate-extension-jar.sh'
    Write-Output "DOCKER_IMAGE=$DockerImage"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "EXTENSION_JAR_SHA256=$jarSha"
}
catch {
    Write-Error $_
    Write-Output 'RESULT: FAIL'
    exit 1
}
finally {
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
}
