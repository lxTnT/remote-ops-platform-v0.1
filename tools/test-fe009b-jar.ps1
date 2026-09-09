[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$legacyR2SourceCommit = '1c7833258a9f8a0c96380de3b0ccf28e18a87c6e'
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
        $output = @(& $gitBash -lc $Command 2>&1)
        $actualExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorAction
    }
    if ($actualExitCode -ne $ExpectedExitCode) {
        $diagnostic = ($output -join [Environment]::NewLine)
        throw "FE-009B JAR behavior failed: $Label (exit $actualExitCode, expected $ExpectedExitCode)`nCOMMAND: $Command`n$diagnostic"
    }
}

function Assert-BashPass([string]$Command, [string]$Label) {
    Invoke-Bash $Command 0 $Label
}

function Assert-BashFail([string]$Command, [string]$Label) {
    Invoke-Bash $Command 1 $Label
}

function New-TestPackage(
    [string]$Root,
    [string]$Version,
    [string]$Payload,
    [bool]$IncludeBinder = $true,
    [string]$SourceCommit = ''
) {
    $packageRoot = Join-Path $Root $Version
    $scriptRoot = Join-Path $packageRoot 'deploy/p2-003/scripts'
    $extensionsRoot = Join-Path $packageRoot 'extensions'
    New-Item -ItemType Directory -Force -Path $scriptRoot, $extensionsRoot | Out-Null
    if ($IncludeBinder) {
        foreach ($script in @('bind-extension-jar.sh', 'validate-extension-jar.sh')) {
            Copy-Item -LiteralPath (Join-Path $repo "deploy/p2-003/scripts/$script") `
                -Destination (Join-Path $scriptRoot $script) -Force
        }
    } else {
        $deployMock = @'
#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PACKAGE_ROOT="$(realpath -e "$ROOT_DIR/../..")"
EXPECTED_JAR="$PACKAGE_ROOT/extensions/remote-ops-guacamole.jar"
configured_jar="$(awk -F= '$1 == "GUACAMOLE_EXTENSION_JAR_HOST_PATH" { print substr($0, index($0, "=") + 1) }' "$ROOT_DIR/.env")"
[[ "$configured_jar" == "$EXPECTED_JAR" ]] || exit 1

case "${1:-}" in
  deploy)
    printf '%s\n' 'bind-verified' 'deploy' >> "$FE009B_ROLLBACK_TEST_LOG"
    ;;
  status|validate)
    printf '%s\n' "$1" >> "$FE009B_ROLLBACK_TEST_LOG"
    ;;
  *)
    exit 2
    ;;
esac
'@
        [IO.File]::WriteAllText(
            (Join-Path $scriptRoot 'ubuntu-deploy.sh'),
            $deployMock,
            [Text.Encoding]::ASCII
        )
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
    $envText = "GUACAMOLE_EXTENSION_JAR_HOST_PATH=../../extensions/remote-ops-guacamole.jar`n" +
        "GUACAMOLE_EXTENSION_JAR_SHA256=$jarSha`n"
    $envPath = Join-Path $scriptRoot '..\.env'
    [IO.File]::WriteAllText($envPath, $envText, [Text.Encoding]::ASCII)
    if (-not [string]::IsNullOrWhiteSpace($SourceCommit)) {
        [IO.File]::WriteAllText(
            (Join-Path $packageRoot 'SOURCE-COMMIT.txt'),
            "$SourceCommit`n",
            [Text.Encoding]::ASCII
        )
    }
    $sidecarPath = Join-Path $extensionsRoot 'remote-ops-guacamole.jar.sha256'
    $sidecarSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $sidecarPath).Hash.ToLowerInvariant()
    $manifestRows = @(
        "$jarSha  extensions/remote-ops-guacamole.jar",
        "$sidecarSha  extensions/remote-ops-guacamole.jar.sha256"
    )
    foreach ($script in @('bind-extension-jar.sh', 'validate-extension-jar.sh', 'ubuntu-deploy.sh')) {
        $scriptPath = Join-Path $scriptRoot $script
        if (Test-Path -LiteralPath $scriptPath -PathType Leaf) {
            $scriptSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $scriptPath).Hash.ToLowerInvariant()
            $manifestRows += "$scriptSha  deploy/p2-003/scripts/$script"
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($SourceCommit)) {
        $sourceCommitSha = (Get-FileHash -Algorithm SHA256 -LiteralPath (Join-Path $packageRoot 'SOURCE-COMMIT.txt')).Hash.ToLowerInvariant()
        $manifestRows += "$sourceCommitSha  SOURCE-COMMIT.txt"
    }
    [IO.File]::WriteAllLines(
        (Join-Path $packageRoot 'MANIFEST-SHA256.txt'),
        ($manifestRows | Sort-Object),
        [Text.Encoding]::ASCII
    )
    return [pscustomobject]@{
        Version = $Version
        PackageRoot = $packageRoot
        DeployRoot = Join-Path $packageRoot 'deploy/p2-003'
        JarPath = $jarPath
        JarBytes = $jarBytes
        EnvPath = $envPath
        OriginalEnv = $envText
        ManifestPath = Join-Path $packageRoot 'MANIFEST-SHA256.txt'
    }
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe009b-jar-' + [guid]::NewGuid().ToString('N'))
$escapeRoot = $null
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

    $r2EnvBeforeDirect = [IO.File]::ReadAllText($r2.EnvPath)
    Assert-BashFail "bash $r3Bind $(Quote-BashPath $r2.PackageRoot)" 'direct arbitrary package argument rejected'
    if ([IO.File]::ReadAllText($r2.EnvPath) -ne $r2EnvBeforeDirect) {
        throw 'FE-009B JAR behavior failed: direct arbitrary package changed target env'
    }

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

    $current = New-TestPackage $tempRoot 'current-r3' 'FE009B current r3 rollback fixture'
    Copy-Item -LiteralPath (Join-Path $repo 'deploy/p2-003/scripts/rollback.sh') `
        -Destination (Join-Path $current.DeployRoot 'scripts/rollback.sh') -Force
    $currentRollback = Quote-BashPath (Join-Path $current.DeployRoot 'scripts/rollback.sh')
    $legacy = New-TestPackage $tempRoot 'legacy-r2' 'FE009A legacy r2 package fixture' $false $legacyR2SourceCommit
    $legacyManifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $legacy.ManifestPath).Hash.ToLowerInvariant()
    $legacyEnvBeforeDirect = [IO.File]::ReadAllText($legacy.EnvPath)
    Assert-BashPass "bash $r3Bind --legacy-r2 $(Quote-BashPath $legacy.PackageRoot)" 'approved legacy r2 direct bind'
    if ([IO.File]::ReadAllText($legacy.EnvPath) -eq $legacyEnvBeforeDirect) {
        throw 'FE-009B JAR behavior failed: approved legacy r2 direct bind did not update env'
    }

    $wrongLegacy = New-TestPackage $tempRoot 'wrong-r2' 'FE009A wrong source commit fixture' $false ('0' * 40)
    $wrongLegacyEnvBefore = [IO.File]::ReadAllText($wrongLegacy.EnvPath)
    Assert-BashFail "bash $r3Bind --legacy-r2 $(Quote-BashPath $wrongLegacy.PackageRoot)" 'wrong legacy source commit rejected'
    if ([IO.File]::ReadAllText($wrongLegacy.EnvPath) -ne $wrongLegacyEnvBefore) {
        throw 'FE-009B JAR behavior failed: wrong source rejection changed target env'
    }

    $fakeBinRoot = Join-Path $tempRoot 'fake-bin'
    New-Item -ItemType Directory -Force -Path $fakeBinRoot | Out-Null
    $fakeDocker = @'
#!/usr/bin/env bash
set -euo pipefail
printf '%s\n' "$*" >> "$FE009B_ROLLBACK_TEST_LOG"
'@
    $fakeDockerPath = Join-Path $fakeBinRoot 'docker'
    [IO.File]::WriteAllText($fakeDockerPath, $fakeDocker, [Text.Encoding]::ASCII)
    Assert-BashPass "chmod +x $(Quote-BashPath $fakeDockerPath)" 'rollback fake docker executable'

    $rollbackLog = Join-Path $tempRoot 'rollback-order.log'
    $previousRollbackLog = $env:FE009B_ROLLBACK_TEST_LOG
    $previousRollbackApproval = $env:PREVIOUS_PACKAGE_APPROVED
    $previousRollbackManifest = $env:PREVIOUS_PACKAGE_MANIFEST_SHA256
    $env:FE009B_ROLLBACK_TEST_LOG = $rollbackLog
    $fakeBinGitPath = '/tmp/' + (Split-Path $tempRoot -Leaf) + '/fake-bin'
    $pathPrefix = "PATH='${fakeBinGitPath}':`$PATH"
    $approvalPrefix = "PREVIOUS_PACKAGE_APPROVED=YES PREVIOUS_PACKAGE_MANIFEST_SHA256=$legacyManifestSha"
    $rollbackCommand = "$pathPrefix $approvalPrefix bash $currentRollback $(Quote-BashPath $legacy.PackageRoot)"
    try {
        $env:PREVIOUS_PACKAGE_APPROVED = 'YES'
        $env:PREVIOUS_PACKAGE_MANIFEST_SHA256 = $legacyManifestSha

        $wrongLegacyManifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $wrongLegacy.ManifestPath).Hash.ToLowerInvariant()
        Remove-Item -LiteralPath $rollbackLog -Force -ErrorAction SilentlyContinue
        $wrongSourceRollbackCommand = "$pathPrefix PREVIOUS_PACKAGE_APPROVED=YES PREVIOUS_PACKAGE_MANIFEST_SHA256=$wrongLegacyManifestSha bash $currentRollback $(Quote-BashPath $wrongLegacy.PackageRoot)"
        Assert-BashFail $wrongSourceRollbackCommand 'rollback wrong legacy source rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: wrong-source rollback reached docker'
        }

        $missingLegacy = New-TestPackage $tempRoot 'missing-source-r2' 'FE009A missing source commit fixture' $false $legacyR2SourceCommit
        $missingLegacyManifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $missingLegacy.ManifestPath).Hash.ToLowerInvariant()
        Remove-Item -LiteralPath (Join-Path $missingLegacy.PackageRoot 'SOURCE-COMMIT.txt') -Force
        Remove-Item -LiteralPath $rollbackLog -Force -ErrorAction SilentlyContinue
        $missingSourceRollbackCommand = "$pathPrefix PREVIOUS_PACKAGE_APPROVED=YES PREVIOUS_PACKAGE_MANIFEST_SHA256=$missingLegacyManifestSha bash $currentRollback $(Quote-BashPath $missingLegacy.PackageRoot)"
        Assert-BashFail $missingSourceRollbackCommand 'rollback missing legacy source rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: missing-source rollback reached docker'
        }

        Assert-BashPass $rollbackCommand 'legacy r2 rollback orchestration'
        $rollbackOrder = [IO.File]::ReadAllLines($rollbackLog)
        if (($rollbackOrder -join '|') -notmatch 'down.*\|bind-verified\|deploy\|status\|validate') {
            throw "FE-009B JAR behavior failed: rollback order was $($rollbackOrder -join '|')"
        }

        Remove-Item -LiteralPath $rollbackLog -Force
        $env:PREVIOUS_PACKAGE_APPROVED = $null
        $unapprovedCommand = "$pathPrefix PREVIOUS_PACKAGE_APPROVED='' PREVIOUS_PACKAGE_MANIFEST_SHA256=$legacyManifestSha bash $currentRollback $(Quote-BashPath $legacy.PackageRoot)"
        Assert-BashFail $unapprovedCommand 'unapproved legacy package rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: unapproved rollback reached docker'
        }

        $env:PREVIOUS_PACKAGE_APPROVED = 'YES'
        Remove-Item -LiteralPath (Join-Path $legacy.PackageRoot 'extensions/remote-ops-guacamole.jar.sha256') -Force
        $incompleteCommand = "$pathPrefix $approvalPrefix bash $currentRollback $(Quote-BashPath $legacy.PackageRoot)"
        Assert-BashFail $incompleteCommand 'incomplete legacy package rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: incomplete rollback reached docker'
        }

        $escapeRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe009b-escape-' + [guid]::NewGuid().ToString('N'))
        New-Item -ItemType Directory -Force -Path $escapeRoot | Out-Null
        $escaped = New-TestPackage $escapeRoot 'outside-r2' 'FE009A escaped package fixture'
        $escapedManifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $escaped.ManifestPath).Hash.ToLowerInvariant()
        Remove-Item -LiteralPath $rollbackLog -Force -ErrorAction SilentlyContinue
        $escapedCommand = "$pathPrefix PREVIOUS_PACKAGE_APPROVED=YES PREVIOUS_PACKAGE_MANIFEST_SHA256=$escapedManifestSha bash $currentRollback $(Quote-BashPath $escaped.PackageRoot)"
        Assert-BashFail $escapedCommand 'rollback package path escape rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: escaped rollback reached docker'
        }

        $fe012SourceCommit = 'e' * 40
        $fe012R5 = New-TestPackage $tempRoot 'fe012-r5' 'FE012 approved r5 rollback fixture' $false $fe012SourceCommit
        $fe012ManifestLf = (([IO.File]::ReadAllLines($fe012R5.ManifestPath) | Sort-Object) -join "`n") + "`n"
        [IO.File]::WriteAllText($fe012R5.ManifestPath, $fe012ManifestLf, [Text.Encoding]::ASCII)
        $fe012R5ManifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $fe012R5.ManifestPath).Hash.ToLowerInvariant()
        $fe012R5Zip = Join-Path $tempRoot 'FE-012-remote-ops-v0.9.0-r5.zip'
        [IO.File]::WriteAllBytes($fe012R5Zip, [Text.Encoding]::ASCII.GetBytes('approved-r5-zip-fixture'))
        $fe012R5ZipSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $fe012R5Zip).Hash.ToLowerInvariant()
        $approvalDirectory = Join-Path $current.PackageRoot 'release'
        New-Item -ItemType Directory -Force -Path $approvalDirectory | Out-Null
        $approvalPath = Join-Path $approvalDirectory 'APPROVED-ROLLBACK.json'
        $approval = [ordered]@{
            schema = 'fe012-approved-rollback-v1'
            result = 'PASS'
            approved_by = 'PROJECT_MANAGER'
            approved_at_utc = '2026-09-09T12:34:56Z'
            file_name = 'FE-012-remote-ops-v0.9.0-r5.zip'
            source_commit = $fe012SourceCommit
            package_sha256 = $fe012R5ZipSha
            manifest_sha256 = $fe012R5ManifestSha
        }
        [IO.File]::WriteAllText($approvalPath, (($approval | ConvertTo-Json -Depth 4) + "`n"), (New-Object Text.UTF8Encoding($false)))
        $approvalSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $approvalPath).Hash.ToLowerInvariant()
        $currentManifestRows = @([IO.File]::ReadAllLines($current.ManifestPath)) + "$approvalSha  release/APPROVED-ROLLBACK.json"
        [IO.File]::WriteAllLines($current.ManifestPath, ($currentManifestRows | Sort-Object), [Text.Encoding]::ASCII)

        Remove-Item -LiteralPath $rollbackLog -Force -ErrorAction SilentlyContinue
        $fe012RollbackCommand = "$pathPrefix PREVIOUS_PACKAGE_ZIP=$(Quote-BashPath $fe012R5Zip) bash $currentRollback $(Quote-BashPath $fe012R5.PackageRoot)"
        Assert-BashPass $fe012RollbackCommand 'approved FE-012 r6 to r5 rollback orchestration'
        $fe012RollbackOrder = [IO.File]::ReadAllLines($rollbackLog)
        if (($fe012RollbackOrder -join '|') -notmatch 'down.*\|bind-verified\|deploy\|status\|validate') {
            throw "FE-009B JAR behavior failed: FE-012 rollback order was $($fe012RollbackOrder -join '|')"
        }

        $fe012DeployScript = Join-Path $fe012R5.DeployRoot 'scripts/ubuntu-deploy.sh'
        $fe012DeployScriptOriginal = [IO.File]::ReadAllBytes($fe012DeployScript)
        [IO.File]::AppendAllText($fe012DeployScript, "# tampered`n", [Text.Encoding]::ASCII)
        Remove-Item -LiteralPath $rollbackLog -Force
        Assert-BashFail $fe012RollbackCommand 'tampered FE-012 r5 extracted package rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: tampered FE-012 r5 extracted package reached docker'
        }
        [IO.File]::WriteAllBytes($fe012DeployScript, $fe012DeployScriptOriginal)

        [IO.File]::WriteAllBytes($fe012R5Zip, [Text.Encoding]::ASCII.GetBytes('tampered-r5-zip-fixture'))
        Remove-Item -LiteralPath $rollbackLog -Force -ErrorAction SilentlyContinue
        Assert-BashFail $fe012RollbackCommand 'tampered FE-012 r5 ZIP rejected before stop'
        if (Test-Path -LiteralPath $rollbackLog) {
            throw 'FE-009B JAR behavior failed: tampered FE-012 r5 ZIP reached docker'
        }
    }
    finally {
        if ($null -eq $previousRollbackLog) { Remove-Item Env:FE009B_ROLLBACK_TEST_LOG -ErrorAction SilentlyContinue } else { $env:FE009B_ROLLBACK_TEST_LOG = $previousRollbackLog }
        if ($null -eq $previousRollbackApproval) { Remove-Item Env:PREVIOUS_PACKAGE_APPROVED -ErrorAction SilentlyContinue } else { $env:PREVIOUS_PACKAGE_APPROVED = $previousRollbackApproval }
        if ($null -eq $previousRollbackManifest) { Remove-Item Env:PREVIOUS_PACKAGE_MANIFEST_SHA256 -ErrorAction SilentlyContinue } else { $env:PREVIOUS_PACKAGE_MANIFEST_SHA256 = $previousRollbackManifest }
    }

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-009B temporary r3->r2->r3 legacy flow plus FE-012 approved r5 rollback identity, order and fail-before-stop negatives'
}
finally {
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force
    }
    if ($null -ne $escapeRoot -and (Test-Path -LiteralPath $escapeRoot)) {
        Remove-Item -LiteralPath $escapeRoot -Recurse -Force
    }
}
