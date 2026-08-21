Set-StrictMode -Version Latest

function Invoke-ArtifactGit {
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string[]]$Arguments
    )

    $output = @(& git -c core.autocrlf=false -C $Repository @Arguments 2>&1)
    if ($LASTEXITCODE -ne 0) {
        throw "git command failed: $($Arguments -join ' ')"
    }
    return @($output | ForEach-Object { [string]$_ })
}

function Assert-ArtifactSafePath {
    param([Parameter(Mandatory = $true)] [string]$Path)

    $normalized = $Path.Replace('\', '/')
    if ([string]::IsNullOrWhiteSpace($normalized) -or $normalized.StartsWith('/') -or
        $normalized -match '^[A-Za-z]:/' -or $normalized -match '(^|/)\.\.(/|$)' -or
        $normalized -match '(^|/)\./' -or $normalized.Contains('//')) {
        throw "unsafe artifact input path: $Path"
    }
    return $normalized
}

function Get-ArtifactDescriptorFromCommit {
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit,
        [Parameter(Mandatory = $true)] [string]$DescriptorRelativePath
    )

    $objectName = "$($SourceCommit):$DescriptorRelativePath"
    $jsonLines = @(Invoke-ArtifactGit -Repository $Repository -Arguments @('show', '--format=', $objectName))
    if ($jsonLines.Count -eq 0) { throw "artifact descriptor is empty: $DescriptorRelativePath" }
    $json = ($jsonLines -join "`n")
    try { return ($json | ConvertFrom-Json) }
    catch { throw "artifact descriptor JSON is invalid: $DescriptorRelativePath" }
}

function Get-ArtifactDescriptorPaths {
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit,
        [Parameter(Mandatory = $true)] [string]$DescriptorRelativePath,
        [Parameter(Mandatory = $true)] [object]$Descriptor
    )

    $allowedProperties = @('schema_version', 'artifact_id', 'artifact_type', 'tracked_roots', 'tracked_files')
    foreach ($property in @($Descriptor.PSObject.Properties.Name)) {
        if ($property -notin $allowedProperties) { throw "unknown artifact descriptor field: $property" }
    }
    if ([int]$Descriptor.schema_version -ne 1) { throw 'artifact descriptor schema_version must be 1' }
    if ([string]::IsNullOrWhiteSpace([string]$Descriptor.artifact_id)) { throw 'artifact descriptor artifact_id is required' }
    if ([string]$Descriptor.artifact_type -notin @('docker-image', 'jar')) { throw 'artifact descriptor artifact_type is invalid' }
    $roots = @($Descriptor.tracked_roots)
    $files = @($Descriptor.tracked_files)
    if ($roots.Count -eq 0 -and $files.Count -eq 0) { throw 'artifact descriptor must select at least one tracked path' }

    $selected = New-Object System.Collections.Generic.List[string]
    foreach ($rootValue in $roots) {
        $root = Assert-ArtifactSafePath -Path ([string]$rootValue)
        $rootEntries = @(Invoke-ArtifactGit -Repository $Repository -Arguments @('ls-tree', '-r', '--name-only', $SourceCommit, '--', $root))
        if ($rootEntries.Count -eq 0) { throw "artifact descriptor root does not match tracked input: $root" }
        foreach ($entry in $rootEntries) {
            $entryPath = Assert-ArtifactSafePath -Path ([string]$entry)
            if (-not $selected.Contains($entryPath)) { $selected.Add($entryPath) }
        }
    }
    foreach ($fileValue in $files) {
        $file = Assert-ArtifactSafePath -Path ([string]$fileValue)
        Invoke-ArtifactGit -Repository $Repository -Arguments @('cat-file', '-e', "$($SourceCommit):$file") | Out-Null
        if (-not $selected.Contains($file)) { $selected.Add($file) }
    }
    if (-not $selected.Contains($DescriptorRelativePath)) {
        Invoke-ArtifactGit -Repository $Repository -Arguments @('cat-file', '-e', "$($SourceCommit):$DescriptorRelativePath") | Out-Null
        $selected.Add($DescriptorRelativePath)
    }
    return @($selected)
}

function Get-P2ArtifactInputIdentity {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit,
        [Parameter(Mandatory = $true)] [string]$ArtifactId,
        [string]$DescriptorRoot = 'tools/artifact-inputs'
    )

    if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'SourceCommit must be a full 40-character commit SHA' }
    $commitOutput = @(Invoke-ArtifactGit -Repository $Repository -Arguments @('rev-parse', "$SourceCommit`^{commit}"))
    $commit = $commitOutput[0].Trim().ToLowerInvariant()
    if ($commit -ne $SourceCommit.ToLowerInvariant()) { throw 'SourceCommit is not the resolved commit' }
    $safeRoot = Assert-ArtifactSafePath -Path $DescriptorRoot
    $descriptorRelativePath = "$safeRoot/$ArtifactId.json"
    $descriptor = Get-ArtifactDescriptorFromCommit -Repository $Repository -SourceCommit $commit -DescriptorRelativePath $descriptorRelativePath
    if ([string]$descriptor.artifact_id -ne $ArtifactId) { throw 'artifact descriptor id does not match requested artifact' }
    $selectedPaths = @(Get-ArtifactDescriptorPaths -Repository $Repository -SourceCommit $commit -DescriptorRelativePath $descriptorRelativePath -Descriptor $descriptor)
    $sortedPaths = @($selectedPaths)
    for ($left = 0; $left -lt $sortedPaths.Count; $left++) {
        for ($right = $left + 1; $right -lt $sortedPaths.Count; $right++) {
            if ([StringComparer]::Ordinal.Compare([string]$sortedPaths[$left], [string]$sortedPaths[$right]) -gt 0) {
                $swap = $sortedPaths[$left]
                $sortedPaths[$left] = $sortedPaths[$right]
                $sortedPaths[$right] = $swap
            }
        }
    }
    $inputFiles = New-Object System.Collections.Generic.List[object]
    $digestLines = New-Object System.Collections.Generic.List[string]
    foreach ($path in $sortedPaths) {
        $blobOutput = @(Invoke-ArtifactGit -Repository $Repository -Arguments @('rev-parse', "$commit`:$path"))
        $blob = $blobOutput[0].Trim().ToLowerInvariant()
        if ($blob -notmatch '^[0-9a-f]{40}$') { throw "tracked input has invalid blob SHA: $path" }
        $inputFiles.Add([ordered]@{ path = $path; blob_sha = $blob })
        $digestLines.Add("$path`t$blob")
    }
    $canonical = (($digestLines -join "`n") + "`n")
    $hasher = [Security.Cryptography.SHA256]::Create()
    try { $digest = ([BitConverter]::ToString($hasher.ComputeHash([Text.Encoding]::UTF8.GetBytes($canonical)))).Replace('-', '').ToLowerInvariant() }
    finally { $hasher.Dispose() }
    $inputFileArray = @($inputFiles.ToArray())
    $result = [ordered]@{
        schema_version = 1
        artifact_id = [string]$descriptor.artifact_id
        artifact_type = [string]$descriptor.artifact_type
        artifact_source_commit = $commit
        artifact_source_digest = "sha256:$digest"
        input_files = $inputFileArray
    }
    return New-Object PSObject -Property $result
}

Export-ModuleMember -Function Get-P2ArtifactInputIdentity
