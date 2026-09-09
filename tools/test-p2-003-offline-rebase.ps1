[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $repo 'tools/build-p2-003-offline-images.ps1'
$builderText = Get-Content -Raw -LiteralPath $builder
$transactionText = Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/test-p2-003-offline-transaction.ps1')
$rewriterText = Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/rewrite-docker-archive-tag.py')
$verifierText = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy/p2-003/scripts/verify-offline-rebase.py')

function Require-Text([string]$Text, [string]$Needle, [string]$Message) {
    if (-not $Text.Contains($Needle)) { throw $Message }
}

Require-Text $builderText '[switch]$OfflineRebase' 'explicit OfflineRebase switch is missing'
Require-Text $builderText 'New-P2FrozenSourceContext -Repository $repo -SourceCommit $SourceCommit' 'offline context is not sourced from the frozen git archive contract'
Require-Text $builderText "'--network', 'none'" 'offline helper/runtime verification does not disable networking'
Require-Text $builderText 'baseline_original_revision' 'Manifest does not record the baseline revision'
Require-Text $builderText 'baseline_image_id' 'Manifest does not record the baseline image ID'
Require-Text $builderText "'create', '--network', 'none'" 'offline rebase container is not network-isolated'
Require-Text $builderText '$Baseline.id' 'offline rebase does not consume the immutable Image ID directly'
Require-Text $builderText '$containerId = $null' 'offline rebase does not retain the immutable container ID'
Require-Text $builderText '$containerId = $createOutput.Trim()' 'offline rebase does not bind the create result to the container ID'
Require-Text $builderText "'start', `$containerId" 'offline rebase start is not bound to the created container ID'
Require-Text $builderText "'exec', `$containerId" 'offline rebase exec is not bound to the created container ID'
Require-Text $builderText "'container', 'rm', '-f', `$containerId" 'offline rebase cleanup is not bound to the created container ID'
if ($builderText.Contains('docker container rm -f $container')) { throw 'offline rebase cleanup can target a replacement container with the same name' }
Require-Text $builderText 'function Remove-OwnedStageImage' 'offline rebase staging image cleanup helper is missing'
Require-Text $builderText 'expected staging image ID' 'offline rebase staging image cleanup is not bound to an immutable image ID'
Require-Text $builderText 'refusing to remove externally changed staging image tag' 'offline rebase staging image replacement is not fail-closed'
Require-Text $builderText "'commit', '--pause=true'" 'offline rebase does not commit the controlled container filesystem'
Require-Text $builderText 'Assert-CommittedConfig' 'container commit runtime configuration equivalence is not checked'
Require-Text $builderText 'ConvertTo-P2CanonicalJson $expectedEntrypoint' 'entrypoint comparison does not preserve JSON array structure'
Require-Text $builderText 'revision is not a commit in this repository' 'baseline revision Git membership is not checked'
Require-Text $builderText 'Restore-TargetTag' 'target tag rollback contract is missing'
Require-Text $builderText 'Assert-TargetTagAbsent' 'final target tag absence preflight is missing'
Require-Text $builderText 'stable target tag already exists' 'existing stable target tag is not rejected'
Require-Text $builderText 'if ($IncludeFrontend) { $finalTargets += $frontendTarget }' 'Frontend final tag is not covered by the absence preflight'
Require-Text $builderText 'Publish-TargetTag $apiStageTarget $apiTarget $apiNewId $apiPreviousId ([ref]$apiTargetPublished)' 'API final tag is not checked before publication'
Require-Text $builderText 'Publish-TargetTag $gatewayStageTarget $gatewayTarget $gatewayNewId $gatewayPreviousId ([ref]$gatewayTargetPublished)' 'Gateway final tag is not checked before publication'
if ($builderText.IndexOf('foreach ($target in $finalTargets)') -gt $builderText.IndexOf('New-Item -ItemType Directory -Path $stagingOut')) {
    throw 'final target absence preflight occurs after staging creation'
}
Require-Text $transactionText 'Remove-OwnedDockerTag' 'transaction cleanup does not track owned tag removal'
Require-Text $transactionText 'BLOCKED_CODE=DOCKER_IMAGE_RM_FAILED' 'transaction tag cleanup failure is not a blocking result'
Require-Text $transactionText 'function Test-TransactionTempRootSafe' 'transaction temporary-root cleanup lacks ownership and reparse guards'
Require-Text $transactionText 'Remove-OwnedDockerTag $gatewayBaselineAlias $gatewayBaselineId' 'transaction tag cleanup is not bound to the gateway immutable ID'
Require-Text $transactionText 'Remove-OwnedDockerTag $apiBaselineAlias $apiBaselineId' 'transaction tag cleanup is not bound to the API immutable ID'
Require-Text $transactionText 'BLOCKED_CODE=DOCKER_TAG_EXTERNAL_REPLACEMENT' 'transaction tag replacement is not fail-closed'
Require-Text $transactionText 'BLOCKED_CODE=DOCKER_TAG_CLEANUP_VERIFY_FAILED' 'transaction tag cleanup is not verified after removal'
Require-Text $builderText '.stage-' 'transaction-exclusive output staging is missing'
Require-Text $builderText "'offline-rebase'" 'offline build mode is not recorded'
Require-Text $builderText "revision -notmatch '^[0-9a-fA-F]{40}$'" 'baseline revision is not fail-closed'
Require-Text $builderText 'Normalize-ContainerScript $install' 'container rebase script is not normalized to LF before Docker execution'
Require-Text $rewriterText 'remote-ops/(?:api|gateway|frontend)' 'archive tag rewriter does not allow the FE-004 frontend business image'
if ($builderText -match "Run\s+'docker'\s+@\('tag'") { throw 'retagging an old business image is forbidden' }
Require-Text $verifierText 'requirement.specifier' 'pyproject specifier compatibility is not checked'
Require-Text $verifierText 'pip", "check"' 'pip check is not enforced'
Require-Text $verifierText 'current controlled source tree' 'controlled import origin is not enforced'

Import-Module (Join-Path $repo 'tools/P2OfflineImageHelpers.psm1') -Force
$entrypointArray = [object[]]@('/usr/local/bin/remote-ops-entrypoint')
if ((ConvertTo-P2CanonicalJson $entrypointArray) -ne '["/usr/local/bin/remote-ops-entrypoint"]') {
    throw 'single-entry Entrypoint array normalization regressed'
}
if ((ConvertTo-P2CanonicalJson $entrypointArray) -eq (ConvertTo-P2CanonicalJson '/usr/local/bin/remote-ops-entrypoint')) {
    throw 'Entrypoint array normalization was weakened to scalar string comparison'
}
$dockerEntrypointChange = New-P2DockerJsonArrayChange -Instruction ENTRYPOINT -Values @('/usr/local/bin/remote-ops-entrypoint')
$isWindowsHost = $PSVersionTable.PSEdition -eq 'Desktop' -or
    ($null -ne (Get-Variable IsWindows -ErrorAction SilentlyContinue) -and $IsWindows)
$expectedDockerEntrypointChange = if ($isWindowsHost) {
    'ENTRYPOINT [\"/usr/local/bin/remote-ops-entrypoint\"]'
}
else {
    'ENTRYPOINT ["/usr/local/bin/remote-ops-entrypoint"]'
}
if ($dockerEntrypointChange -ne $expectedDockerEntrypointChange) {
    throw 'platform-specific Docker --change JSON quoting regressed'
}

foreach ($dockerfileName in @('Dockerfile.app.offline-rebase', 'Dockerfile.gateway.offline-rebase')) {
    if (Test-Path -LiteralPath (Join-Path $repo "deploy/p2-003/$dockerfileName")) {
        throw "$dockerfileName must not remain as a registry-resolving offline path"
    }
}
Require-Text $builderText 'pip uninstall --yes' 'container rebase does not uninstall the old project distribution'
Require-Text $builderText 'pip install --force-reinstall --no-deps --no-index' 'container rebase does not force an offline wheel reinstall'
Require-Text $verifierText 'console script executable is missing from PATH' 'console script executables are not verified'
Require-Text $builderText 'verify-offline-rebase.py' 'container rebase does not execute the offline verifier'

function Expect-Failure([string[]]$Arguments, [string]$Expected) {
    $oldPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder @Arguments 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $oldPreference
    }
    if ($exitCode -eq 0) { throw "negative case unexpectedly passed: $($Arguments -join ' ')" }
    if (-not $output.Contains($Expected)) { throw "negative case did not fail for the expected reason: $Expected" }
}

Expect-Failure @('-ImageTag', 'p2-003-negative-test', '-OfflineRebase', '-NoPull') 'requires ApiBaselineImage and GatewayBaselineImage'
Expect-Failure @('-ImageTag', 'p2-003-negative-test', '-ApiBaselineImage', 'unused') 'require the explicit OfflineRebase switch'
Expect-Failure @('-ImageTag', 'p2-003-negative-test', '-OfflineRebase', '-ForcePull', '-ApiBaselineImage', 'a', '-GatewayBaselineImage', 'b') 'cannot be combined with ForcePull'

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-offline-negative-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
$fakeDocker = Join-Path $tempRoot 'docker.cmd'
$fakeId = 'a' * 64
$fakeJson = '[{"Id":"sha256:' + $fakeId + '","Architecture":"amd64","Os":"linux","Config":{"Labels":{"org.opencontainers.image.revision":"local-uncommitted"}}}]'
[IO.File]::WriteAllText($fakeDocker, "@echo off`r`necho $fakeJson`r`nexit /b 0`r`n", [Text.Encoding]::ASCII)
$oldPath = $env:PATH
try {
    $env:PATH = "$tempRoot;$oldPath"
    $collisionOutput = Join-Path $tempRoot 'collision-output'
    $collisionArgs = @(
        '-ImageTag', 'p2-003-negative-test',
        '-OutputDirectory', $collisionOutput
    )
    $collisionBefore = ((& docker image inspect 'remote-ops/api:p2-003-negative-test' | ConvertFrom-Json).Id).ToLowerInvariant()
    $collisionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $collisionResult = (& powershell -NoProfile -ExecutionPolicy Bypass -File $builder @collisionArgs 2>&1 | Out-String)
        $collisionExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $collisionPreference }
    if ($collisionExitCode -eq 0 -or -not $collisionResult.Contains('BLOCKED_CODE=DOCKER_TAG_EXTERNAL_REPLACEMENT')) {
        throw 'existing stable target tag was not rejected before build/staging'
    }
    if (Test-Path -LiteralPath $collisionOutput) {
        throw 'existing stable target collision created an output directory'
    }
    $collisionAfter = ((& docker image inspect 'remote-ops/api:p2-003-negative-test' | ConvertFrom-Json).Id).ToLowerInvariant()
    if ($collisionAfter -ne $collisionBefore) { throw 'existing stable target tag changed after collision rejection' }
    Write-Output 'NEGATIVE_EXISTING_STABLE_TAG=PASS'

    function Write-FakeDocker([string]$Json) {
        $script = "@echo off`r`nif /I `"%~1`"==`"image`" if /I `"%~2`"==`"inspect`" (`r`n  if /I `"%~3`"==`"fake-api:baseline`" goto success`r`n  if /I `"%~3`"==`"fake-gateway:baseline`" goto success`r`n  echo Error response from daemon: No such image: %~3 1>&2`r`n  exit /b 1`r`n)`r`n:success`r`necho $Json`r`nexit /b 0`r`n"
        [IO.File]::WriteAllText($fakeDocker, $script, [Text.Encoding]::ASCII)
    }
    Write-FakeDocker $fakeJson
    Expect-Failure @(
        '-ImageTag', 'p2-003-negative-test', '-OfflineRebase', '-NoPull',
        '-ApiBaselineImage', 'fake-api:baseline',
        '-GatewayBaselineImage', 'fake-gateway:baseline',
        '-OutputDirectory', (Join-Path $tempRoot 'output')
    ) 'has no traceable full revision'

    $forgedRevision = 'f' * 40
    $fakeJson = '[{"Id":"sha256:' + $fakeId + '","Architecture":"amd64","Os":"linux","RepoDigests":["fake-api@sha256:' + $fakeId + '"],"Config":{"Labels":{"org.opencontainers.image.revision":"' + $forgedRevision + '"}}}]'
    Write-FakeDocker $fakeJson
    Expect-Failure @(
        '-ImageTag', 'p2-003-negative-test', '-OfflineRebase', '-NoPull',
        '-ApiBaselineImage', 'fake-api:baseline',
        '-GatewayBaselineImage', 'fake-gateway:baseline',
        '-OutputDirectory', (Join-Path $tempRoot 'forged-output')
    ) 'revision is not a commit in this repository'
}
finally {
    $env:PATH = $oldPath
    Remove-Item -LiteralPath $tempRoot -Recurse -Force
}

Write-Output 'RESULT: PASS'
