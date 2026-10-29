[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')]
    [string]$ImageTag,
    [string]$SourceCommit,
    [switch]$NoPull,
    [switch]$ForcePull,
    [switch]$OfflineRebase,
    [switch]$IncludeFrontend,
    [string]$ApiBaselineImage,
    [string]$GatewayBaselineImage
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$repo = (Resolve-Path (Join-Path $scriptRoot '..')).Path
Import-Module (Join-Path $scriptRoot 'P2OfflineImageHelpers.psm1') -Force
Import-Module (Join-Path $scriptRoot 'P2FrozenSource.psm1') -Force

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

function Throw-FrontendToolchainBlocked([string]$Code, [string]$Message) {
    [Console]::WriteLine("BLOCKED_CODE=$Code")
    throw "BLOCKED_CODE=$Code; BLOCKED: $Message"
}

function Resolve-FrontendApplication(
    [string]$Name,
    [string]$MissingCode,
    [scriptblock]$CommandResolver
) {
    try {
        $commands = @(& $CommandResolver $Name)
    }
    catch {
        Throw-FrontendToolchainBlocked $MissingCode "required frontend command is unavailable: $Name"
    }
    if ($commands.Count -ne 1) {
        Throw-FrontendToolchainBlocked $MissingCode "required frontend command is unavailable or ambiguous: $Name"
    }
    $command = $commands[0]
    $source = [string]$command.Source
    if (-not [String]::Equals([string]$command.CommandType, 'Application', [StringComparison]::Ordinal) -or
        [string]::IsNullOrWhiteSpace($source) -or
        -not [IO.Path]::IsPathRooted($source)) {
        Throw-FrontendToolchainBlocked $MissingCode "required frontend command is not a controlled application path: $Name"
    }
    try { $fullSource = [IO.Path]::GetFullPath($source) }
    catch {
        Throw-FrontendToolchainBlocked $MissingCode "required frontend command path is invalid: $Name"
    }
    if (-not (Test-Path -LiteralPath $fullSource -PathType Leaf)) {
        Throw-FrontendToolchainBlocked $MissingCode "required frontend command path is missing: $Name"
    }
    return $fullSource
}

function Resolve-FrontendToolchain(
    [bool]$WindowsHost,
    [scriptblock]$CommandResolver = {
        param([string]$Name)
        Get-Command -Name $Name -CommandType Application -ErrorAction SilentlyContinue
    }
) {
    $nodeName = if ($WindowsHost) { 'node.exe' } else { 'node' }
    $npmName = if ($WindowsHost) { 'npm.cmd' } else { 'npm' }
    $node = Resolve-FrontendApplication $nodeName 'FRONTEND_NODE_MISSING' $CommandResolver
    $npm = Resolve-FrontendApplication $npmName 'FRONTEND_NPM_MISSING' $CommandResolver
    return [pscustomobject]@{ Node = $node; Npm = $npm }
}

function Test-FrontendWindowsHost {
    if ([String]::Equals([string]$PSVersionTable.PSEdition, 'Desktop', [StringComparison]::Ordinal)) {
        return $true
    }
    $isWindowsVariable = Get-Variable -Name IsWindows -ErrorAction SilentlyContinue
    return ($null -ne $isWindowsVariable -and [bool]$isWindowsVariable.Value)
}

function Normalize-ContainerScript([string]$Text) {
    return $Text.Replace("`r`n", "`n").Replace("`r", "`n")
}

function Remove-OwnedOfflineRebaseContext([string]$Root) {
    if ([string]::IsNullOrWhiteSpace($Root)) { return }
    $fullRoot = [IO.Path]::GetFullPath($Root)
    if ($fullRoot.Length -gt 3) { $fullRoot = $fullRoot.TrimEnd([char[]]@('\', '/')) }
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    if ($tempRoot.Length -gt 3) { $tempRoot = $tempRoot.TrimEnd([char[]]@('\', '/')) }
    $prefix = [IO.Path]::Combine($tempRoot, 'p2-frozen-source-context-')
    $leaf = Split-Path -Leaf $fullRoot
    if (-not $fullRoot.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
        $leaf -notmatch '^p2-frozen-source-context-[0-9a-f]{32}$') {
        throw "refusing to remove unowned temporary context root: $Root"
    }
    if (-not (Test-Path -LiteralPath $fullRoot)) { return }
    $item = Get-Item -LiteralPath $fullRoot -Force -ErrorAction Stop
    if (-not $item.PSIsContainer -or
        (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "refusing to remove non-directory or reparse temporary context root: $Root"
    }
    $marker = Join-Path $fullRoot '.p2-frozen-source-owner'
    $markerItem = Get-Item -LiteralPath $marker -Force -ErrorAction Stop
    if ($markerItem.PSIsContainer -or
        (($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "refusing to remove invalid temporary context ownership marker: $marker"
    }
    $expectedMarker = "p2-frozen-source-context-v1`n$($fullRoot.ToLowerInvariant())`n"
    if ([IO.File]::ReadAllText($marker) -ne $expectedMarker) {
        throw "temporary context ownership marker does not match root: $Root"
    }
    # npm creates executable links only in this owned .bin directory. Remove
    # each link as a leaf before the recursive reparse-point guard; never
    # follow a link target and continue rejecting links everywhere else.
    $npmBin = Join-Path $fullRoot 'context/frontend/node_modules/.bin'
    if (Test-Path -LiteralPath $npmBin) {
        $npmBinItem = Get-Item -LiteralPath $npmBin -Force -ErrorAction Stop
        if (-not $npmBinItem.PSIsContainer -or
            (($npmBinItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw "refusing invalid npm executable directory: $npmBin"
        }
        foreach ($entry in @($npmBinItem.EnumerateFileSystemInfos())) {
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                Remove-Item -LiteralPath $entry.FullName -Force -ErrorAction Stop
            }
        }
    }
    function Assert-OfflineRebaseContextTreeSafe([IO.DirectoryInfo]$Directory) {
        foreach ($entry in $Directory.EnumerateFileSystemInfos()) {
            if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "refusing to remove reparse point inside temporary context: $($entry.FullName)"
            }
            if ($entry -is [IO.DirectoryInfo]) {
                Assert-OfflineRebaseContextTreeSafe $entry
            }
        }
    }
    Assert-OfflineRebaseContextTreeSafe $item
    Remove-Item -LiteralPath $fullRoot -Recurse -Force -ErrorAction Stop
    if (Test-Path -LiteralPath $fullRoot) {
        throw "temporary context cleanup verification failed: $Root"
    }
}

function Build-FrontendAssets([string]$ContextRoot, [object]$Toolchain) {
    $frontendRoot = Join-Path $ContextRoot 'frontend'
    if (-not (Test-Path -LiteralPath (Join-Path $frontendRoot 'package.json') -PathType Leaf)) {
        throw 'frozen frontend package.json is missing'
    }
    if (-not [string]::IsNullOrWhiteSpace($env:VITE_API_BASE_URL)) {
        throw 'VITE_API_BASE_URL must be empty for the FE-004 same-origin production build'
    }
    # npm is resolved to an exact platform application before any Docker or
    # output transaction starts. The cache-only install cannot contact a
    # registry; a missing cached package fails the build.
    Run $Toolchain.Npm @('--prefix', $frontendRoot, 'ci', '--offline', '--ignore-scripts', '--audit=false', '--fund=false')
    Run $Toolchain.Npm @('--prefix', $frontendRoot, 'run', 'build')
    $dist = Join-Path $frontendRoot 'dist'
    if (-not (Test-Path -LiteralPath (Join-Path $dist 'index.html') -PathType Leaf)) {
        throw 'frontend production build did not produce dist/index.html'
    }
    if (@(Get-ChildItem -LiteralPath $dist -Recurse -File -Filter '*.map').Count -ne 0) {
        throw 'frontend production build contains source maps'
    }
    $forbidden = Get-ChildItem -LiteralPath $dist -Recurse -File | Select-String -Pattern 'VITE_API_BASE_URL|127\.0\.0\.1|localhost|file:///[A-Za-z]:|[A-Za-z]:\\' -SimpleMatch:$false
    if ($null -ne $forbidden) {
        throw 'frontend production build contains a host-specific API/origin or local filesystem reference'
    }
}

function Ensure-FrontendBaseImage {
    $base = 'nginx:1.27-alpine'
    if (-not (Test-ImagePresent $base)) {
        if ($NoPull) { throw "required frontend base image is not present locally: $base" }
        Run 'docker' @('pull', '--platform', 'linux/amd64', $base)
    }
    $inspect = Get-ImageInspect $base
    if ([string]$inspect.Architecture -ne 'amd64' -or [string]$inspect.Os -ne 'linux') {
        throw "frontend base image is not linux/amd64: $base"
    }
}

function Test-ImagePresent([string]$Image) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& docker image inspect $Image 2>&1 | Out-String).Trim()
        $inspectExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($inspectExitCode -ne 0 -and $output -notmatch '(?i)no such image|no such object') {
        throw "Docker image presence check unavailable: $Image"
    }
    return ($inspectExitCode -eq 0)
}

function Assert-TargetTagAbsent([string]$Target) {
    $inspection = Inspect-TargetTag $Target
    if ($inspection.State -eq 'PRESENT') {
        Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
            "stable target tag already exists: $Target"
    }
    if ($inspection.State -eq 'ERROR' -or $inspection.State -eq 'INVALID') {
        Throw-TargetTagBlocked 'DOCKER_TAG_RECHECK_FAILED' `
            "unable to verify stable target tag is absent: $Target"
    }
}

function Enter-OfflineImageBuilderLock([string]$Path) {
    try {
        return [IO.File]::Open(
            $Path,
            [IO.FileMode]::OpenOrCreate,
            [IO.FileAccess]::Write,
            [IO.FileShare]::None)
    }
    catch [IO.IOException] {
        [Console]::WriteLine('BLOCKED_CODE=OFFLINE_IMAGE_BUILDER_LOCKED')
        throw "BLOCKED: another offline image builder transaction is active: $Path"
    }
}

# The output-directory lock key is derived from a normalized absolute path so
# distinct ImageTag values targeting the same output directory serialize while
# unrelated output directories can proceed in parallel.
function Assert-OfflinePathHasNoReparse([string]$Path) {
    if ([string]::IsNullOrWhiteSpace($Path)) { throw 'offline output path is empty' }
    $full = [IO.Path]::GetFullPath($Path)
    $probe = $full
    while ($true) {
        if (Test-Path -LiteralPath $probe) {
            $item = Get-Item -LiteralPath $probe -Force -ErrorAction Stop
            if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                throw "refusing output path containing a reparse point: $probe"
            }
        }
        $parent = Split-Path -Parent $probe
        if ([string]::IsNullOrWhiteSpace($parent) -or
            $parent.Equals($probe, [StringComparison]::OrdinalIgnoreCase)) {
            break
        }
        $probe = $parent
    }
}

function Assert-OfflineOutputTreeSafe([IO.DirectoryInfo]$Directory) {
    foreach ($entry in $Directory.EnumerateFileSystemInfos()) {
        if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "refusing to remove reparse point inside output transaction directory: $($entry.FullName)"
        }
        if ($entry -is [IO.DirectoryInfo]) {
            Assert-OfflineOutputTreeSafe $entry
        }
    }
}

function Assert-OfflineTransactionPathAvailable([string]$Path, [string]$ExpectedParent, [string]$ExpectedLeaf) {
    $full = [IO.Path]::GetFullPath($Path)
    $parent = [IO.Path]::GetFullPath($ExpectedParent)
    if ($full.Length -gt 3) { $full = $full.TrimEnd([char[]]@('\', '/')) }
    if ($parent.Length -gt 3) { $parent = $parent.TrimEnd([char[]]@('\', '/')) }
    if (-not (Split-Path -Leaf $full).Equals($ExpectedLeaf, [StringComparison]::Ordinal)) {
        throw "offline output transaction path leaf does not match: $Path"
    }
    if (-not (Split-Path -Parent $full).Equals($parent, [StringComparison]::OrdinalIgnoreCase)) {
        throw "offline output transaction path parent does not match: $Path"
    }
    Assert-OfflinePathHasNoReparse $full
    if (Test-Path -LiteralPath $full) {
        throw "offline output transaction path collision: $full"
    }
}

function Get-OfflineTransactionOwnerMarker([string]$Directory, [string]$TransactionId, [string]$Kind) {
    $full = [IO.Path]::GetFullPath($Directory)
    if ($full.Length -gt 3) { $full = $full.TrimEnd([char[]]@('\', '/')) }
    return "remote-ops-p2-003-output-v1`n$($full.ToLowerInvariant())`n$TransactionId`n$Kind`n"
}

function New-OfflineTransactionOwnerMarker([string]$Directory, [string]$MarkerName, [string]$TransactionId, [string]$Kind) {
    Assert-OfflinePathHasNoReparse $Directory
    $marker = Join-Path $Directory $MarkerName
    if (Test-Path -LiteralPath $marker) {
        throw "offline output transaction owner marker collision: $marker"
    }
    $encoding = New-Object Text.UTF8Encoding($false)
    $bytes = $encoding.GetBytes((Get-OfflineTransactionOwnerMarker $Directory $TransactionId $Kind))
    $handle = $null
    try {
        $handle = [IO.File]::Open(
            $marker,
            [IO.FileMode]::CreateNew,
            [IO.FileAccess]::Write,
            [IO.FileShare]::None)
        $handle.Write($bytes, 0, $bytes.Length)
        $handle.Flush()
    }
    finally {
        if ($null -ne $handle) { $handle.Dispose() }
    }
}

function Assert-OfflineTransactionDirectorySafe(
    [string]$Path,
    [string]$ExpectedParent,
    [string]$ExpectedLeaf,
    [string]$MarkerName,
    [string]$TransactionId,
    [string]$Kind,
    [bool]$RequireMarker = $true
) {
    $full = [IO.Path]::GetFullPath($Path)
    $parent = [IO.Path]::GetFullPath($ExpectedParent)
    if ($full.Length -gt 3) { $full = $full.TrimEnd([char[]]@('\', '/')) }
    if ($parent.Length -gt 3) { $parent = $parent.TrimEnd([char[]]@('\', '/')) }
    if (-not (Split-Path -Leaf $full).Equals($ExpectedLeaf, [StringComparison]::Ordinal)) {
        throw "offline output transaction directory leaf does not match: $Path"
    }
    if (-not (Split-Path -Parent $full).Equals($parent, [StringComparison]::OrdinalIgnoreCase)) {
        throw "offline output transaction directory parent does not match: $Path"
    }
    Assert-OfflinePathHasNoReparse $full
    if (-not (Test-Path -LiteralPath $full)) {
        throw "offline output transaction directory disappeared: $Path"
    }
    $item = Get-Item -LiteralPath $full -Force -ErrorAction Stop
    if (-not $item.PSIsContainer -or
        (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "offline output transaction path is not a safe directory: $Path"
    }
    if ($RequireMarker) {
        $marker = Join-Path $full $MarkerName
        $markerItem = Get-Item -LiteralPath $marker -Force -ErrorAction Stop
        if ($markerItem.PSIsContainer -or
            (($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw "offline output transaction owner marker is not a safe file: $marker"
        }
        if ([IO.File]::ReadAllText($marker) -ne (Get-OfflineTransactionOwnerMarker $full $TransactionId $Kind)) {
            throw "offline output transaction owner marker does not match: $Path"
        }
    }
    Assert-OfflineOutputTreeSafe $item
}

function Remove-OwnedOfflineTransactionDirectory(
    [string]$Path,
    [string]$ExpectedParent,
    [string]$ExpectedLeaf,
    [string]$MarkerName,
    [string]$TransactionId,
    [string]$Kind,
    [bool]$Owned,
    [bool]$MarkerCreated = $true
) {
    if (-not $Owned) { return }
    Assert-OfflineTransactionDirectorySafe $Path $ExpectedParent $ExpectedLeaf $MarkerName $TransactionId $Kind -RequireMarker:$MarkerCreated
    $full = [IO.Path]::GetFullPath($Path)
    if ($full.Length -gt 3) { $full = $full.TrimEnd([char[]]@('\', '/')) }
    Remove-Item -LiteralPath $full -Recurse -Force -ErrorAction Stop
    if (Test-Path -LiteralPath $full) {
        throw "offline output transaction directory cleanup verification failed: $Path"
    }
}

function Remove-TransferredOfflineTransactionMarker(
    [string]$Directory,
    [string]$MarkerName,
    [string]$OwnedDirectory,
    [string]$TransactionId,
    [string]$Kind
) {
    Assert-OfflinePathHasNoReparse $Directory
    $marker = Join-Path $Directory $MarkerName
    $markerItem = Get-Item -LiteralPath $marker -Force -ErrorAction Stop
    if ($markerItem.PSIsContainer -or
        (($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "offline output transaction owner marker is not a safe file: $marker"
    }
    if ([IO.File]::ReadAllText($marker) -ne (Get-OfflineTransactionOwnerMarker $OwnedDirectory $TransactionId $Kind)) {
        throw "offline output transaction owner marker changed during transfer: $marker"
    }
    Remove-Item -LiteralPath $marker -Force -ErrorAction Stop
    if (Test-Path -LiteralPath $marker) {
        throw "offline output transaction owner marker cleanup verification failed: $marker"
    }
}

function Restore-OwnedOfflineTransactionDirectory(
    [string]$Source,
    [string]$SourceExpectedParent,
    [string]$SourceExpectedLeaf,
    [string]$MarkerName,
    [string]$TransactionId,
    [string]$Kind,
    [bool]$MarkerCreated,
    [string]$Destination
) {
    if (Test-Path -LiteralPath $Destination) {
        throw "refusing to restore transaction directory over an existing path: $Destination"
    }
    Assert-OfflineTransactionDirectorySafe $Source $SourceExpectedParent $SourceExpectedLeaf $MarkerName $TransactionId $Kind -RequireMarker:$MarkerCreated
    Assert-OfflinePathHasNoReparse $Destination
    Move-Item -LiteralPath $Source -Destination $Destination -ErrorAction Stop
    if ($MarkerCreated) {
        Remove-TransferredOfflineTransactionMarker $Destination $MarkerName $Source $TransactionId $Kind
    }
    if (Test-Path -LiteralPath $Source) {
        throw "transaction directory restore source still exists: $Source"
    }
}

function Get-OutputDirectoryLockPath([string]$Directory) {
    if ([string]::IsNullOrWhiteSpace($Directory)) { throw 'output directory is empty' }
    Assert-OfflinePathHasNoReparse $Directory
    $full = [IO.Path]::GetFullPath($Directory)
    $root = [IO.Path]::GetPathRoot($full)
    if ($full.Length -gt $root.Length) { $full = $full.TrimEnd([char[]]@('\', '/')) }
    $normalized = $full.ToLowerInvariant()
    $algorithm = [Security.Cryptography.SHA256]::Create()
    try {
        $hashBytes = $algorithm.ComputeHash([Text.Encoding]::UTF8.GetBytes($normalized))
    }
    finally { $algorithm.Dispose() }
    $hash = -join ($hashBytes | ForEach-Object { $_.ToString('x2') })
    return Join-Path ([IO.Path]::GetTempPath()) "remote-ops-p2-003-offline-image-builder-output-$hash.lock"
}

# Docker CLI has no cross-command compare-and-swap (CAS). The lock and the
# repeated absent/unchanged checks therefore constrain cooperating builders and
# detect observable external tag/rm races, but cannot claim atomic no-clobber.

function Get-ImageInspect([string]$Image) {
    $value = docker image inspect $Image | ConvertFrom-Json
    if ($LASTEXITCODE -ne 0 -or @($value).Count -ne 1) { throw "unable to inspect image: $Image" }
    return @($value)[0]
}

function Inspect-TargetTag([string]$Target) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& docker image inspect $Target 2>&1 | Out-String).Trim()
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($exitCode -eq 0) {
        try {
            $document = @($output | ConvertFrom-Json)
        }
        catch {
            return [pscustomobject]@{ State = 'INVALID'; Id = $null; Output = $output }
        }
        if ($document.Count -ne 1) {
            return [pscustomobject]@{ State = 'INVALID'; Id = $null; Output = $output }
        }
        $id = ([string]$document[0].Id).ToLowerInvariant()
        if ($id -notmatch '^sha256:[0-9a-f]{64}$') {
            return [pscustomobject]@{ State = 'INVALID'; Id = $null; Output = $output }
        }
        return [pscustomobject]@{ State = 'PRESENT'; Id = $id; Output = $output }
    }
    if ($output -match '(?i)no such image|no such object') {
        return [pscustomobject]@{ State = 'ABSENT'; Id = $null; Output = $output }
    }
    return [pscustomobject]@{ State = 'ERROR'; Id = $null; Output = $output }
}

function Throw-TargetTagBlocked([string]$Code, [string]$Message) {
    switch ($Code) {
        'DOCKER_TAG_EXTERNAL_REPLACEMENT' { [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_EXTERNAL_REPLACEMENT'); break }
        'DOCKER_TAG_RECHECK_FAILED' { [Console]::WriteLine('BLOCKED_CODE=DOCKER_TAG_RECHECK_FAILED'); break }
        default { [Console]::WriteLine("BLOCKED_CODE=$Code") }
    }
    throw "BLOCKED: $Message"
}

function Capture-StagingImageId([string]$StageTarget) {
    $id = [string](Get-ImageInspect $StageTarget).Id
    if ($id -notmatch '^sha256:[0-9a-fA-F]{64}$') {
        throw "staging image did not expose a full immutable image ID: $StageTarget"
    }
    return $id.ToLowerInvariant()
}

function Remove-OwnedStageImage([string]$StageTarget, [string]$ExpectedId) {
    $currentId = Get-OptionalImageId $StageTarget
    if ($null -eq $currentId) {
        if (-not [string]::IsNullOrWhiteSpace($ExpectedId)) {
            throw "staging image tag disappeared before cleanup: $StageTarget (expected staging image ID $ExpectedId)"
        }
        return
    }
    if ([string]::IsNullOrWhiteSpace($ExpectedId)) {
        throw "refusing to remove staging image tag without an expected staging image ID: $StageTarget"
    }
    if ($currentId -ne $ExpectedId) {
        throw "refusing to remove externally changed staging image tag: $StageTarget (expected $ExpectedId, actual $currentId)"
    }
    Run 'docker' @('image', 'rm', $StageTarget) | Out-Null
    if ($null -ne (Get-OptionalImageId $StageTarget)) {
        throw "staging image tag cleanup verification failed: $StageTarget"
    }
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
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & git -C $repo cat-file -e "$revision`^{commit}" *> $null
        $gitExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($gitExitCode -ne 0) {
        throw "offline baseline revision is not a commit in this repository: $Image"
    }
    $id = [string]$inspect.Id
    if ($id -notmatch '^sha256:[0-9a-f]{64}$') { throw "offline baseline has no immutable image ID: $Image" }
    return [ordered]@{
        reference = $Image
        id = $id
        original_revision = $revision.ToLowerInvariant()
    }
}

function Write-SourceManifest([string]$ContextRoot, [string]$Component, [string]$Entrypoint, [string]$Destination, [string]$RuntimeEnv = '') {
    $componentRoot = Join-Path $ContextRoot $Component
    $files = [ordered]@{}
    $ldapLock = Join-Path $componentRoot 'ldap-dependencies.lock'
    if (Test-Path -LiteralPath $ldapLock -PathType Leaf) {
        $files['ldap-dependencies.lock'] = (Get-FileHash -Algorithm SHA256 -LiteralPath $ldapLock).Hash.ToLowerInvariant()
        foreach ($file in Get-ChildItem -LiteralPath (Join-Path $componentRoot 'ldap-wheelhouse') -File | Sort-Object Name) {
            $files['ldap-wheelhouse/' + $file.Name] = (Get-FileHash -Algorithm SHA256 -LiteralPath $file.FullName).Hash.ToLowerInvariant()
        }
    }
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
    $fe01221PreflightPath = Join-Path $ContextRoot 'deploy/p2-003/scripts/fe012-21-contract-preflight.sh'
    if (-not (Test-Path -LiteralPath $fe01221PreflightPath -PathType Leaf)) {
        throw 'FE-012-21 contract preflight is missing from the frozen source context'
    }
    $fe01221PreflightHash = [string](Get-FileHash -Algorithm SHA256 -LiteralPath $fe01221PreflightPath).Hash
    if ($fe01221PreflightHash -notmatch '^[0-9A-Fa-f]{64}$') {
        throw 'FE-012-21 contract preflight has a malformed SHA-256 digest'
    }
    $fe01221PreflightHash = $fe01221PreflightHash.ToLowerInvariant()
    if ($fe01221PreflightHash -notmatch '^[0-9a-f]{64}$') {
        throw 'FE-012-21 contract preflight has a malformed SHA-256 digest'
    }
    $payload = [ordered]@{
        source_commit = $SourceCommit
        component = $Component
        files = $files
        entrypoint_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $entrypointPath).Hash.ToLowerInvariant()
        fe01221_preflight_sha256 = $fe01221PreflightHash
    }
    if (-not [string]::IsNullOrWhiteSpace($RuntimeEnv)) {
        $runtimeEnvPath = Join-Path $ContextRoot $RuntimeEnv
        if (-not (Test-Path -LiteralPath $runtimeEnvPath -PathType Leaf)) { throw "runtime environment helper is missing: $RuntimeEnv" }
        $payload.runtime_env_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $runtimeEnvPath).Hash.ToLowerInvariant()
    }
    $json = ($payload | ConvertTo-Json -Depth 8).Replace("`r`n", "`n") + "`n"
    [IO.File]::WriteAllText($Destination, $json, (New-Object Text.UTF8Encoding($false)))
}

function New-OfflineRebaseContext([System.Collections.IDictionary]$ApiBaseline, [System.Collections.IDictionary]$GatewayBaseline) {
    $frozen = $null
    $contextCreated = $false
    $ownershipTransferred = $false
    try {
        $frozen = New-P2FrozenSourceContext -Repository $repo -SourceCommit $SourceCommit
        $contextCreated = $true
        $tempRoot = [string]$frozen.root
        $contextRoot = [string]$frozen.context
        $wheelRoot = Join-Path $tempRoot 'wheels'
        New-Item -ItemType Directory -Force -Path $wheelRoot | Out-Null
        $generated = Join-Path $contextRoot '.offline-rebase'
        New-Item -ItemType Directory -Force -Path $generated | Out-Null
        Write-SourceManifest $contextRoot 'backend' 'deploy/p2-003/scripts/app-entrypoint.sh' (Join-Path $generated 'backend-source-manifest.json') 'deploy/p2-003/scripts/runtime-env.sh'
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
        $ownershipTransferred = $true
        return [ordered]@{ root = $tempRoot; context = $contextRoot }
    }
    finally {
        if ($contextCreated -and -not $ownershipTransferred) {
            try {
                Remove-OwnedOfflineRebaseContext ([string]$frozen.root)
            }
            catch {
                [Console]::WriteLine('BLOCKED_CODE=TEMPORARY_CONTEXT_CLEANUP_FAILED')
                throw "BLOCKED: offline rebase context cleanup failed: $($_.Exception.Message)"
            }
        }
    }
}

function Assert-RebasedImage([string]$Image, [System.Collections.IDictionary]$Baseline, [string]$ProjectRoot, [string]$Manifest, [string]$Entrypoint, [string]$Distribution, [string]$RuntimeEnv = '') {
    $inspect = Get-ImageInspect $Image
    if ([string]$inspect.Id -eq $Baseline.id) { throw "offline rebase only retagged the baseline image: $Image" }
    if ([string]$inspect.Architecture -ne 'amd64' -or [string]$inspect.Os -ne 'linux') { throw "rebased image is not linux/amd64: $Image" }
    $labels = $inspect.Config.Labels
    if ([string]$labels.'org.opencontainers.image.revision' -ne $SourceCommit -or
        [string]$labels.'com.remoteops.build.mode' -ne 'offline-rebase' -or
        [string]$labels.'com.remoteops.build.baseline.image-id' -ne $Baseline.id -or
        [string]$labels.'com.remoteops.build.baseline.revision' -ne $Baseline.original_revision -or
        [string]$labels.'com.remoteops.build.baseline.reference' -ne $Baseline.reference) {
        throw "offline rebase provenance labels do not match: $Image"
    }
    $verifyArguments = @(
        'run', '--rm', '--network', 'none', '--entrypoint', 'python', $Image,
        '/usr/local/lib/remote-ops/verify-offline-rebase.py',
        '--project-root', $ProjectRoot,
        '--manifest', $Manifest,
        '--entrypoint', $Entrypoint,
        '--distribution', $Distribution,
        '--fe01221-preflight', '/usr/local/bin/fe012-21-contract-preflight'
    )
    if (-not [string]::IsNullOrWhiteSpace($RuntimeEnv)) {
        $verifyArguments += @('--runtime-env', $RuntimeEnv)
    }
    Run 'docker' $verifyArguments
}

function Assert-CommittedConfig([string]$Image, [System.Collections.IDictionary]$Baseline, [string]$WorkingDirectory, [string]$Entrypoint) {
    $before = Get-ImageInspect $Baseline.id
    $after = Get-ImageInspect $Image
    foreach ($field in @('Env', 'User', 'ExposedPorts', 'Volumes', 'Healthcheck', 'StopSignal', 'Shell', 'OnBuild')) {
        if ((ConvertTo-P2CanonicalJson $before.Config.$field) -ne (ConvertTo-P2CanonicalJson $after.Config.$field)) {
            throw "offline container commit changed inherited runtime configuration: $field"
        }
    }
    if ([string]$after.Config.WorkingDir -ne $WorkingDirectory) { throw 'offline container commit has the wrong working directory' }
    $expectedEntrypoint = [object[]]@($Entrypoint)
    $actualEntrypointJson = ConvertTo-P2CanonicalJson $after.Config.Entrypoint
    $expectedEntrypointJson = ConvertTo-P2CanonicalJson $expectedEntrypoint
    if ($actualEntrypointJson -ne $expectedEntrypointJson) {
        throw "offline container commit has the wrong entrypoint: actual=$actualEntrypointJson expected=$expectedEntrypointJson"
    }
    if ($null -ne $after.Config.Cmd -and @($after.Config.Cmd).Count -ne 0) { throw 'offline container commit retained a build-only command' }
    $allowedLabels = @(
        'org.opencontainers.image.revision', 'com.remoteops.build.mode',
        'com.remoteops.build.baseline.image-id', 'com.remoteops.build.baseline.revision',
        'com.remoteops.build.baseline.reference'
    )
    foreach ($property in $before.Config.Labels.PSObject.Properties) {
        if ($property.Name -notin $allowedLabels -and [string]$after.Config.Labels.($property.Name) -ne [string]$property.Value) {
            throw "offline container commit changed inherited label: $($property.Name)"
        }
    }
}

function New-RebasedImageFromContainer(
    [string]$StageTarget,
    [System.Collections.IDictionary]$Baseline,
    [string]$ContextRoot,
    [string]$Component,
    [string]$WheelPattern,
    [string]$EntrypointSource,
    [string]$EntrypointTarget,
    [string]$Distribution,
    [string]$SourceManifest,
    [string]$TransactionId,
    [string]$RuntimeEnvSource = '',
    [string]$RuntimeEnvTarget = ''
) {
    $container = "remote-ops-p2-003-rebase-$Component-$TransactionId"
    $containerCreated = $false
    $containerId = $null
    $workspace = "/workspace/$Component"
    $componentRoot = Join-Path $ContextRoot $Component
    $wheel = @(Get-ChildItem -LiteralPath (Join-Path $ContextRoot '.offline-rebase') -Filter $WheelPattern)
    if ($wheel.Count -ne 1) { throw "offline rebase wheel is not unique: $Component" }
    $containerWheel = "/tmp/remote-ops-rebase/$($wheel[0].Name)"
    $manifestPath = Join-Path (Join-Path $ContextRoot '.offline-rebase') $SourceManifest
    $verifier = Join-Path $ContextRoot 'deploy/p2-003/scripts/verify-offline-rebase.py'
    $fe01221PreflightPath = Join-Path $ContextRoot 'deploy/p2-003/scripts/fe012-21-contract-preflight.sh'
    $containerPreflight = '/tmp/remote-ops-rebase/fe012-21-contract-preflight.sh'
    $installedPreflight = '/usr/local/bin/fe012-21-contract-preflight'
    if (-not (Test-Path -LiteralPath $fe01221PreflightPath -PathType Leaf)) {
        throw 'FE-012-21 contract preflight is missing from the frozen source context'
    }
    $entrypoint = Join-Path $ContextRoot $EntrypointSource
    $runtimeEnv = $null
    if (-not [string]::IsNullOrWhiteSpace($RuntimeEnvSource)) {
        $runtimeEnv = Join-Path $ContextRoot $RuntimeEnvSource
        if (-not (Test-Path -LiteralPath $runtimeEnv -PathType Leaf)) { throw "runtime environment helper is missing: $RuntimeEnvSource" }
    }
    try {
        $createOutput = (Run 'docker' @('create', '--network', 'none', '--name', $container, '--entrypoint', '/bin/sh', $Baseline.id, '-c', 'while :; do sleep 3600; done') | Out-String).Trim()
        $containerCreated = $true
        $containerId = $createOutput.Trim()
        if ($containerId -notmatch '^[0-9a-fA-F]{64}$') {
            throw 'docker create did not return a full immutable container ID'
        }
        Run 'docker' @('start', $containerId) | Out-Null
        Run 'docker' @('exec', $containerId, '/bin/sh', '-ceu', 'rm -rf /tmp/remote-ops-rebase && mkdir -p /tmp/remote-ops-rebase/component')
        Run 'docker' @('cp', "$componentRoot/.", ($containerId + ':/tmp/remote-ops-rebase/component'))
        Run 'docker' @('cp', $wheel[0].FullName, ($containerId + ":$containerWheel"))
        Run 'docker' @('cp', $manifestPath, ($containerId + ':/tmp/remote-ops-rebase/source-manifest.json'))
        Run 'docker' @('cp', $verifier, ($containerId + ':/tmp/remote-ops-rebase/verify-offline-rebase.py'))
        Run 'docker' @('cp', $fe01221PreflightPath, ($containerId + ':' + $containerPreflight))
        Run 'docker' @('cp', $entrypoint, ($containerId + ':/tmp/remote-ops-rebase/entrypoint'))
        if ($null -ne $runtimeEnv) {
            Run 'docker' @('cp', $runtimeEnv, ($containerId + ':/tmp/remote-ops-rebase/runtime-env'))
        }
        $runtimeEnvInstall = ''
        if (-not [string]::IsNullOrWhiteSpace($RuntimeEnvTarget)) {
            if ($null -eq $runtimeEnv) { throw 'runtime environment target was provided without a source' }
            $runtimeEnvInstall = "cp /tmp/remote-ops-rebase/runtime-env '$RuntimeEnvTarget'`nchmod 0555 '$RuntimeEnvTarget'"
        }
        $runtimeEnvVerify = ''
        if (-not [string]::IsNullOrWhiteSpace($RuntimeEnvTarget)) {
            $runtimeEnvVerify = " --runtime-env '$RuntimeEnvTarget'"
        }
        $preflightInstall = "rm -f '$installedPreflight'`ncp '$containerPreflight' '$installedPreflight'`nchmod 0555 '$installedPreflight'"
        $install = @"
cd /
python -m pip uninstall --yes '$Distribution'
rm -rf '$workspace'
mkdir -p '$workspace' /usr/local/lib/remote-ops /usr/local/share/remote-ops
cp -a /tmp/remote-ops-rebase/component/. '$workspace/'
rm -rf '$workspace'/app/__pycache__ '$workspace'/alembic/__pycache__
find '$workspace' -type d -name __pycache__ -prune -exec rm -rf '{}' +
find '$workspace' -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
$preflightInstall
rm -f '$EntrypointTarget'
cp /tmp/remote-ops-rebase/entrypoint '$EntrypointTarget'
chmod 0555 '$EntrypointTarget'
$runtimeEnvInstall
cp /tmp/remote-ops-rebase/verify-offline-rebase.py /usr/local/lib/remote-ops/verify-offline-rebase.py
cp /tmp/remote-ops-rebase/source-manifest.json /usr/local/share/remote-ops/$SourceManifest
if test -f '$workspace/app/auth/directory.py'; then
  python -m pip install --force-reinstall --no-deps --no-index --require-hashes --find-links '$workspace/ldap-wheelhouse' -r '$workspace/ldap-dependencies.lock'
fi
python -m pip install --force-reinstall --no-deps --no-index '$containerWheel'
python /usr/local/lib/remote-ops/verify-offline-rebase.py --project-root '$workspace' --manifest '/usr/local/share/remote-ops/$SourceManifest' --entrypoint '$EntrypointTarget' --distribution '$Distribution' --fe01221-preflight '$installedPreflight'$runtimeEnvVerify
rm -rf /tmp/remote-ops-rebase
"@
        $install = Normalize-ContainerScript $install
        Run 'docker' @('exec', $containerId, '/bin/sh', '-ceu', $install)
        Run 'docker' @(
            'commit', '--pause=true',
            '--change', "WORKDIR $workspace",
            '--change', (New-P2DockerJsonArrayChange -Instruction ENTRYPOINT -Values @($EntrypointTarget)),
            '--change', 'CMD []',
            '--change', "LABEL org.opencontainers.image.revision=$SourceCommit",
            '--change', 'LABEL com.remoteops.build.mode=offline-rebase',
            '--change', "LABEL com.remoteops.build.baseline.image-id=$($Baseline.id)",
            '--change', "LABEL com.remoteops.build.baseline.revision=$($Baseline.original_revision)",
            '--change', "LABEL com.remoteops.build.baseline.reference=$($Baseline.reference)",
            $containerId, $StageTarget
        ) | Out-Null
        Assert-CommittedConfig $StageTarget $Baseline $workspace $EntrypointTarget
    }
    finally {
        if ($containerCreated) {
            $previousPreference = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            $cleanupExitCode = 1
            try {
                $cleanupOutput = (& docker @('container', 'rm', '-f', $containerId) 2>&1 | Out-String).Trim()
                $cleanupExitCode = $LASTEXITCODE
            }
            finally { $ErrorActionPreference = $previousPreference }
            if ($cleanupExitCode -ne 0) {
                [Console]::WriteLine('BLOCKED_CODE=REBASE_CONTAINER_CLEANUP_FAILED')
                throw "BLOCKED: offline rebase container cleanup failed: $containerId"
            }
        }
    }
}

function Invoke-TestFailure([string]$Point) {
    if ($env:REMOTE_OPS_OFFLINE_REBASE_TEST_HOOKS -eq 'enabled' -and
        $env:REMOTE_OPS_OFFLINE_REBASE_FAIL_AT -eq $Point) {
        throw "injected offline rebase failure: $Point"
    }
}

function Get-OptionalImageId([string]$Image) {
    if (-not (Test-ImagePresent $Image)) { return $null }
    return [string](Get-ImageInspect $Image).Id
}

function Restore-TargetTag([string]$Target, [string]$PreviousId, [string]$NewId) {
    $current = Inspect-TargetTag $Target
    if ($current.State -eq 'ERROR' -or $current.State -eq 'INVALID') {
        Throw-TargetTagBlocked 'DOCKER_TAG_RECHECK_FAILED' `
            "unable to inspect target tag during rollback: $Target"
    }
    if ($current.State -eq 'PRESENT' -and $current.Id -ne $NewId) {
        Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
            "refusing to overwrite externally changed target tag during rollback: $Target"
    }
    if ($current.State -eq 'PRESENT') {
        try { Run 'docker' @('image', 'rm', $Target) | Out-Null }
        catch {
            Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
                "target tag removal during rollback failed: $Target"
        }
        $afterRemove = Inspect-TargetTag $Target
        if ($afterRemove.State -ne 'ABSENT') {
            $code = if ($afterRemove.State -eq 'ERROR' -or $afterRemove.State -eq 'INVALID') {
                'DOCKER_TAG_RECHECK_FAILED'
            }
            else { 'DOCKER_TAG_EXTERNAL_REPLACEMENT' }
            Throw-TargetTagBlocked $code "target tag was not removed during rollback: $Target"
        }
    }
    if (-not [string]::IsNullOrWhiteSpace($PreviousId)) {
        Run 'docker' @('image', 'tag', $PreviousId, $Target) | Out-Null
    }
}

function Assert-TargetUnchanged([string]$Target, [string]$PreviousId, [string]$Point) {
    $current = Inspect-TargetTag $Target
    if ($current.State -eq 'ERROR' -or $current.State -eq 'INVALID') {
        Throw-TargetTagBlocked 'DOCKER_TAG_RECHECK_FAILED' `
            "unable to inspect stable target tag at ${Point}: $Target"
    }
    if ([string]::IsNullOrWhiteSpace($PreviousId)) {
        if ($current.State -eq 'PRESENT') {
            Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
                "stable target was published before $Point completed: $Target"
        }
    }
    elseif ($current.State -eq 'ABSENT' -or $current.Id -ne $PreviousId) {
        Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
            "stable target changed before $Point completed: $Target"
    }
}

function Publish-TargetTag(
    [string]$StageTarget,
    [string]$Target,
    [string]$ExpectedId,
    [string]$PreviousId,
    [ref]$Published
) {
    $Published.Value = $false
    Assert-TargetTagAbsent $Target
    Assert-TargetUnchanged $Target $PreviousId 'stable tag publish'
    try {
        Run 'docker' @('image', 'tag', $StageTarget, $Target) | Out-Null
        # Record publication before the post-tag inspect so a later recheck
        # failure still enters the transaction's controlled rollback path.
        $Published.Value = $true
    }
    catch {
        Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
            "stable target publication failed or raced with an external tag operation: $Target"
    }
    $observedTarget = Inspect-TargetTag $Target
    [Console]::WriteLine("DIAGNOSTIC_TARGET_TAG target=$Target state=$($observedTarget.State) expected=$ExpectedId actual=$($observedTarget.Id)")
    if ($observedTarget.State -eq 'ERROR' -or $observedTarget.State -eq 'INVALID') {
        Throw-TargetTagBlocked 'DOCKER_TAG_RECHECK_FAILED' `
            "stable target publication could not be rechecked: $Target"
    }
    if ($observedTarget.State -ne 'PRESENT' -or $observedTarget.Id -ne $ExpectedId) {
        Throw-TargetTagBlocked 'DOCKER_TAG_EXTERNAL_REPLACEMENT' `
            "stable target publication was externally changed: $Target (expected $ExpectedId, actual $($observedTarget.Id))"
    }
    return $true
}

$frontendToolchain = $null
if ($IncludeFrontend) {
    $frontendToolchain = Resolve-FrontendToolchain -WindowsHost (Test-FrontendWindowsHost)
}
$apiTarget = "remote-ops/api:$ImageTag"
$gatewayTarget = "remote-ops/gateway:$ImageTag"
$frontendTarget = "remote-ops/frontend:$ImageTag"
$finalTargets = @($apiTarget, $gatewayTarget)
if ($IncludeFrontend) { $finalTargets += $frontendTarget }
$outputDirectoryLockPath = Get-OutputDirectoryLockPath $out
$builderLockPath = $outputDirectoryLockPath
$builderLock = $null
$builderLockOwned = $false
$transactionId = [guid]::NewGuid().ToString('N')
$apiStageTarget = "remote-ops/api:p2-003-stage-$transactionId"
$gatewayStageTarget = "remote-ops/gateway:p2-003-stage-$transactionId"
$frontendStageTarget = "remote-ops/frontend:p2-003-stage-$transactionId"
$outParent = Split-Path -Parent $out
$outLeaf = Split-Path -Leaf $out
$stagingOut = Join-Path $outParent (".$outLeaf.stage-$transactionId")
$backupOut = Join-Path $outParent (".$outLeaf.backup-$transactionId")
# The staging output owner marker is removed only after a successful transfer
# into the requested output directory.
$stagingOutMarkerName = ".remote-ops-p2-003-owner-$transactionId"
# The backup output owner marker protects the moved pre-existing output until
# it is restored or safely discarded after publication.
$backupOutMarkerName = ".remote-ops-p2-003-owner-$transactionId"
$stagingOutLeaf = Split-Path -Leaf $stagingOut
$backupOutLeaf = Split-Path -Leaf $backupOut
$buildMode = 'online'
$apiBaseline = $null
$gatewayBaseline = $null
$temporary = $null
# Final tags are an explicit no-clobber boundary.  Keep null previous IDs so
# any tag that appears after the initial preflight fails the unchanged checks;
# rollback therefore removes only a tag published by this transaction and
# never re-tags an older image.
$apiPreviousId = $null
$gatewayPreviousId = $null
$frontendPreviousId = $null
$apiNewId = $null
$gatewayNewId = $null
$frontendNewId = $null
$apiTargetPublished = $false
$gatewayTargetPublished = $false
$frontendTargetPublished = $false
$outputPublished = $false
$success = $false
$primaryError = $null
$cleanupFailures = New-Object System.Collections.ArrayList
$stagingOutOwned = $false
$stagingOutMarkerCreated = $false
$backupOutOwned = $false
$backupOutMarkerCreated = $false
try {
    $builderLock = Enter-OfflineImageBuilderLock $builderLockPath
    $builderLockOwned = $true
    Write-Output 'CHECK: offline-image-builder-lock=PASS'
    foreach ($target in $finalTargets) {
        Assert-TargetTagAbsent $target
    }
    Assert-TargetTagAbsent $apiStageTarget
    Assert-TargetTagAbsent $gatewayStageTarget
    if ($IncludeFrontend) { Assert-TargetTagAbsent $frontendStageTarget }
    New-Item -ItemType Directory -Force -Path $outParent | Out-Null
    Assert-OfflinePathHasNoReparse $outParent
    Assert-OfflineTransactionPathAvailable $stagingOut $outParent $stagingOutLeaf
    Assert-OfflineTransactionPathAvailable $backupOut $outParent $backupOutLeaf
    New-Item -ItemType Directory -Path $stagingOut -ErrorAction Stop | Out-Null
    $stagingOutOwned = $true
    Assert-OfflineTransactionDirectorySafe $stagingOut $outParent $stagingOutLeaf $stagingOutMarkerName $transactionId 'staging' -RequireMarker:$false
    New-OfflineTransactionOwnerMarker $stagingOut $stagingOutMarkerName $transactionId 'staging'
    $stagingOutMarkerCreated = $true
    Assert-OfflineTransactionDirectorySafe $stagingOut $outParent $stagingOutLeaf $stagingOutMarkerName $transactionId 'staging'
    if ($IncludeFrontend) { Ensure-FrontendBaseImage }
    if ($OfflineRebase) {
        $buildMode = 'offline-rebase'
        $apiBaseline = Resolve-Baseline $ApiBaselineImage $apiTarget
        $gatewayBaseline = Resolve-Baseline $GatewayBaselineImage $gatewayTarget
        $temporary = New-OfflineRebaseContext $apiBaseline $gatewayBaseline
        New-RebasedImageFromContainer $apiStageTarget $apiBaseline $temporary.context 'backend' `
            'remote_ops_platform_backend-*.whl' 'deploy/p2-003/scripts/app-entrypoint.sh' `
            '/usr/local/bin/remote-ops-app-entrypoint' 'remote-ops-platform-backend' `
            'backend-source-manifest.json' $transactionId `
            'deploy/p2-003/scripts/runtime-env.sh' '/usr/local/bin/remote-ops-runtime-env'
        $apiNewId = Capture-StagingImageId $apiStageTarget
        Invoke-TestFailure 'before-gateway-build'
        New-RebasedImageFromContainer $gatewayStageTarget $gatewayBaseline $temporary.context 'gateway' `
            'remote_ops_guacamole_gateway-*.whl' 'deploy/p2-003/scripts/gateway-entrypoint.sh' `
            '/usr/local/bin/remote-ops-gateway-entrypoint' 'remote-ops-guacamole-gateway' `
            'gateway-source-manifest.json' $transactionId
        $gatewayNewId = Capture-StagingImageId $gatewayStageTarget
        Invoke-TestFailure 'during-validation'
        Assert-RebasedImage $apiStageTarget $apiBaseline '/workspace/backend' '/usr/local/share/remote-ops/backend-source-manifest.json' '/usr/local/bin/remote-ops-app-entrypoint' 'remote-ops-platform-backend' '/usr/local/bin/remote-ops-runtime-env'
        Assert-RebasedImage $gatewayStageTarget $gatewayBaseline '/workspace/gateway' '/usr/local/share/remote-ops/gateway-source-manifest.json' '/usr/local/bin/remote-ops-gateway-entrypoint' 'remote-ops-guacamole-gateway'
        if ($IncludeFrontend) { Build-FrontendAssets $temporary.context $frontendToolchain }
    }
    else {
        $temporary = New-P2FrozenSourceContext -Repository $repo -SourceCommit $SourceCommit
        $contextRoot = $temporary.context
        Run 'docker' @('buildx','build','--platform','linux/amd64','--file',(Join-Path $contextRoot 'deploy/p2-003/Dockerfile.app'),'--build-arg',"SOURCE_COMMIT=$SourceCommit",'--tag',$apiStageTarget,'--load',$contextRoot)
        $apiNewId = Capture-StagingImageId $apiStageTarget
        Invoke-TestFailure 'before-gateway-build'
        Run 'docker' @('buildx','build','--platform','linux/amd64','--file',(Join-Path $contextRoot 'deploy/p2-003/Dockerfile.gateway'),'--build-arg',"SOURCE_COMMIT=$SourceCommit",'--tag',$gatewayStageTarget,'--load',$contextRoot)
        $gatewayNewId = Capture-StagingImageId $gatewayStageTarget
        Invoke-TestFailure 'during-validation'
        if ($IncludeFrontend) { Build-FrontendAssets $contextRoot $frontendToolchain }
    }

    if ($IncludeFrontend) {
        $frontendContext = Join-Path $temporary.context 'frontend'
        # build_mode records construction strategy, not network access. The
        # frontend is always a direct frozen-source build (never an image
        # rebase); --network none below independently enforces offline Docker.
        $frontendBuildMode = 'online'
        $frontendBuildArguments = @('buildx','build','--platform','linux/amd64')
        if ($OfflineRebase) { $frontendBuildArguments += @('--network','none') }
        $frontendBuildArguments += @(
            '--file',(Join-Path $frontendContext 'Dockerfile'),
            '--build-arg',"SOURCE_COMMIT=$SourceCommit",
            '--build-arg',"BUILD_MODE=$frontendBuildMode",
            '--tag',$frontendStageTarget,'--load',$frontendContext
        )
        Run 'docker' $frontendBuildArguments
        $frontendNewId = Capture-StagingImageId $frontendStageTarget
        Invoke-TestFailure 'after-frontend-build'
    }

    $stageImages = @($apiStageTarget, $gatewayStageTarget)
    if ($IncludeFrontend) { $stageImages += $frontendStageTarget }
    foreach ($stageImage in $stageImages) {
        $stageInspect = Get-ImageInspect $stageImage
        if ([string]$stageInspect.Architecture -ne 'amd64' -or [string]$stageInspect.Os -ne 'linux') {
            throw "custom image is not linux/amd64: $stageImage"
        }
        if ([string]$stageInspect.Config.Labels.'org.opencontainers.image.revision' -ne $SourceCommit) {
            throw "custom image source label mismatch: $stageImage"
        }
        $expectedMode = if ($IncludeFrontend -and $stageImage -eq $frontendStageTarget) { $frontendBuildMode } else { $buildMode }
        if ([string]$stageInspect.Config.Labels.'com.remoteops.build.mode' -ne $expectedMode) {
            throw "custom image build mode label mismatch: $stageImage"
        }
    }
    $officialImages = @(
        'mysql:8.4',
        'mysql:8.0',
        'guacamole/guacamole:1.6.0',
        'guacamole/guacd:1.6.0'
    )
    if ($IncludeFrontend) { $officialImages += 'nginx:1.27-alpine' }
    foreach ($image in $officialImages) {
        if ($ForcePull -or -not (Test-ImagePresent $image)) {
            if ($NoPull) { throw "required image is not present locally: $image" }
            Run 'docker' @('pull','--platform','linux/amd64',$image)
        }
        if (-not (Test-ImagePresent $image)) { throw "required image is unavailable after pull: $image" }
        $inspect = Get-ImageInspect $image
        if ([string]$inspect.Architecture -ne 'amd64' -or [string]$inspect.Os -ne 'linux') {
            throw "image is not linux/amd64: $image"
        }
    }

    $imagePlans = @(
        [pscustomobject]@{ source = $apiNewId; image = $apiTarget; untagged = $true },
        [pscustomobject]@{ source = $gatewayNewId; image = $gatewayTarget; untagged = $true }
    ) + @($officialImages | ForEach-Object { [pscustomobject]@{ source = $_; image = $_; untagged = $false } })
    if ($IncludeFrontend) {
        $imagePlans = @(
            [pscustomobject]@{ source = $apiNewId; image = $apiTarget; untagged = $true },
            [pscustomobject]@{ source = $gatewayNewId; image = $gatewayTarget; untagged = $true },
            [pscustomobject]@{ source = $frontendNewId; image = $frontendTarget; untagged = $true }
        ) + @($officialImages | ForEach-Object { [pscustomobject]@{ source = $_; image = $_; untagged = $false } })
    }
    $saveIndex = 0
    foreach ($plan in $imagePlans) {
        $safe = $plan.image.Replace('/','_').Replace(':','_')
        $archivePath = Join-Path $stagingOut "$safe-linux-amd64.tar"
        Run 'docker' @('save','--output',$archivePath,$plan.source)
        if ($plan.untagged) {
            # Image-ID saves intentionally avoid inheriting any developer tag.
            # Docker 29 emits an OCI index as well as manifest.json; the
            # rewriter binds the final RepoTag into both references before the
            # archive is recorded in the Manifest.
            Run 'python' @((Join-Path $repo 'tools/rewrite-docker-archive-tag.py'), '--archive', $archivePath, '--tag', $plan.image) | Out-Null
        }
        $saveIndex += 1
        if ($saveIndex -eq 1) {
            Assert-TargetUnchanged $apiTarget $apiPreviousId 'image save'
            Assert-TargetUnchanged $gatewayTarget $gatewayPreviousId 'image save'
            if ($IncludeFrontend) { Assert-TargetUnchanged $frontendTarget $frontendPreviousId 'image save' }
            Invoke-TestFailure 'during-save'
        }
    }

    $manifest = @()
    foreach ($plan in $imagePlans) {
        $image = [string]$plan.image
        $inspect = Get-ImageInspect ([string]$plan.source)
        $repoDigest = @($inspect.RepoDigests) | Select-Object -First 1
        $entryBuildMode = 'official'
        $baselineId = ''
        $baselineRevision = ''
        $baselineReference = ''
        if ($image -like 'remote-ops/*') {
            $imageSource = [string]$inspect.Config.Labels.'org.opencontainers.image.revision'
            if ($imageSource -ne $SourceCommit) { throw "custom image source label mismatch: $image ($imageSource)" }
            $entryBuildMode = if ($image -eq $frontendTarget) { $frontendBuildMode } else { $buildMode }
            if ($image -eq $apiTarget -and $null -ne $apiBaseline) {
                $baselineId = $apiBaseline.id
                $baselineRevision = $apiBaseline.original_revision
                $baselineReference = $apiBaseline.reference
            }
            if ($image -eq $gatewayTarget -and $null -ne $gatewayBaseline) {
                $baselineId = $gatewayBaseline.id
                $baselineRevision = $gatewayBaseline.original_revision
                $baselineReference = $gatewayBaseline.reference
            }
        }
        else {
            $imageSource = [string]$repoDigest
            if ([string]::IsNullOrWhiteSpace($imageSource)) { throw "official image has no immutable repo digest: $image" }
        }
        $safe = $image.Replace('/','_').Replace(':','_')
        $archivePath = Join-Path $stagingOut "$safe-linux-amd64.tar"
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
            baseline_reference = $baselineReference
            archive = (Split-Path $archivePath -Leaf)
            sha256 = $sha
        }
    }
    $manifestPath = Join-Path $stagingOut 'MANIFEST.json'
    $utf8NoBom = New-Object Text.UTF8Encoding($false)
    $manifestJson = ($manifest | ConvertTo-Json -Depth 5).Replace("`r`n", "`n")
    [IO.File]::WriteAllText($manifestPath, $manifestJson + "`n", $utf8NoBom)
    $manifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $manifestPath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $stagingOut 'MANIFEST.sha256'), "$manifestSha  MANIFEST.json`n", [Text.Encoding]::ASCII)
    $archiveLines = foreach ($entry in $manifest) { "$($entry.sha256)  $($entry.archive)" }
    [IO.File]::WriteAllText((Join-Path $stagingOut 'ARCHIVES.sha256'), (($archiveLines -join "`n") + "`n"), [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $stagingOut 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)
    Assert-TargetUnchanged $apiTarget $apiPreviousId 'Manifest generation'
    Assert-TargetUnchanged $gatewayTarget $gatewayPreviousId 'Manifest generation'
    if ($IncludeFrontend) { Assert-TargetUnchanged $frontendTarget $frontendPreviousId 'Manifest generation' }
    Invoke-TestFailure 'during-manifest'

    # Publish stable business tags only after all image saves and provenance
    # artifacts are complete.  Each publication is tracked independently so a
    # failure between the two tag operations restores only what changed.  The
    # absent/unchanged checks are repeated immediately before each publication
    # to narrow the daemon race window.
    Publish-TargetTag $apiStageTarget $apiTarget $apiNewId $apiPreviousId ([ref]$apiTargetPublished)
    Publish-TargetTag $gatewayStageTarget $gatewayTarget $gatewayNewId $gatewayPreviousId ([ref]$gatewayTargetPublished)

    if ($IncludeFrontend) {
        Publish-TargetTag $frontendStageTarget $frontendTarget $frontendNewId $frontendPreviousId ([ref]$frontendTargetPublished)
    }

    try {
        if (Test-Path -LiteralPath $out) {
            Assert-OfflinePathHasNoReparse $out
            $existingOutput = Get-Item -LiteralPath $out -Force -ErrorAction Stop
            if (-not $existingOutput.PSIsContainer -or
                (($existingOutput.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
                throw "existing output directory is not safe to move: $out"
            }
            Assert-OfflineOutputTreeSafe $existingOutput
            Assert-OfflineTransactionPathAvailable $backupOut $outParent $backupOutLeaf
            Move-Item -LiteralPath $out -Destination $backupOut -ErrorAction Stop
            $backupOutOwned = $true
            try {
                New-OfflineTransactionOwnerMarker $backupOut $backupOutMarkerName $transactionId 'backup'
                $backupOutMarkerCreated = $true
            }
            catch {
                throw "backup output owner marker creation failed: $($_.Exception.Message)"
            }
        }
        Assert-OfflineTransactionDirectorySafe $stagingOut $outParent $stagingOutLeaf $stagingOutMarkerName $transactionId 'staging'
        Move-Item -LiteralPath $stagingOut -Destination $out -ErrorAction Stop
        $stagingOutOwned = $false
        $outputPublished = $true
        Remove-TransferredOfflineTransactionMarker $out $stagingOutMarkerName $stagingOut $transactionId 'staging'
    }
    catch {
        $publishError = $_
        try {
            if (-not $outputPublished -and $backupOutOwned) {
                Restore-OwnedOfflineTransactionDirectory $backupOut $outParent $backupOutLeaf `
                    $backupOutMarkerName $transactionId 'backup' $backupOutMarkerCreated $out
                $backupOutOwned = $false
            }
        }
        catch {
            Write-Output 'BLOCKED_CODE=OUTPUT_BACKUP_RESTORE_FAILED'
            [void]$cleanupFailures.Add("OUTPUT_BACKUP_RESTORE_FAILED: ${backupOut}: $($_.Exception.Message)")
        }
        if ($outputPublished) {
            Write-Output 'BLOCKED_CODE=OUTPUT_PUBLISHED_MARKER_CLEANUP_FAILED'
            [void]$cleanupFailures.Add("OUTPUT_PUBLISHED_MARKER_CLEANUP_FAILED: ${out}: $($publishError.Exception.Message)")
        }
        throw $publishError
    }
    # The stable tags and published output are now committed.  Keep them in
    # place if post-publish cleanup fails so the output remains available for
    # a controlled rollback instead of being removed by the failure path.
    $success = $true
    try {
        if ($backupOutOwned) {
            Remove-OwnedOfflineTransactionDirectory $backupOut $outParent $backupOutLeaf `
                $backupOutMarkerName $transactionId 'backup' $true $backupOutMarkerCreated
            $backupOutOwned = $false
        }
    }
    catch {
        Write-Output 'BLOCKED_CODE=OUTPUT_BACKUP_CLEANUP_FAILED'
        throw "BLOCKED: published output is retained for rollback; old output backup cleanup failed: $backupOut"
    }
}
catch {
    $primaryError = $_
    throw
}
finally {
    if (-not $success -and $apiTargetPublished) {
        try { Restore-TargetTag $apiTarget $apiPreviousId $apiNewId }
        catch {
            Write-Output 'BLOCKED_CODE=API_TARGET_ROLLBACK_FAILED'
            [void]$cleanupFailures.Add("API_TARGET_ROLLBACK_FAILED: $($_.Exception.Message)")
        }
    }
    if (-not $success -and $gatewayTargetPublished) {
        try { Restore-TargetTag $gatewayTarget $gatewayPreviousId $gatewayNewId }
        catch {
            Write-Output 'BLOCKED_CODE=GATEWAY_TARGET_ROLLBACK_FAILED'
            [void]$cleanupFailures.Add("GATEWAY_TARGET_ROLLBACK_FAILED: $($_.Exception.Message)")
        }
    }
    if (-not $success -and $frontendTargetPublished) {
        try { Restore-TargetTag $frontendTarget $frontendPreviousId $frontendNewId }
        catch {
            Write-Output 'BLOCKED_CODE=FRONTEND_TARGET_ROLLBACK_FAILED'
            [void]$cleanupFailures.Add("FRONTEND_TARGET_ROLLBACK_FAILED: $($_.Exception.Message)")
        }
    }
    $stageImages = @(
        [pscustomobject]@{ target = $apiStageTarget; expectedId = $apiNewId },
        [pscustomobject]@{ target = $gatewayStageTarget; expectedId = $gatewayNewId }
    )
    if ($IncludeFrontend) { $stageImages += [pscustomobject]@{ target = $frontendStageTarget; expectedId = $frontendNewId } }
    foreach ($stageImage in $stageImages) {
        try {
            Remove-OwnedStageImage $stageImage.target $stageImage.expectedId
        }
        catch {
            Write-Output 'BLOCKED_CODE=STAGING_IMAGE_CLEANUP_FAILED'
            [void]$cleanupFailures.Add("STAGING_IMAGE_CLEANUP_FAILED: $($stageImage.target): $($_.Exception.Message)")
        }
    }
    try {
        if ($stagingOutOwned) {
            Remove-OwnedOfflineTransactionDirectory $stagingOut $outParent $stagingOutLeaf `
                $stagingOutMarkerName $transactionId 'staging' $true $stagingOutMarkerCreated
            $stagingOutOwned = $false
        }
    }
    catch {
        Write-Output 'BLOCKED_CODE=STAGING_OUTPUT_CLEANUP_FAILED'
        [void]$cleanupFailures.Add("STAGING_OUTPUT_CLEANUP_FAILED: ${stagingOut}: $($_.Exception.Message)")
    }
    try {
        if (-not $outputPublished -and $backupOutOwned) {
            Restore-OwnedOfflineTransactionDirectory $backupOut $outParent $backupOutLeaf `
                $backupOutMarkerName $transactionId 'backup' $backupOutMarkerCreated $out
            $backupOutOwned = $false
        }
    }
    catch {
        Write-Output 'BLOCKED_CODE=OUTPUT_BACKUP_RESTORE_FAILED'
        [void]$cleanupFailures.Add("OUTPUT_BACKUP_RESTORE_FAILED: ${backupOut}: $($_.Exception.Message)")
    }
    try {
        if ($null -ne $temporary) {
            Remove-OwnedOfflineRebaseContext ([string]$temporary.root)
        }
    }
    catch {
        Write-Output 'BLOCKED_CODE=TEMPORARY_CONTEXT_CLEANUP_FAILED'
        [void]$cleanupFailures.Add("TEMPORARY_CONTEXT_CLEANUP_FAILED: $($temporary.root): $($_.Exception.Message)")
    }
    if ($builderLockOwned -and $null -ne $builderLock) {
        try {
            $builderLock.Dispose()
            $builderLock = $null
            $builderLockOwned = $false
        }
        catch {
            Write-Output 'BLOCKED_CODE=OFFLINE_IMAGE_BUILDER_LOCK_RELEASE_FAILED'
            [void]$cleanupFailures.Add("OFFLINE_IMAGE_BUILDER_LOCK_RELEASE_FAILED: $($_.Exception.Message)")
        }
    }
    if ($cleanupFailures.Count -gt 0) {
        $primaryMessage = ''
        if ($null -ne $primaryError) { $primaryMessage = "; primary failure: $($primaryError.Exception.Message)" }
        if ($outputPublished) {
            throw "BLOCKED offline image transaction cleanup failed; published output is retained for rollback${primaryMessage}: $($cleanupFailures -join '; ')"
        }
        throw "BLOCKED offline image transaction cleanup failed${primaryMessage}: $($cleanupFailures -join '; ')"
    }
}

if ($success) {
    Write-Output 'RESULT: PASS'
    Write-Output "OUTPUT: $out"
    Write-Output "SOURCE-COMMIT: $SourceCommit"
    Write-Output "BUILD-MODE: $buildMode"
}
