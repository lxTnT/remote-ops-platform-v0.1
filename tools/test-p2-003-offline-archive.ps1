[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$SourceImageId,
    [string]$SourceCommit
)

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$rewriter = Join-Path $repo 'tools/rewrite-docker-archive-tag.py'

function Invoke-Native([string]$File, [string[]]$Arguments) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& $File @Arguments 2>&1 | Out-String).Trim()
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    return [pscustomobject]@{ Output = $output; ExitCode = $exitCode }
}

function Get-DockerResourceCode([string]$Output) {
    if ($Output -match '(?i)out of memory|pagealloc|cannot allocate memory|paging file is too small|resource temporarily unavailable|no space left on device') {
        return 'DOCKER_RESOURCE_FAILURE'
    }
    return $null
}

function Throw-NativeFailure([string]$Operation, [object]$Result) {
    $code = Get-DockerResourceCode $Result.Output
    if ($null -ne $code) {
        Write-Output "BLOCKED_CODE=$code"
        throw "$Operation blocked by a Docker resource failure"
    }
    throw "$Operation failed"
}

function Read-DockerInspect([string]$Image) {
    $result = Invoke-Native 'docker' @('image', 'inspect', '-f', '{{json .}}', $Image)
    if ($result.ExitCode -ne 0) { Throw-NativeFailure 'Docker image inspect' $result }
    try { return ($result.Output | ConvertFrom-Json) }
    catch { throw "Docker image inspect returned invalid JSON: $Image" }
}

function Assert-Equal([string]$Actual, [string]$Expected, [string]$Message) {
    if ($Actual -ne $Expected) { throw "$Message (actual=$Actual expected=$Expected)" }
}

function Get-DockerImageId([string]$Image) {
    # Keep the historical function name for callers, but return the complete
    # inspect classification.  A Docker CLI failure is not the same thing as
    # an absent tag and must never become an ownership decision.
    return Inspect-DockerImageId $Image
}

function Inspect-DockerImageId([string]$Image) {
    $result = Invoke-Native 'docker' @('image', 'inspect', '-f', '{{.Id}}', $Image)
    if ($result.ExitCode -eq 0) {
        $id = $result.Output.Trim().ToLowerInvariant()
        if ($id -notmatch '^sha256:[0-9a-f]{64}$') {
            return [pscustomobject]@{ State = 'INVALID'; Id = $id; Output = $result.Output }
        }
        return [pscustomobject]@{ State = 'PRESENT'; Id = $id; Output = $result.Output }
    }
    if ($result.Output -match '(?i)no such image|no such object') {
        return [pscustomobject]@{ State = 'ABSENT'; Id = $null; Output = $result.Output }
    }
    return [pscustomobject]@{ State = 'ERROR'; Id = $null; Output = $result.Output }
}

function Assert-TagAbsent([string]$Image) {
    $result = Invoke-Native 'docker' @('image', 'inspect', $Image)
    if ($result.ExitCode -eq 0) { throw "isolated target tag already exists: $Image" }
    $code = Get-DockerResourceCode $result.Output
    if ($null -ne $code) {
        Write-Output "BLOCKED_CODE=$code"
        throw 'isolated target tag preflight blocked by a Docker resource failure'
    }
    if ($result.Output -notmatch '(?i)no such image|no such object') {
        throw "isolated target tag preflight failed: $Image"
    }
}

function Assert-ArchiveBlob([string]$ExtractRoot, [string]$RelativePath, [string]$Field) {
    if ($RelativePath -notmatch '^blobs/sha256/[0-9a-f]{64}$') {
        throw "$Field is not a content-addressed blob path"
    }
    $path = Join-Path $ExtractRoot ($RelativePath.Replace('/', '\'))
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "$Field blob is missing" }
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
    $expected = $RelativePath.Substring($RelativePath.LastIndexOf('/') + 1)
    Assert-Equal $actual $expected "$Field blob digest differs"
    if ((Get-Item -LiteralPath $path).Length -lt 1) { throw "$Field blob is empty" }
    return $path
}

function Assert-Descriptor([object]$Descriptor, [string]$ExtractRoot, [string]$Field, [string]$MediaType = '') {
    if ($null -eq $Descriptor -or $Descriptor.digest -notmatch '^sha256:[0-9a-f]{64}$') {
        throw "$Field descriptor digest is invalid"
    }
    if ([int64]$Descriptor.size -lt 1) { throw "$Field descriptor size is invalid" }
    if (-not [string]::IsNullOrWhiteSpace($MediaType) -and [string]$Descriptor.mediaType -ne $MediaType) {
        throw "$Field descriptor media type is invalid"
    }
    $relative = "blobs/sha256/$($Descriptor.digest.Substring(7))"
    $path = Assert-ArchiveBlob $ExtractRoot $relative $Field
    Assert-Equal ([string](Get-Item -LiteralPath $path).Length) ([string]$Descriptor.size) "$Field descriptor size differs"
    return $path
}

if ($SourceImageId -notmatch '^sha256:[0-9a-fA-F]{64}$') { throw 'SourceImageId must be a full sha256 image ID' }
$version = Invoke-Native 'docker' @('version', '--format', 'client={{.Client.Version}} server={{.Server.Version}}')
if ($version.ExitCode -ne 0) { Throw-NativeFailure 'Docker version query' $version }
Write-Output "DOCKER_VERSION=$($version.Output)"

$source = Read-DockerInspect $SourceImageId
$sourceId = ([string]$source.Id).ToLowerInvariant()
Assert-Equal $sourceId $SourceImageId.ToLowerInvariant() 'source image ID mismatch'
Assert-Equal ([string]$source.Architecture) 'amd64' 'source image architecture is not amd64'
Assert-Equal ([string]$source.Os) 'linux' 'source image OS is not linux'
$sourceLabels = $source.Config.Labels
$sourceRevision = [string]$sourceLabels.'org.opencontainers.image.revision'
if ($sourceRevision -notmatch '^[0-9a-fA-F]{40}$') { throw 'source business image has no full revision label' }
$sourceRevision = $sourceRevision.ToLowerInvariant()
if ([string]::IsNullOrWhiteSpace($SourceCommit)) { $SourceCommit = $sourceRevision }
if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'SourceCommit must be a full revision' }
$SourceCommit = $SourceCommit.ToLowerInvariant()
Assert-Equal $sourceRevision $SourceCommit 'source revision does not match SourceCommit'
$sourceMode = [string]$sourceLabels.'com.remoteops.build.mode'
if ($sourceMode -notin @('online', 'offline-rebase')) { throw 'source business image has an invalid build mode' }

$targetGuid = [guid]::NewGuid().ToString('N')
$targetTag = "remote-ops/api:fe012-16c-real-$targetGuid".ToLowerInvariant()
$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-p2-003-archive-' + [guid]::NewGuid().ToString('N'))
$archivePath = Join-Path $tempRoot 'remote-ops_api-fe012-16c-linux-amd64.tar'
$extractRoot = Join-Path $tempRoot 'extract'
$targetTagExpectedId = $sourceId
$targetTagOwned = $false
$tempRootCreated = $false

function Test-ArchiveTempRootSafe {
    if (-not (Test-Path -LiteralPath $tempRoot -PathType Container)) { return $false }
    $tempBase = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd([char[]]@('\', '/'))
    $rootFull = [IO.Path]::GetFullPath($tempRoot).TrimEnd([char[]]@('\', '/'))
    $prefix = $tempBase + [IO.Path]::DirectorySeparatorChar
    $leaf = Split-Path -Leaf $rootFull
    if (-not $rootFull.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
        $leaf -notmatch '^remote-ops-p2-003-archive-[0-9a-f]{32}$') { return $false }
    $rootInfo = Get-Item -LiteralPath $rootFull -Force -ErrorAction Stop
    if (($rootInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
    $pending = New-Object 'System.Collections.Generic.Stack[System.IO.DirectoryInfo]'
    $pending.Push($rootInfo)
    while ($pending.Count -gt 0) {
        $directory = $pending.Pop()
        foreach ($entry in @(Get-ChildItem -LiteralPath $directory.FullName -Force -ErrorAction Stop)) {
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) { return $false }
            if ($entry -is [IO.DirectoryInfo]) { $pending.Push($entry) }
        }
    }
    return $true
}

try {
    if (Test-Path -LiteralPath $tempRoot) { throw 'archive test temporary root collision' }
    New-Item -ItemType Directory -Path $tempRoot | Out-Null
    $tempRootCreated = $true
    New-Item -ItemType Directory -Path $extractRoot | Out-Null
    Assert-TagAbsent $targetTag

    $save = Invoke-Native 'docker' @('save', '--output', $archivePath, $SourceImageId)
    if ($save.ExitCode -ne 0) { Throw-NativeFailure 'docker save by image ID' $save }
    if (-not (Test-Path -LiteralPath $archivePath -PathType Leaf)) { throw 'docker save did not create an archive' }

    $rewrite = Invoke-Native 'python' @($rewriter, '--archive', $archivePath, '--tag', $targetTag)
    if ($rewrite.ExitCode -ne 0) { Throw-NativeFailure 'archive tag rewrite' $rewrite }

    $tarList = Invoke-Native 'tar.exe' @('-tf', $archivePath)
    if ($tarList.ExitCode -ne 0) { Throw-NativeFailure 'archive listing' $tarList }
    $members = @($tarList.Output -split "`r?`n" | Where-Object { -not [string]::IsNullOrWhiteSpace($_) } | ForEach-Object { $_.Trim() })
    foreach ($member in $members) {
        if ($member -match '(^/|(^|/)\.\.(?:/|$))') { throw "archive contains an unsafe member path: $member" }
    }
    $extract = Invoke-Native 'tar.exe' @('-xf', $archivePath, '-C', $extractRoot)
    if ($extract.ExitCode -ne 0) { Throw-NativeFailure 'archive extraction' $extract }

    $legacyPath = Join-Path $extractRoot 'manifest.json'
    $indexPath = Join-Path $extractRoot 'index.json'
    $legacy = @(Get-Content -Raw -LiteralPath $legacyPath | ConvertFrom-Json)
    if ($legacy.Count -ne 1) { throw 'manifest.json does not contain exactly one image' }
    $legacyImage = $legacy[0]
    $repoTags = @($legacyImage.RepoTags)
    if ($repoTags.Count -ne 1) { throw 'manifest.json does not contain exactly one RepoTag' }
    Assert-Equal ([string]$repoTags[0]) $targetTag 'manifest.json RepoTag is not the final target'
    $configPath = [string]$legacyImage.Config
    $configFile = Assert-ArchiveBlob $extractRoot $configPath 'config'
    $layers = @($legacyImage.Layers)
    if ($layers.Count -lt 1) { throw 'manifest.json contains no layers' }
    $layerFiles = foreach ($layer in $layers) { Assert-ArchiveBlob $extractRoot ([string]$layer) 'layer' }

    $config = Get-Content -Raw -LiteralPath $configFile | ConvertFrom-Json
    Assert-Equal ([string]$config.architecture) 'amd64' 'config architecture is not amd64'
    Assert-Equal ([string]$config.os) 'linux' 'config OS is not linux'
    Assert-Equal ([string]$config.config.Labels.'org.opencontainers.image.revision') $SourceCommit 'config revision does not match source'
    Assert-Equal ([string]$config.config.Labels.'com.remoteops.build.mode') $sourceMode 'config build mode does not match source'

    $index = Get-Content -Raw -LiteralPath $indexPath | ConvertFrom-Json
    Assert-Equal ([string]$index.schemaVersion) '2' 'index schema version is not OCI v2'
    Assert-Equal ([string]$index.mediaType) 'application/vnd.oci.image.index.v1+json' 'index media type is not OCI'
    $rootDescriptors = @($index.manifests)
    if ($rootDescriptors.Count -ne 1) { throw 'index.json does not contain exactly one root descriptor' }
    $rootDescriptor = $rootDescriptors[0]
    Assert-Equal ([string]$rootDescriptor.digest) $sourceId 'index root descriptor does not match image ID'
    $expectedCanonical = "docker.io/$targetTag"
    $expectedRef = $targetTag.Substring($targetTag.LastIndexOf(':') + 1)
    $annotations = $rootDescriptor.annotations
    Assert-Equal ([string]$annotations.'io.containerd.image.name') $expectedCanonical 'index containerd reference does not match final tag'
    Assert-Equal ([string]$annotations.'org.opencontainers.image.ref.name') $expectedRef 'index OCI ref does not match final tag'
    $nestedPath = Assert-Descriptor $rootDescriptor $extractRoot 'root OCI index' 'application/vnd.oci.image.index.v1+json'
    $nested = Get-Content -Raw -LiteralPath $nestedPath | ConvertFrom-Json
    Assert-Equal ([string]$nested.schemaVersion) '2' 'nested OCI index schema version is invalid'
    Assert-Equal ([string]$nested.mediaType) 'application/vnd.oci.image.index.v1+json' 'nested OCI index media type is invalid'
    $platformDescriptors = @($nested.manifests | Where-Object {
        $_.platform.architecture -eq 'amd64' -and $_.platform.os -eq 'linux'
    })
    if ($platformDescriptors.Count -ne 1) { throw 'nested OCI index does not contain exactly one linux/amd64 manifest' }
    $imageManifestPath = Assert-Descriptor $platformDescriptors[0] $extractRoot 'linux/amd64 image manifest' 'application/vnd.oci.image.manifest.v1+json'
    $imageManifest = Get-Content -Raw -LiteralPath $imageManifestPath | ConvertFrom-Json
    $ociConfigPath = "blobs/sha256/$($imageManifest.config.digest.Substring(7))"
    Assert-Equal $ociConfigPath $configPath 'OCI config does not match manifest.json Config'
    $ociLayers = @($imageManifest.layers)
    if ($ociLayers.Count -ne $layers.Count) { throw 'OCI layers do not match manifest.json Layers' }
    for ($index = 0; $index -lt $ociLayers.Count; $index++) {
        $ociLayerPath = "blobs/sha256/$($ociLayers[$index].digest.Substring(7))"
        Assert-Equal $ociLayerPath ([string]$layers[$index]) "OCI layer $index does not match manifest.json Layers"
        Assert-Descriptor $ociLayers[$index] $extractRoot "OCI layer $index" | Out-Null
    }
    Write-Output 'CHECK: real-config-and-layer-blobs=PASS'
    Write-Output 'CHECK: manifest-single-final-repotag=PASS'
    Write-Output 'CHECK: index-dual-final-references=PASS'
    Write-Output 'CHECK: manifest-config-layer-relation=PASS'

    $load = Invoke-Native 'docker' @('load', '--input', $archivePath)
    Write-Output "NATIVE_LOAD_EXIT=$($load.ExitCode)"
    if ($load.ExitCode -ne 0) {
        $code = Get-DockerResourceCode $load.Output
        if ($null -ne $code) {
            Write-Output 'NATIVE_LOAD_STATUS=BLOCKED'
            Write-Output "NATIVE_LOAD_CODE=$code"
        }
        else {
            Write-Output 'NATIVE_LOAD_STATUS=FAIL'
            Write-Output 'NATIVE_LOAD_CODE=DOCKER_LOAD_FAILED'
        }
        $loadedTarget = Get-DockerImageId $targetTag
        if ($loadedTarget.State -eq 'ERROR' -or $loadedTarget.State -eq 'INVALID') {
            Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_INSPECT_FAILED'
            throw "BLOCKED archive load target inspection failed: $targetTag"
        }
        if ($loadedTarget.State -eq 'PRESENT' -and $loadedTarget.Id -eq $targetTagExpectedId) {
            $targetTagOwned = $true
        }
        if ($loadedTarget.State -eq 'PRESENT' -and $loadedTarget.Id -ne $targetTagExpectedId) {
            Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_ID_MISMATCH'
            throw "BLOCKED archive load produced wrong target image ID: $targetTag (expected $sourceId actual $($loadedTarget.Id))"
        }
        if ($null -ne $code) { throw 'native docker load blocked by a Docker resource failure' }
        throw 'native docker load failed'
    }
    Write-Output 'NATIVE_LOAD_STATUS=PASS'
    Write-Output 'NATIVE_LOAD_CODE=DOCKER_LOAD_OK'
    $loadedTarget = Get-DockerImageId $targetTag
    if ($loadedTarget.State -eq 'ERROR' -or $loadedTarget.State -eq 'INVALID') {
        Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_INSPECT_FAILED'
        throw "BLOCKED archive load target inspection failed: $targetTag"
    }
    if ($loadedTarget.State -eq 'PRESENT' -and $loadedTarget.Id -eq $targetTagExpectedId) {
        $targetTagOwned = $true
    }
    if ($loadedTarget.State -eq 'ABSENT') {
        Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_MISSING'
        throw "BLOCKED archive load did not create target tag: $targetTag"
    }
    if (-not $targetTagOwned -or $loadedTarget.Id -ne $targetTagExpectedId) {
        Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_ID_MISMATCH'
        throw "BLOCKED archive load produced wrong target image ID: $targetTag (expected $sourceId actual $($loadedTarget.Id))"
    }
    $loaded = Read-DockerInspect $targetTag
    Assert-Equal ([string]$loaded.Id).ToLowerInvariant() $sourceId 'loaded final tag has the wrong image ID'
    Assert-Equal ([string]$loaded.Architecture) 'amd64' 'loaded final tag has the wrong architecture'
    Assert-Equal ([string]$loaded.Os) 'linux' 'loaded final tag has the wrong OS'
    Assert-Equal ([string]$loaded.Config.Labels.'org.opencontainers.image.revision') $SourceCommit 'loaded final tag has the wrong revision'
    Assert-Equal ([string]$loaded.Config.Labels.'com.remoteops.build.mode') $sourceMode 'loaded final tag has the wrong build mode'
    Write-Output 'CHECK: native-load-final-tag-id-arch-os-revision-mode=PASS'
}
finally {
    $cleanupFailed = $false
    if ($targetTagOwned) {
        $targetRecheck = Inspect-DockerImageId $targetTag
        if ($targetRecheck.State -eq 'ABSENT') {
            Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_MISSING'
            $cleanupFailed = $true
        }
        elseif ($targetRecheck.State -ne 'PRESENT') {
            Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_RECHECK_FAILED'
            $cleanupFailed = $true
        }
        elseif ($targetRecheck.Id -ne $targetTagExpectedId) {
            Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_IMAGE_ID_MISMATCH'
            $cleanupFailed = $true
        }
        else {
            $remove = Invoke-Native 'docker' @('image', 'rm', $targetTag)
            if ($remove.ExitCode -ne 0) {
                $code = Get-DockerResourceCode $remove.Output
                if ($null -ne $code) { Write-Output "BLOCKED_CODE=$code" }
                else { Write-Output 'BLOCKED_CODE=DOCKER_IMAGE_RM_FAILED' }
                $cleanupFailed = $true
            }
            else {
                $targetAfterRemove = Inspect-DockerImageId $targetTag
                if ($targetAfterRemove.State -eq 'ERROR' -or $targetAfterRemove.State -eq 'INVALID') {
                    Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_RECHECK_FAILED'
                    $cleanupFailed = $true
                }
                elseif ($targetAfterRemove.State -ne 'ABSENT') {
                    Write-Output 'BLOCKED_CODE=ARCHIVE_TARGET_TAG_CLEANUP_VERIFY_FAILED'
                    $cleanupFailed = $true
                }
                else {
                    Write-Output 'NATIVE_LOAD_TEMP_TAG_CLEANUP=PASS'
                }
            }
        }
    }
    if ($tempRootCreated -and (Test-Path -LiteralPath $tempRoot)) {
        try {
            if (-not (Test-ArchiveTempRootSafe)) { throw 'archive temporary root ownership or reparse guard failed' }
            Remove-Item -LiteralPath $tempRoot -Recurse -Force
            if (Test-Path -LiteralPath $tempRoot) { throw 'archive temporary root remains after cleanup' }
        }
        catch {
            Write-Output 'BLOCKED_CODE=TEMP_ROOT_CLEANUP_FAILED'
            $cleanupFailed = $true
        }
    }
    if ($cleanupFailed) {
        throw 'BLOCKED archive test cleanup failed'
    }
}

$sourceAfter = Read-DockerInspect $SourceImageId
$beforeTags = @($source.RepoTags | Sort-Object)
$afterTags = @($sourceAfter.RepoTags | Sort-Object)
if (@(Compare-Object $beforeTags $afterTags).Count -ne 0) { throw 'source image tags changed after temporary archive load cleanup' }
Write-Output 'CHECK: source-existing-tags-preserved=PASS'
Write-Output 'RESULT: PASS'
