[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [string]$ImageTag = 'p2-003d',
    [string]$SourceCommit,
    [switch]$NoPull,
    [switch]$ForcePull,
    [switch]$OfflineRebase,
    [string]$ApiBaselineImage,
    [string]$GatewayBaselineImage
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = (Resolve-Path (Join-Path $scriptRoot '..')).Path

if ($OfflineRebase) {
    if ($ForcePull) { throw 'OfflineRebase cannot be combined with ForcePull' }
    if ([string]::IsNullOrWhiteSpace($ApiBaselineImage) -or [string]::IsNullOrWhiteSpace($GatewayBaselineImage)) {
        throw 'OfflineRebase requires ApiBaselineImage and GatewayBaselineImage'
    }
    $NoPull = $true
}
elseif (-not [string]::IsNullOrWhiteSpace($ApiBaselineImage) -or -not [string]::IsNullOrWhiteSpace($GatewayBaselineImage)) {
    throw 'baseline image parameters require the explicit OfflineRebase switch'
}

if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $scriptRoot '..\deploy\p2-003\offline-images'
}
$out = [IO.Path]::GetFullPath($OutputDirectory)

if ([string]::IsNullOrWhiteSpace($SourceCommit)) {
    $SourceCommit = (& git -C $repo rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'unable to resolve the current source commit' }
}
if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') {
    throw 'SourceCommit must be a full 40-character commit SHA'
}
& git -C $repo cat-file -e "$SourceCommit`^{commit}"
if ($LASTEXITCODE -ne 0) { throw 'SourceCommit does not identify a commit in this repository' }
$SourceCommit = $SourceCommit.ToLowerInvariant()

function Run([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "command failed: $File $($Arguments -join ' ')" }
}

function Test-ImagePresent([string]$Image) {
    & docker image inspect $Image *> $null
    return ($LASTEXITCODE -eq 0)
}

function Get-ImageInspect([string]$Image) {
    $value = docker image inspect $Image | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or @($value).Count -ne 1) { throw "unable to inspect image: $Image" }
    return @($value)[0]
}

function Resolve-Baseline([string]$Image, [string]$TargetImage) {
    if ($Image -eq $TargetImage) { throw "baseline image must not use the output tag: $Image" }
    if (-not (Test-ImagePresent $Image)) { throw "offline baseline image is not present locally: $Image" }
    $inspect = Get-ImageInspect $Image
    if ([string]$inspect.Architecture -ne 'amd64' -or [string]$inspect.Os -ne 'linux') {
        throw "offline baseline image is not linux/amd64: $Image"
    }
    $revision = [string]$inspect.Config.Labels.'org.opencontainers.image.revision'
    if ($revision -notmatch '^[0-9a-fA-F]{40}$') {
        throw "offline baseline has no traceable full revision: $Image"
    }
    $id = [string]$inspect.Id
    if ($id -notmatch '^sha256:[0-9a-f]{64}$') { throw "offline baseline has no immutable image ID: $Image" }
    return [ordered]@{
        reference = $Image
        id = $id
        original_revision = $revision.ToLowerInvariant()
    }
}

function Write-SourceManifest([string]$ContextRoot, [string]$Component, [string]$Entrypoint, [string]$Destination) {
    $componentRoot = Join-Path $ContextRoot $Component
    $files = [ordered]@{}
    foreach ($relative in @('pyproject.toml', 'alembic.ini')) {
        $path = Join-Path $componentRoot $relative
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "controlled source file is missing: $Component/$relative" }
        $files[$relative] = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
    }
    foreach ($rootName in @('app', 'alembic')) {
        $controlledRoot = Join-Path $componentRoot $rootName
        if (-not (Test-Path -LiteralPath $controlledRoot -PathType Container)) { throw "controlled source tree is missing: $Component/$rootName" }
        foreach ($file in Get-ChildItem -LiteralPath $controlledRoot -Recurse -File | Sort-Object FullName) {
            if ($file.FullName -match '[\\/]__pycache__[\\/]' -or $file.Extension -in @('.pyc', '.pyo')) { continue }
            $relative = $file.FullName.Substring($componentRoot.Length + 1).Replace('\', '/')
            $files[$relative] = (Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash.ToLowerInvariant()
        }
    }
    $entrypointPath = Join-Path $ContextRoot $Entrypoint
    if (-not (Test-Path -LiteralPath $entrypointPath -PathType Leaf)) { throw "entrypoint is missing: $Entrypoint" }
    $payload = [ordered]@{
        source_commit = $SourceCommit
        component = $Component
        files = $files
        entrypoint_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $entrypointPath).Hash.ToLowerInvariant()
    }
    $json = ($payload | ConvertTo-Json -Depth 8).Replace("`r`n", "`n") + "`n"
    [IO.File]::WriteAllText($Destination, $json, (New-Object Text.UTF8Encoding($false)))
}

function New-OfflineRebaseContext([System.Collections.IDictionary]$ApiBaseline, [System.Collections.IDictionary]$GatewayBaseline) {
    $tempRoot = Join-Path ([IO.Path]::GetTempPath()) ("remote-ops-p2-003-rebase-" + [guid]::NewGuid().ToString('N'))
    $contextRoot = Join-Path $tempRoot 'context'
    $wheelRoot = Join-Path $tempRoot 'wheels'
    New-Item -ItemType Directory -Force -Path $contextRoot, $wheelRoot | Out-Null
    $archive = Join-Path $tempRoot 'source.zip'
    Run 'git' @('-C', $repo, 'archive', '--format=zip', "--output=$archive", $SourceCommit)
    Expand-Archive -LiteralPath $archive -DestinationPath $contextRoot
    $generated = Join-Path $contextRoot '.offline-rebase'
    New-Item -ItemType Directory -Force -Path $generated | Out-Null
    Write-SourceManifest $contextRoot 'backend' 'deploy/p2-003/scripts/app-entrypoint.sh' (Join-Path $generated 'backend-source-manifest.json')
    Write-SourceManifest $contextRoot 'gateway' 'deploy/p2-003/scripts/gateway-entrypoint.sh' (Join-Path $generated 'gateway-source-manifest.json')

    $sourceMount = "type=bind,source=$contextRoot,target=/src,readonly"
    $wheelMount = "type=bind,source=$wheelRoot,target=/out"
    Run 'docker' @('run', '--rm', '--network', 'none', '--entrypoint', 'python', '--mount', $sourceMount, '--mount', $wheelMount, $ApiBaseline.id, '/src/tools/build-pure-python-wheel.py', '--project-root', '/src/backend', '--output-directory', '/out') | Out-Null
    Run 'docker' @('run', '--rm', '--network', 'none', '--entrypoint', 'python', '--mount', $sourceMount, '--mount', $wheelMount, $GatewayBaseline.id, '/src/tools/build-pure-python-wheel.py', '--project-root', '/src/gateway', '--output-directory', '/out') | Out-Null
    $backendWheel = @(Get-ChildItem -LiteralPath $wheelRoot -Filter 'remote_ops_platform_backend-*.whl')
    $gatewayWheel = @(Get-ChildItem -LiteralPath $wheelRoot -Filter 'remote_ops_guacamole_gateway-*.whl')
    if ($backendWheel.Count -ne 1 -or $gatewayWheel.Count -ne 1) { throw 'offline wheel generation did not produce exactly one wheel per component' }
    Copy-Item -LiteralPath $backendWheel[0].FullName -Destination (Join-Path $generated $backendWheel[0].Name)
    Copy-Item -LiteralPath $gatewayWheel[0].FullName -Destination (Join-Path $generated $gatewayWheel[0].Name)
    return [ordered]@{ root = $tempRoot; context = $contextRoot }
}

function Assert-RebasedImage([string]$Image, [System.Collections.IDictionary]$Baseline, [string]$ProjectRoot, [string]$Manifest, [string]$Entrypoint, [string]$Distribution) {
    $currentBaseline = Get-ImageInspect $Baseline.reference
    if ([string]$currentBaseline.Id -ne $Baseline.id) {
        throw "offline baseline reference changed during the build: $($Baseline.reference)"
    }
    $inspect = Get-ImageInspect $Image
    if ([string]$inspect.Id -eq $Baseline.id) { throw "offline rebase only retagged the baseline image: $Image" }
    if ([string]$inspect.Architecture -ne 'amd64' -or [string]$inspect.Os -ne 'linux') { throw "rebased image is not linux/amd64: $Image" }
    $labels = $inspect.Config.Labels
    if ([string]$labels.'org.opencontainers.image.revision' -ne $SourceCommit -or
        [string]$labels.'com.remoteops.build.mode' -ne 'offline-rebase' -or
        [string]$labels.'com.remoteops.build.baseline.image-id' -ne $Baseline.id -or
        [string]$labels.'com.remoteops.build.baseline.revision' -ne $Baseline.original_revision) {
        throw "offline rebase provenance labels do not match: $Image"
    }
    Run 'docker' @(
        'run', '--rm', '--network', 'none', '--entrypoint', 'python', $Image,
        '/usr/local/lib/remote-ops/verify-offline-rebase.py',
        '--project-root', $ProjectRoot,
        '--manifest', $Manifest,
        '--entrypoint', $Entrypoint,
        '--distribution', $Distribution
    )
}

New-Item -ItemType Directory -Force -Path $out | Out-Null
$apiTarget = "remote-ops/api:$ImageTag"
$gatewayTarget = "remote-ops/gateway:$ImageTag"
$buildMode = 'online'
$apiBaseline = $null
$gatewayBaseline = $null
$temporary = $null
try {
    if ($OfflineRebase) {
        $buildMode = 'offline-rebase'
        $apiBaseline = Resolve-Baseline $ApiBaselineImage $apiTarget
        $gatewayBaseline = Resolve-Baseline $GatewayBaselineImage $gatewayTarget
        $temporary = New-OfflineRebaseContext $apiBaseline $gatewayBaseline
        Run 'docker' @(
            'buildx', 'build', '--platform', 'linux/amd64', '--network=none', '--pull=false',
            '--file', (Join-Path $temporary.context 'deploy/p2-003/Dockerfile.app.offline-rebase'),
            '--build-arg', "BASELINE_IMAGE=$($apiBaseline.reference)",
            '--build-arg', "SOURCE_COMMIT=$SourceCommit",
            '--build-arg', "BASELINE_IMAGE_ID=$($apiBaseline.id)",
            '--build-arg', "BASELINE_ORIGINAL_REVISION=$($apiBaseline.original_revision)",
            '--tag', $apiTarget, '--load', $temporary.context
        )
        Run 'docker' @(
            'buildx', 'build', '--platform', 'linux/amd64', '--network=none', '--pull=false',
            '--file', (Join-Path $temporary.context 'deploy/p2-003/Dockerfile.gateway.offline-rebase'),
            '--build-arg', "BASELINE_IMAGE=$($gatewayBaseline.reference)",
            '--build-arg', "SOURCE_COMMIT=$SourceCommit",
            '--build-arg', "BASELINE_IMAGE_ID=$($gatewayBaseline.id)",
            '--build-arg', "BASELINE_ORIGINAL_REVISION=$($gatewayBaseline.original_revision)",
            '--tag', $gatewayTarget, '--load', $temporary.context
        )
        Assert-RebasedImage $apiTarget $apiBaseline '/workspace/backend' '/usr/local/share/remote-ops/backend-source-manifest.json' '/usr/local/bin/remote-ops-app-entrypoint' 'remote-ops-platform-backend'
        Assert-RebasedImage $gatewayTarget $gatewayBaseline '/workspace/gateway' '/usr/local/share/remote-ops/gateway-source-manifest.json' '/usr/local/bin/remote-ops-gateway-entrypoint' 'remote-ops-guacamole-gateway'
    }
    else {
        Run 'docker' @('buildx','build','--platform','linux/amd64','--file',(Join-Path $repo 'deploy/p2-003/Dockerfile.app'),'--build-arg',"SOURCE_COMMIT=$SourceCommit",'--tag',$apiTarget,'--load',$repo)
        Run 'docker' @('buildx','build','--platform','linux/amd64','--file',(Join-Path $repo 'deploy/p2-003/Dockerfile.gateway'),'--build-arg',"SOURCE_COMMIT=$SourceCommit",'--tag',$gatewayTarget,'--load',$repo)
    }

    $images = @(
        $apiTarget,
        $gatewayTarget,
        'mysql:8.4',
        'mysql:8.0',
        'guacamole/guacamole:1.6.0',
        'guacamole/guacd:1.6.0'
    )
    foreach ($image in $images) {
        if ($image -notlike 'remote-ops/*' -and ($ForcePull -or -not (Test-ImagePresent $image))) {
            if ($NoPull) { throw "required image is not present locally: $image" }
            Run 'docker' @('pull','--platform','linux/amd64',$image)
        }
        if (-not (Test-ImagePresent $image)) { throw "required image is unavailable after pull: $image" }
        $inspect = Get-ImageInspect $image
        if ([string]$inspect.Architecture -ne 'amd64' -or [string]$inspect.Os -ne 'linux') {
            throw "image is not linux/amd64: $image"
        }
        $safe = $image.Replace('/','_').Replace(':','_')
        Run 'docker' @('save','--output',(Join-Path $out "$safe-linux-amd64.tar"),$image)
    }

    $manifest = @()
    foreach ($image in $images) {
        $inspect = Get-ImageInspect $image
        $repoDigest = @($inspect.RepoDigests) | Select-Object -First 1
        $entryBuildMode = 'official'
        $baselineId = ''
        $baselineRevision = ''
        if ($image -like 'remote-ops/*') {
            $imageSource = [string]$inspect.Config.Labels.'org.opencontainers.image.revision'
            if ($imageSource -ne $SourceCommit) { throw "custom image source label mismatch: $image ($imageSource)" }
            $entryBuildMode = $buildMode
            if ($image -eq $apiTarget -and $null -ne $apiBaseline) {
                $baselineId = $apiBaseline.id
                $baselineRevision = $apiBaseline.original_revision
            }
            if ($image -eq $gatewayTarget -and $null -ne $gatewayBaseline) {
                $baselineId = $gatewayBaseline.id
                $baselineRevision = $gatewayBaseline.original_revision
            }
        }
        else {
            $imageSource = [string]$repoDigest
            if ([string]::IsNullOrWhiteSpace($imageSource)) { throw "official image has no immutable repo digest: $image" }
        }
        $safe = $image.Replace('/','_').Replace(':','_')
        $archivePath = Join-Path $out "$safe-linux-amd64.tar"
        $sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash.ToLowerInvariant()
        $manifest += [ordered]@{
            image = $image
            image_id = [string]$inspect.Id
            platform = 'linux/amd64'
            source_commit = $SourceCommit
            repo_digest = [string]$repoDigest
            build_mode = $entryBuildMode
            baseline_image_id = $baselineId
            baseline_original_revision = $baselineRevision
            archive = (Split-Path $archivePath -Leaf)
            sha256 = $sha
        }
    }
    $manifestPath = Join-Path $out 'MANIFEST.json'
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    $manifestJson = ($manifest | ConvertTo-Json -Depth 5).Replace("`r`n", "`n")
    [IO.File]::WriteAllText($manifestPath, $manifestJson + "`n", $utf8NoBom)
    $manifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $manifestPath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $out 'MANIFEST.sha256'), "$manifestSha  MANIFEST.json`n", [Text.Encoding]::ASCII)
    $archiveLines = foreach ($entry in $manifest) { "$($entry.sha256)  $($entry.archive)" }
    [IO.File]::WriteAllText((Join-Path $out 'ARCHIVES.sha256'), (($archiveLines -join "`n") + "`n"), [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $out 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)
    Write-Output 'RESULT: PASS'
    Write-Output "OUTPUT: $out"
    Write-Output "SOURCE-COMMIT: $SourceCommit"
    Write-Output "BUILD-MODE: $buildMode"
}
finally {
    if ($null -ne $temporary -and (Test-Path -LiteralPath $temporary.root)) {
        Remove-Item -LiteralPath $temporary.root -Recurse -Force
    }
}
