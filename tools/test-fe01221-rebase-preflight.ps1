[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $repo 'tools/build-p2-003-offline-images.ps1'
$tokens = $null
$parseErrors = $null
$builderAst = [Management.Automation.Language.Parser]::ParseFile($builder, [ref]$tokens, [ref]$parseErrors)
if ($parseErrors.Count -ne 0) { throw 'offline image builder does not parse before FE-012-21 function tests' }

foreach ($functionName in @(
        'Normalize-ContainerScript',
        'Write-SourceManifest',
        'New-RebasedImageFromContainer',
        'Assert-RebasedImage'
    )) {
    $matches = @($builderAst.FindAll({
                param($node)
                $node -is [Management.Automation.Language.FunctionDefinitionAst] -and
                $node.Name -eq $functionName
            }, $true))
    if ($matches.Count -ne 1) { throw "expected exactly one real builder function: $functionName" }
    . ([scriptblock]::Create($matches[0].Extent.Text))
}

function Require([bool]$Condition, [string]$Message) {
    if (-not $Condition) { throw $Message }
}

function Require-Text([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw $Message }
}

$script:SourceCommit = 'a' * 40
$script:runCalls = [System.Collections.ArrayList]::new()
$script:cleanupCalls = [System.Collections.ArrayList]::new()
$script:commitCount = 0
$script:failAt = ''

function Run([string]$File, [string[]]$Arguments) {
    $copy = @($Arguments)
    [void]$script:runCalls.Add([pscustomobject]@{ File = $File; Arguments = $copy })
    if ($copy.Count -gt 0 -and $copy[0] -eq 'create') { return ('f' * 64) }
    if ($script:failAt -eq 'preflight-copy' -and $copy.Count -ge 3 -and
        $copy[0] -eq 'cp' -and $copy[1] -like '*fe012-21-contract-preflight.sh') {
        throw 'synthetic preflight copy failure'
    }
    if ($script:failAt -eq 'install' -and $copy.Count -ge 5 -and
        $copy[0] -eq 'exec' -and $copy[3] -eq '-ceu' -and
        [string]$copy[4] -match "cp '/tmp/remote-ops-rebase/fe012-21-contract-preflight\.sh'") {
        throw 'synthetic container install failure'
    }
    if ($script:failAt -eq 'verify' -and $copy.Count -ge 5 -and
        $copy[0] -eq 'exec' -and $copy[3] -eq '-ceu' -and
        [string]$copy[4] -match 'verify-offline-rebase\.py') {
        throw 'synthetic in-container verifier failure'
    }
    if ($copy.Count -gt 0 -and $copy[0] -eq 'commit') { $script:commitCount++ }
}

function docker {
    [void]$script:cleanupCalls.Add([string[]]$args)
    $global:LASTEXITCODE = 0
}

function Assert-CommittedConfig {
}

function New-P2DockerJsonArrayChange([string]$Instruction, [string[]]$Values) {
    return 'ENTRYPOINT ["' + ($Values -join '","') + '"]'
}

function Get-ImageInspect([string]$Image) {
    $labels = [pscustomobject]@{
        'org.opencontainers.image.revision' = $script:SourceCommit
        'com.remoteops.build.mode' = 'offline-rebase'
        'com.remoteops.build.baseline.image-id' = ('sha256:' + ('0' * 64))
        'com.remoteops.build.baseline.revision' = ('b' * 40)
        'com.remoteops.build.baseline.reference' = 'synthetic-baseline'
    }
    return [pscustomobject]@{
        Id = 'sha256:' + ('1' * 64)
        Architecture = 'amd64'
        Os = 'linux'
        Config = [pscustomobject]@{ Labels = $labels }
    }
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe01221-rebase-preflight-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
try {
    $context = Join-Path $tempRoot 'frozen-context'
    $generated = Join-Path $context '.offline-rebase'
    $preflight = Join-Path $context 'deploy/p2-003/scripts/fe012-21-contract-preflight.sh'
    New-Item -ItemType Directory -Force -Path $generated, (Split-Path -Parent $preflight) | Out-Null
    [IO.File]::WriteAllText($preflight, "#!/bin/sh`nset -eu`n")
    $expectedHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $preflight).Hash.ToLowerInvariant()

    foreach ($component in @('backend', 'gateway')) {
        $componentRoot = Join-Path $context $component
        New-Item -ItemType Directory -Force -Path (Join-Path $componentRoot 'app'), (Join-Path $componentRoot 'alembic') | Out-Null
        [IO.File]::WriteAllText((Join-Path $componentRoot 'pyproject.toml'), "[project]`nname='$component'`n")
        [IO.File]::WriteAllText((Join-Path $componentRoot 'alembic.ini'), "[alembic]`n")
        [IO.File]::WriteAllText((Join-Path $componentRoot 'app/__init__.py'), "")
        [IO.File]::WriteAllText((Join-Path $componentRoot 'alembic/env.py'), "")
    }
    $appEntrypoint = 'deploy/p2-003/scripts/app-entrypoint.sh'
    $gatewayEntrypoint = 'deploy/p2-003/scripts/gateway-entrypoint.sh'
    [IO.File]::WriteAllText((Join-Path $context $appEntrypoint), "#!/bin/sh`n")
    [IO.File]::WriteAllText((Join-Path $context $gatewayEntrypoint), "#!/bin/sh`n")
    [IO.File]::WriteAllText((Join-Path $context 'deploy/p2-003/scripts/runtime-env.sh'), "#!/bin/sh`n")

    $manifests = @{}
    foreach ($component in @('backend', 'gateway')) {
        $manifestName = "$component-source-manifest.json"
        $manifestPath = Join-Path $generated $manifestName
        $entrypointSource = if ($component -eq 'backend') { $appEntrypoint } else { $gatewayEntrypoint }
        if ($component -eq 'backend') {
            Write-SourceManifest $context $component $entrypointSource $manifestPath 'deploy/p2-003/scripts/runtime-env.sh'
        }
        else {
            Write-SourceManifest $context $component $entrypointSource $manifestPath
        }
        $manifest = Get-Content -Raw -LiteralPath $manifestPath | ConvertFrom-Json
        Require ($manifest.fe01221_preflight_sha256 -ceq $expectedHash) "$component source manifest is not bound to the frozen FE-012-21 script"
        Require ($manifest.fe01221_preflight_sha256 -cmatch '^[0-9a-f]{64}$') "$component source manifest has a malformed FE-012-21 digest"
        $manifests[$component] = $manifestName
    }
    Write-Output 'CHECK: api-and-gateway-source-manifests-bind-frozen-preflight=PASS'

    $savedPreflight = "$preflight.saved"
    Move-Item -LiteralPath $preflight -Destination $savedPreflight
    $missingManifestRejected = $false
    try {
        Write-SourceManifest $context 'backend' $appEntrypoint (Join-Path $generated 'missing-source-manifest.json') 'deploy/p2-003/scripts/runtime-env.sh'
    }
    catch { $missingManifestRejected = $true }
    finally { Move-Item -LiteralPath $savedPreflight -Destination $preflight }
    Require $missingManifestRejected 'source manifest accepted a context without the FE-012-21 script'

    $baseline = [ordered]@{
        reference = 'synthetic-baseline'
        id = 'sha256:' + ('0' * 64)
        original_revision = 'b' * 40
    }
    foreach ($component in @('backend', 'gateway')) {
        $wheelName = if ($component -eq 'backend') { 'remote_ops_platform_backend-1.whl' } else { 'remote_ops_guacamole_gateway-1.whl' }
        [IO.File]::WriteAllText((Join-Path $generated $wheelName), 'synthetic wheel')
        $entrypointSource = if ($component -eq 'backend') { $appEntrypoint } else { $gatewayEntrypoint }
        $entrypointTarget = if ($component -eq 'backend') { '/usr/local/bin/remote-ops-app-entrypoint' } else { '/usr/local/bin/remote-ops-gateway-entrypoint' }
        $distribution = if ($component -eq 'backend') { 'remote-ops-platform-backend' } else { 'remote-ops-guacamole-gateway' }
        $manifestName = [string]$manifests[$component]
        $runtimeSource = if ($component -eq 'backend') { 'deploy/p2-003/scripts/runtime-env.sh' } else { '' }
        $runtimeTarget = if ($component -eq 'backend') { '/usr/local/bin/remote-ops-runtime-env' } else { '' }

        $script:runCalls.Clear()
        $script:cleanupCalls.Clear()
        $script:commitCount = 0
        New-RebasedImageFromContainer -StageTarget "$component-stage:local" -Baseline $baseline -ContextRoot $context `
            -Component $component -WheelPattern $wheelName -EntrypointSource $entrypointSource -EntrypointTarget $entrypointTarget `
            -Distribution $distribution -SourceManifest $manifestName -TransactionId 'synthetic' `
            -RuntimeEnvSource $runtimeSource -RuntimeEnvTarget $runtimeTarget

        $preflightCopy = @($script:runCalls | Where-Object {
                $_.Arguments.Count -ge 3 -and $_.Arguments[0] -eq 'cp' -and
                $_.Arguments[1] -eq $preflight
            })
        Require ($preflightCopy.Count -eq 1) "$component image did not copy the frozen FE-012-21 script into its owned container"
        Require ([string]$preflightCopy[0].Arguments[2] -eq (('f' * 64) + ':/tmp/remote-ops-rebase/fe012-21-contract-preflight.sh')) "$component copy did not target the fixed in-container staging path"
        $installCalls = @($script:runCalls | Where-Object {
                $_.Arguments.Count -ge 5 -and $_.Arguments[0] -eq 'exec' -and $_.Arguments[3] -eq '-ceu' -and
                [string]$_.Arguments[4] -match 'verify-offline-rebase\.py'
            })
        Require ($installCalls.Count -eq 1) "$component image has no real in-container rebase verifier invocation"
        $install = [string]$installCalls[0].Arguments[4]
        Require-Text $install "rm -f '/usr/local/bin/fe012-21-contract-preflight'" "$component install does not unlink an inherited file or symlink before replacement"
        Require-Text $install "cp '/tmp/remote-ops-rebase/fe012-21-contract-preflight.sh' '/usr/local/bin/fe012-21-contract-preflight'" "$component install does not install the frozen script at its fixed path`n$install"
        Require-Text $install "chmod 0555 '/usr/local/bin/fe012-21-contract-preflight'" "$component install does not set mode 0555"
        Require-Text $install "--fe01221-preflight '/usr/local/bin/fe012-21-contract-preflight'" "$component first verifier call is not bound to the installed fixed path"
        Require ($script:commitCount -eq 1) "$component happy path did not reach exactly one staging commit"
        Require ($script:cleanupCalls.Count -eq 1) "$component owned container was not cleaned exactly once"

        $script:runCalls.Clear()
        Assert-RebasedImage -Image "$component-stage:local" -Baseline $baseline -ProjectRoot "/workspace/$component" `
            -Manifest "/usr/local/share/remote-ops/$manifestName" -Entrypoint $entrypointTarget -Distribution $distribution `
            -RuntimeEnv $runtimeTarget
        $secondVerify = @($script:runCalls | Where-Object { $_.Arguments.Count -gt 0 -and $_.Arguments[0] -eq 'run' })
        Require ($secondVerify.Count -eq 1) "$component final image assertion did not run its independent verifier"
        $secondArgs = [string[]]$secondVerify[0].Arguments
        $flagIndex = [Array]::IndexOf($secondArgs, '--fe01221-preflight')
        Require ($flagIndex -ge 0 -and $secondArgs[$flagIndex + 1] -eq '/usr/local/bin/fe012-21-contract-preflight') "$component post-commit verifier is not bound to the installed fixed path"
        Write-Output "CHECK: $component install-and-both-verifier-paths=PASS"
    }

    foreach ($failure in @('preflight-copy', 'install', 'verify')) {
        $script:failAt = $failure
        $script:runCalls.Clear()
        $script:cleanupCalls.Clear()
        $script:commitCount = 0
        $failed = $false
        try {
            New-RebasedImageFromContainer -StageTarget 'failed-stage:local' -Baseline $baseline -ContextRoot $context `
                -Component 'backend' -WheelPattern 'remote_ops_platform_backend-1.whl' -EntrypointSource $appEntrypoint `
                -EntrypointTarget '/usr/local/bin/remote-ops-app-entrypoint' -Distribution 'remote-ops-platform-backend' `
                -SourceManifest ([string]$manifests['backend']) -TransactionId "failure-$failure" `
                -RuntimeEnvSource 'deploy/p2-003/scripts/runtime-env.sh' -RuntimeEnvTarget '/usr/local/bin/remote-ops-runtime-env'
        }
        catch { $failed = $true }
        finally { $script:failAt = '' }
        Require $failed "$failure failure injection did not stop image creation"
        Require ($script:commitCount -eq 0) "$failure failure reached docker commit"
        Require ($script:cleanupCalls.Count -eq 1) "$failure path did not clean its owned temporary container"
        Require (([string[]]$script:cleanupCalls[0] -join ' ') -eq ('container rm -f ' + ('f' * 64))) "$failure path cleanup was not bound to the owned immutable container ID"
    }
    Write-Output 'CHECK: copy-install-verify-failures-clean-container-without-commit=PASS'
    Write-Output 'RESULT: PASS'
}
finally {
    if (Test-Path -LiteralPath $tempRoot) {
        Remove-Item -LiteralPath $tempRoot -Recurse -Force -ErrorAction Stop
    }
}
