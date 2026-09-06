Set-StrictMode -Version Latest

function Get-P2PackageRelevantWorktreeChanges {
    param([Parameter(Mandatory = $true)] [string]$Repository)

    $rows = @(git -c core.quotepath=false -C $Repository status --porcelain=v1 --untracked-files=all)
    if ($LASTEXITCODE -ne 0) { throw 'unable to inspect source worktree' }
    return @($rows | Where-Object {
        $line = [string]$_
        if ($line.Length -lt 4) { return $false }
        $path = $line.Substring(3).Replace('\', '/')
        return (
            $path -ne 'skills-lock.json' -and
            $path -notlike '.agents/*' -and
            $path -notlike 'evidence/*'
        )
    })
}

function Assert-P2FrozenSource {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit
    )

    if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') {
        throw 'SourceCommit must be a full 40-character commit SHA'
    }
    $head = (git -C $Repository rev-parse HEAD).Trim().ToLowerInvariant()
    if ($LASTEXITCODE -ne 0 -or $head -notmatch '^[0-9a-f]{40}$') {
        throw 'unable to resolve repository HEAD'
    }
    if ($head -ne $SourceCommit.ToLowerInvariant()) {
        throw 'repository HEAD does not match SourceCommit'
    }
    $changes = @(Get-P2PackageRelevantWorktreeChanges -Repository $Repository)
    if ($changes.Count -ne 0) {
        throw "package-related worktree changes are present: $($changes -join '; ')"
    }
}

function Get-P2FrozenSourceOwnerMarker([string]$Root) {
    $fullRoot = [IO.Path]::GetFullPath($Root)
    return "p2-frozen-source-context-v1`n$($fullRoot.ToLowerInvariant())`n"
}

function Assert-P2FrozenSourceDirectorySafe([string]$Path, [string]$Description) {
    $item = Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    if (-not $item.PSIsContainer -or
        (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "frozen source $Description is not a safe directory: $Path"
    }
}

function Write-P2FrozenSourceOwnerMarker([string]$Path, [string]$Root) {
    $encoding = New-Object Text.UTF8Encoding($false)
    $bytes = $encoding.GetBytes((Get-P2FrozenSourceOwnerMarker $Root))
    $handle = $null
    try {
        $handle = [IO.File]::Open(
            $Path,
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

function Assert-P2FrozenSourceTreeSafe([IO.DirectoryInfo]$Directory) {
    foreach ($entry in $Directory.EnumerateFileSystemInfos()) {
        if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "refusing to remove reparse point inside frozen source context: $($entry.FullName)"
        }
        if ($entry -is [IO.DirectoryInfo]) {
            Assert-P2FrozenSourceTreeSafe $entry
        }
    }
}

function Remove-OwnedP2FrozenSourceContext {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Root,
        [bool]$MarkerCreated = $true
    )

    if ([string]::IsNullOrWhiteSpace($Root)) { throw 'frozen source context root is empty' }
    $fullRoot = [IO.Path]::GetFullPath($Root)
    if ($fullRoot.Length -gt 3) { $fullRoot = $fullRoot.TrimEnd([char[]]@('\', '/')) }
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
    if ($tempRoot.Length -gt 3) { $tempRoot = $tempRoot.TrimEnd([char[]]@('\', '/')) }
    $prefix = [IO.Path]::Combine($tempRoot, 'p2-frozen-source-context-')
    $leaf = Split-Path -Leaf $fullRoot
    if (-not $fullRoot.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
        $leaf -notmatch '^p2-frozen-source-context-[0-9a-f]{32}$') {
        throw "refusing to remove unowned frozen source context root: $Root"
    }
    if (-not (Test-Path -LiteralPath $fullRoot)) { return }

    $rootItem = Get-Item -LiteralPath $fullRoot -Force -ErrorAction Stop
    if (-not $rootItem.PSIsContainer -or
        (($rootItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "refusing to remove non-directory or reparse frozen source context root: $Root"
    }
    if ($MarkerCreated) {
        $marker = Join-Path $fullRoot '.p2-frozen-source-owner'
        $markerItem = Get-Item -LiteralPath $marker -Force -ErrorAction Stop
        if ($markerItem.PSIsContainer -or
            (($markerItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            throw "refusing to remove invalid frozen source ownership marker: $marker"
        }
        if ([IO.File]::ReadAllText($marker) -ne (Get-P2FrozenSourceOwnerMarker $fullRoot)) {
            throw "frozen source ownership marker does not match context root: $Root"
        }
    }
    Assert-P2FrozenSourceTreeSafe $rootItem
    Remove-Item -LiteralPath $fullRoot -Recurse -Force -ErrorAction Stop
    if (Test-Path -LiteralPath $fullRoot) {
        throw "frozen source context cleanup verification failed: $Root"
    }
}

function New-P2FrozenSourceContext {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit
    )

    Assert-P2FrozenSource -Repository $Repository -SourceCommit $SourceCommit
    $root = Join-Path ([IO.Path]::GetTempPath()) ('p2-frozen-source-context-' + [guid]::NewGuid().ToString('N'))
    $context = Join-Path $root 'context'
    $archive = Join-Path $root 'source.zip'
    $marker = Join-Path $root '.p2-frozen-source-owner'
    $rootCreated = $false
    $contextCreated = $false
    $archiveCreated = $false
    $markerCreated = $false
    $ownershipTransferred = $false
    $result = $null
    $primaryError = $null
    $cleanupError = $null
    try {
        if (Test-Path -LiteralPath $root) {
            throw "frozen source context root collision: $root"
        }
        New-Item -ItemType Directory -Path $root -ErrorAction Stop | Out-Null
        $rootCreated = $true
        Assert-P2FrozenSourceDirectorySafe $root 'context root'
        Write-P2FrozenSourceOwnerMarker $marker $root
        $markerCreated = $true
        Assert-P2FrozenSourceDirectorySafe $root 'context root after owner marker creation'
        New-Item -ItemType Directory -Path $context -ErrorAction Stop | Out-Null
        $contextCreated = $true
        Assert-P2FrozenSourceDirectorySafe $root 'context root after context creation'
        Assert-P2FrozenSourceDirectorySafe $context 'context directory'
        git -C $Repository archive --format=zip "--output=$archive" $SourceCommit
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $archive -PathType Leaf)) {
            throw 'unable to create frozen source archive'
        }
        $archiveCreated = $true
        Assert-P2FrozenSourceDirectorySafe $root 'context root before expansion'
        Assert-P2FrozenSourceDirectorySafe $context 'context directory before expansion'
        Expand-Archive -LiteralPath $archive -DestinationPath $context -ErrorAction Stop
        Assert-P2FrozenSourceDirectorySafe $root 'context root after expansion'
        Assert-P2FrozenSourceDirectorySafe $context 'context directory after expansion'
        $result = [pscustomobject]@{ root = $root; context = $context }
        $ownershipTransferred = $true
    }
    catch {
        $primaryError = $_
    }
    finally {
        if ($rootCreated -and -not $ownershipTransferred) {
            try {
                Remove-OwnedP2FrozenSourceContext -Root $root -MarkerCreated:$markerCreated
            }
            catch {
                $cleanupError = $_
                [Console]::WriteLine('BLOCKED_CODE=FROZEN_SOURCE_CONTEXT_CLEANUP_FAILED')
            }
        }
    }
    if ($null -ne $cleanupError) {
        $primaryMessage = ''
        if ($null -ne $primaryError) { $primaryMessage = "; original failure: $($primaryError.Exception.Message)" }
        throw "BLOCKED: frozen source context cleanup failed${primaryMessage}: $($cleanupError.Exception.Message)"
    }
    if ($null -ne $primaryError) {
        throw $primaryError
    }
    return $result
}

Export-ModuleMember -Function Assert-P2FrozenSource, New-P2FrozenSourceContext
