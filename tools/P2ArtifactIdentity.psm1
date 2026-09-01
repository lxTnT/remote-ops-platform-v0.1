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

    if ($Path.Contains('\')) { throw "unsafe artifact input path: $Path" }
    $normalized = $Path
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

function Assert-ArtifactInputMetadata {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit,
        [Parameter(Mandatory = $true)] [object]$Descriptor
    )

    $metadataProperty = @($Descriptor.PSObject.Properties |
        Where-Object { $_.Name -eq 'tracked_file_metadata' })
    $requiresMetadata = [string]$Descriptor.artifact_id -eq 'guacamole-extension-jar' -and
        [string]$Descriptor.artifact_type -eq 'jar'
    # Historical image descriptors predate this extension.  Keep those
    # descriptors compatible, while the FE-012 production JAR is mandatory.
    if ($metadataProperty.Count -eq 0) {
        if ($requiresMetadata) {
            throw 'FE-012 guacamole-extension-jar descriptor must declare tracked_file_metadata'
        }
        return
    }

    $files = @($Descriptor.tracked_files)
    $metadata = @($Descriptor.tracked_file_metadata)
    if ($metadata.Count -ne $files.Count) {
        throw 'artifact input metadata count must match tracked_files count'
    }

    $filePaths = New-Object System.Collections.Generic.HashSet[string]([StringComparer]::Ordinal)
    foreach ($fileValue in $files) {
        $file = Assert-ArtifactSafePath -Path ([string]$fileValue)
        if (-not $filePaths.Add($file)) {
            throw "duplicate tracked_files path: $file"
        }
    }

    $metadataPaths = New-Object System.Collections.Generic.HashSet[string]([StringComparer]::Ordinal)
    foreach ($item in $metadata) {
        if ($null -eq $item -or $item -isnot [pscustomobject]) {
            throw 'artifact input metadata item must be an object'
        }
        $properties = @($item.PSObject.Properties.Name)
        foreach ($property in $properties) {
            if ($property -notin @('path', 'purpose', 'summary')) {
                throw "unknown artifact input metadata field: $property"
            }
        }
        foreach ($required in @('path', 'purpose', 'summary')) {
            if ($properties -notcontains $required) {
                throw "artifact input metadata field is missing: $required"
            }
        }
        if ($item.purpose -isnot [string] -or [string]::IsNullOrWhiteSpace($item.purpose)) {
            throw 'artifact input metadata purpose must be non-empty text'
        }
        if ($item.summary -isnot [string] -or [string]::IsNullOrWhiteSpace($item.summary)) {
            throw 'artifact input metadata summary must be non-empty text'
        }
        $path = Assert-ArtifactSafePath -Path ([string]$item.path)
        if (-not $filePaths.Contains($path)) {
            throw "artifact input metadata path is extra: $path"
        }
        if (-not $metadataPaths.Add($path)) {
            throw "duplicate artifact input metadata path: $path"
        }
        $fileType = (@(Invoke-ArtifactGit -Repository $Repository -Arguments @(
                    'cat-file', '-t', "$SourceCommit`:$path")))[0].Trim()
        if ($fileType -ne 'blob') {
            throw "artifact input metadata path is not a tracked file: $path"
        }
    }

    foreach ($file in $filePaths) {
        if (-not $metadataPaths.Contains($file)) {
            throw "artifact input metadata is missing for tracked file: $file"
        }
    }
}

function Get-ArtifactDescriptorPaths {
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit,
        [Parameter(Mandatory = $true)] [string]$DescriptorRelativePath,
        [Parameter(Mandatory = $true)] [object]$Descriptor
    )

    $allowedProperties = @('schema_version', 'artifact_id', 'artifact_type', 'tracked_roots', 'tracked_files', 'tracked_file_metadata')
    foreach ($property in @($Descriptor.PSObject.Properties.Name)) {
        if ($property -notin $allowedProperties) { throw "unknown artifact descriptor field: $property" }
    }
    if ([int]$Descriptor.schema_version -ne 1) { throw 'artifact descriptor schema_version must be 1' }
    if ([string]::IsNullOrWhiteSpace([string]$Descriptor.artifact_id)) { throw 'artifact descriptor artifact_id is required' }
    if ([string]$Descriptor.artifact_type -notin @('docker-image', 'jar')) { throw 'artifact descriptor artifact_type is invalid' }
    $roots = @($Descriptor.tracked_roots)
    $files = @($Descriptor.tracked_files)
    if ($roots.Count -eq 0 -and $files.Count -eq 0) { throw 'artifact descriptor must select at least one tracked path' }
    Assert-ArtifactInputMetadata -Repository $Repository -SourceCommit $SourceCommit -Descriptor $Descriptor

    $selected = New-Object System.Collections.Generic.List[string]
    $selectors = New-Object System.Collections.Generic.HashSet[string]([StringComparer]::Ordinal)
    foreach ($rootValue in $roots) {
        $root = Assert-ArtifactSafePath -Path ([string]$rootValue)
        if (-not $selectors.Add("root:$root")) { throw "duplicate artifact input selector: $root" }
        $rootEntries = @(Invoke-ArtifactGit -Repository $Repository -Arguments @('ls-tree', '-r', '--name-only', $SourceCommit, '--', $root))
        if ($rootEntries.Count -eq 0) { throw "artifact descriptor root does not match tracked input: $root" }
        foreach ($entry in $rootEntries) {
            $entryPath = Assert-ArtifactSafePath -Path ([string]$entry)
            if ($selected.Contains($entryPath)) { throw "duplicate artifact input path: $entryPath" }
            $selected.Add($entryPath)
        }
    }
    foreach ($fileValue in $files) {
        $file = Assert-ArtifactSafePath -Path ([string]$fileValue)
        if (-not $selectors.Add("file:$file")) { throw "duplicate artifact input selector: $file" }
        $fileType = (@(Invoke-ArtifactGit -Repository $Repository -Arguments @('cat-file', '-t', "$($SourceCommit):$file")))[0].Trim()
        if ($fileType -ne 'blob') { throw "tracked input is not a Git blob: $file" }
        if ($selected.Contains($file)) { throw "duplicate artifact input path: $file" }
        $selected.Add($file)
    }
    if (-not $selected.Contains($DescriptorRelativePath)) {
        $descriptorType = (@(Invoke-ArtifactGit -Repository $Repository -Arguments @('cat-file', '-t', "$($SourceCommit):$DescriptorRelativePath")))[0].Trim()
        if ($descriptorType -ne 'blob') { throw "artifact descriptor is not a Git blob: $DescriptorRelativePath" }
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
        $pathType = (@(Invoke-ArtifactGit -Repository $Repository -Arguments @('cat-file', '-t', "$commit`:$path")))[0].Trim()
        if ($pathType -ne 'blob') { throw "tracked input is not a Git blob: $path" }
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

function Read-ArtifactJsonFile {
    param([Parameter(Mandatory = $true)] [string]$Path)

    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "JSON file is missing: $Path" }
    try {
        $utf8 = New-Object Text.UTF8Encoding($false, $true)
        $json = [IO.File]::ReadAllText($Path, $utf8)
        return ($json | ConvertFrom-Json)
    }
    catch { throw "JSON file is invalid: $Path" }
}

function Assert-ArtifactRelativePath {
    param([Parameter(Mandatory = $true)] [string]$Path)

    $normalized = Assert-ArtifactSafePath -Path $Path
    if ($normalized.EndsWith('/')) { throw "artifact path must name a file: $Path" }
    return $normalized
}

function Get-ArtifactFileSha256 {
    param(
        [Parameter(Mandatory = $true)] [string]$Root,
        [Parameter(Mandatory = $true)] [string]$RelativePath
    )

    $safePath = Assert-ArtifactRelativePath -Path $RelativePath
    $filePath = Join-Path $Root ($safePath.Replace('/', [IO.Path]::DirectorySeparatorChar))
    if (-not (Test-Path -LiteralPath $filePath -PathType Leaf)) { throw "artifact file is missing: $RelativePath" }
    return (Get-FileHash -Algorithm SHA256 -LiteralPath $filePath).Hash.ToLowerInvariant()
}

function ConvertTo-ArtifactCanonicalObject {
    param([AllowNull()] [object]$Value)

    if ($null -eq $Value) { return $null }
    if ($Value -is [System.Collections.IDictionary]) {
        $ordered = [ordered]@{}
        foreach ($key in @($Value.Keys | Sort-Object)) {
            $ordered[[string]$key] = ConvertTo-ArtifactCanonicalObject -Value $Value[$key]
        }
        return $ordered
    }
    if ($Value -is [pscustomobject]) {
        $ordered = [ordered]@{}
        foreach ($property in @($Value.PSObject.Properties.Name | Sort-Object)) {
            $ordered[$property] = ConvertTo-ArtifactCanonicalObject -Value $Value.$property
        }
        return $ordered
    }
    if (($Value -is [System.Collections.IEnumerable]) -and -not ($Value -is [string])) {
        return @($Value | ForEach-Object { ConvertTo-ArtifactCanonicalObject -Value $_ })
    }
    return $Value
}

function ConvertTo-ArtifactCanonicalJson {
    param([AllowNull()] [object]$Value)

    return (ConvertTo-Json -InputObject (ConvertTo-ArtifactCanonicalObject -Value $Value) -Depth 30 -Compress)
}

function Assert-SourceManifestBelongsToPackage {
    param(
        [Parameter(Mandatory = $true)] [string]$SourcePackagePath,
        [Parameter(Mandatory = $true)] [string]$SourceManifestPath
    )

    if (-not (Test-Path -LiteralPath $SourcePackagePath -PathType Leaf)) { throw 'source package is missing' }
    if (-not (Test-Path -LiteralPath $SourceManifestPath -PathType Leaf)) { throw 'source Manifest is missing' }
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = $null
    try {
        $archive = [IO.Compression.ZipFile]::OpenRead($SourcePackagePath)
        $entries = @($archive.Entries | Where-Object { $_.FullName -ieq 'MANIFEST-v2.json' })
        if ($entries.Count -ne 1) { throw 'source package must contain exactly one MANIFEST-v2.json' }
        $memory = New-Object IO.MemoryStream
        $entryStream = $null
        try {
            $entryStream = $entries[0].Open()
            $entryStream.CopyTo($memory)
            $entryBytes = $memory.ToArray()
        }
        finally {
            if ($null -ne $entryStream) { $entryStream.Dispose() }
            $memory.Dispose()
        }
        $hasher = [Security.Cryptography.SHA256]::Create()
        try { $entryHash = ([BitConverter]::ToString($hasher.ComputeHash($entryBytes))).Replace('-', '').ToLowerInvariant() }
        finally { $hasher.Dispose() }
        $manifestHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $SourceManifestPath).Hash.ToLowerInvariant()
        if ($entryHash -ne $manifestHash) { throw 'source Manifest is not the package MANIFEST-v2.json' }
    }
    catch [System.IO.InvalidDataException] { throw 'source package is not a valid ZIP' }
    finally {
        if ($null -ne $archive) { $archive.Dispose() }
    }
}

function Assert-ArtifactManifestFields {
    param([Parameter(Mandatory = $true)] [object]$Manifest)

    $allowedRoot = @('schema_version', 'release_source_commit', 'artifacts')
    foreach ($property in @($Manifest.PSObject.Properties.Name)) {
        if ($property -notin $allowedRoot) { throw "unknown Manifest v2 root field: $property" }
    }
    if ([int]$Manifest.schema_version -ne 2) { throw 'Manifest schema_version must be 2' }
    if ([string]$Manifest.release_source_commit -notmatch '^[0-9a-fA-F]{40}$') { throw 'Manifest release_source_commit is invalid' }
    if (@($Manifest.artifacts).Count -eq 0) { throw 'Manifest artifacts must not be empty' }
}

function Assert-P2ArtifactManifestV2 {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$ManifestPath,
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$ReleaseCommit,
        [Parameter(Mandatory = $true)] [string]$PackageRoot,
        [string]$SourcePackagePath,
        [string]$SourceManifestPath,
        [string]$RevocationPath = 'tools/artifact-revocations.json'
    )

    if ($ReleaseCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'ReleaseCommit must be a full 40-character commit SHA' }
    $resolvedRelease = @(Invoke-ArtifactGit -Repository $Repository -Arguments @('rev-parse', "$ReleaseCommit`^{commit}"))[0].Trim().ToLowerInvariant()
    if ($resolvedRelease -ne $ReleaseCommit.ToLowerInvariant()) { throw 'ReleaseCommit is not the resolved commit' }
    $manifest = Read-ArtifactJsonFile -Path $ManifestPath
    Assert-ArtifactManifestFields -Manifest $manifest
    if ([string]$manifest.release_source_commit -ne $resolvedRelease) { throw 'Manifest release_source_commit mismatch' }
    $revocations = $null
    if ([IO.Path]::IsPathRooted($RevocationPath)) {
        $revocations = Read-ArtifactJsonFile -Path $RevocationPath
    }
    else {
        $safeRevocationPath = Assert-ArtifactRelativePath -Path $RevocationPath
        $revocations = Get-ArtifactDescriptorFromCommit -Repository $Repository -SourceCommit $resolvedRelease -DescriptorRelativePath $safeRevocationPath
    }
    $revokedArtifacts = @()
    $revokedPackages = @()
    if ($null -ne $revocations) {
        if ([int]$revocations.schema_version -ne 1) { throw 'artifact revocation registry schema_version must be 1' }
        $revokedArtifacts = @($revocations.revoked_artifact_sha256 | ForEach-Object { ([string]$_).ToLowerInvariant() })
        $revokedPackages = @($revocations.revoked_source_package_sha256 | ForEach-Object { ([string]$_).ToLowerInvariant() })
    }
    $seen = @{}
    $approvedStatuses = @('APPROVED', 'LOCAL_ONLY')
    foreach ($entry in @($manifest.artifacts)) {
        $allowedEntry = @('artifact_id', 'artifact_type', 'artifact_version', 'artifact_path', 'release_source_commit', 'artifact_source_commit', 'artifact_source_digest', 'artifact_sha256', 'toolchain_identity', 'build_status', 'approval_status', 'reused_from_package')
        foreach ($property in @($entry.PSObject.Properties.Name)) {
            if ($property -notin $allowedEntry) { throw "unknown Manifest v2 artifact field: $property" }
        }
        $artifactId = [string]$entry.artifact_id
        if ([string]::IsNullOrWhiteSpace($artifactId) -or $seen.ContainsKey($artifactId)) { throw 'Manifest artifact_id is missing or duplicated' }
        $seen[$artifactId] = $true
        if ([string]$entry.artifact_version -notmatch '^\S+$') { throw "artifact_version is invalid: $artifactId" }
        if ([string]$entry.release_source_commit -ne $resolvedRelease) { throw "artifact release_source_commit mismatch: $artifactId" }
        if ([string]$entry.artifact_source_commit -notmatch '^[0-9a-fA-F]{40}$') { throw "artifact_source_commit is invalid: $artifactId" }
        Invoke-ArtifactGit -Repository $Repository -Arguments @('cat-file', '-e', "$($entry.artifact_source_commit)^{commit}") | Out-Null
        if ([string]$entry.artifact_source_digest -notmatch '^sha256:[0-9a-f]{64}$') { throw "artifact_source_digest is invalid: $artifactId" }
        if ([string]$entry.artifact_sha256 -notmatch '^[0-9a-fA-F]{64}$') { throw "artifact_sha256 is invalid: $artifactId" }
        if ($entry.toolchain_identity -isnot [pscustomobject] -or @($entry.toolchain_identity.PSObject.Properties.Name).Count -eq 0) { throw "toolchain_identity is missing: $artifactId" }
        if ([string]$entry.build_status -notin @('BUILT', 'REUSED')) { throw "build_status is invalid: $artifactId" }
        if ([string]$entry.approval_status -notin $approvedStatuses) { throw "approval_status is not reusable: $artifactId" }
        $identity = Get-P2ArtifactInputIdentity -Repository $Repository -SourceCommit $resolvedRelease -ArtifactId $artifactId
        if ([string]$identity.artifact_type -ne [string]$entry.artifact_type) { throw "artifact_type mismatch: $artifactId" }
        if ([string]$identity.artifact_source_digest -ne [string]$entry.artifact_source_digest) { throw "artifact input digest mismatch: $artifactId" }
        $actualArtifactSha = Get-ArtifactFileSha256 -Root $PackageRoot -RelativePath ([string]$entry.artifact_path)
        if ($actualArtifactSha -ne [string]$entry.artifact_sha256) { throw "artifact SHA mismatch: $artifactId" }
        if ($revokedArtifacts -contains $actualArtifactSha) { throw "artifact is revoked: $artifactId" }
        $reused = $entry.reused_from_package
        if ([string]$entry.build_status -eq 'REUSED') {
            if ($null -eq $reused -or [string]$reused.package_name -notmatch '^\S+$' -or [string]$reused.package_sha256 -notmatch '^[0-9a-fA-F]{64}$') { throw "reused_from_package is required: $artifactId" }
            if ([string]$entry.approval_status -ne 'APPROVED') { throw "REUSED artifact must be APPROVED: $artifactId" }
            if ($revokedPackages -contains ([string]$reused.package_sha256).ToLowerInvariant()) { throw "source package is revoked: $artifactId" }
            if ([string]::IsNullOrWhiteSpace($SourcePackagePath)) { throw "SourcePackagePath is required for reuse: $artifactId" }
            if ([string]::IsNullOrWhiteSpace($SourceManifestPath)) { throw "SourceManifestPath is required for reuse: $artifactId" }
            $actualSourcePackageSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $SourcePackagePath).Hash.ToLowerInvariant()
            if ($actualSourcePackageSha -ne ([string]$reused.package_sha256).ToLowerInvariant()) { throw "source package SHA mismatch: $artifactId" }
            Assert-SourceManifestBelongsToPackage -SourcePackagePath $SourcePackagePath -SourceManifestPath $SourceManifestPath
            $sourceManifest = Read-ArtifactJsonFile -Path $SourceManifestPath
            if ([int]$sourceManifest.schema_version -ne 2 -or
                [string]$sourceManifest.release_source_commit -notmatch '^[0-9a-fA-F]{40}$') {
                throw "source Manifest v2 binding is invalid: $artifactId"
            }
            $sourceEntries = @($sourceManifest.artifacts | Where-Object { [string]$_.artifact_id -eq $artifactId })
            if ($sourceEntries.Count -ne 1) { throw "source Manifest artifact is missing or duplicated: $artifactId" }
            $sourceEntry = $sourceEntries[0]
            if ([string]$sourceEntry.artifact_sha256 -ne [string]$entry.artifact_sha256 -or
                [string]$sourceEntry.artifact_source_digest -ne [string]$entry.artifact_source_digest -or
                [string]$sourceEntry.artifact_source_commit -ne [string]$entry.artifact_source_commit -or
                [string]$sourceManifest.release_source_commit -ne [string]$sourceEntry.release_source_commit -or
                (ConvertTo-ArtifactCanonicalJson $sourceEntry.toolchain_identity) -ne (ConvertTo-ArtifactCanonicalJson $entry.toolchain_identity) -or
                [string]$sourceEntry.approval_status -ne 'APPROVED') {
                throw "source Manifest binding mismatch: $artifactId"
            }
        }
        elseif ($null -ne $reused) {
            throw "BUILT artifact must not declare reused_from_package: $artifactId"
        }
    }
    return New-Object PSObject -Property ([ordered]@{ result = 'PASS'; artifact_count = @($manifest.artifacts).Count; release_source_commit = $resolvedRelease })
}

function Compare-P2ArtifactBindingShadow {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$CurrentManifestPath,
        [Parameter(Mandatory = $true)] [string]$BaselineManifestPath
    )

    $current = Read-ArtifactJsonFile -Path $CurrentManifestPath
    $baseline = Read-ArtifactJsonFile -Path $BaselineManifestPath
    $baselineById = @{}
    foreach ($entry in @($baseline.artifacts)) { $baselineById[[string]$entry.artifact_id] = $entry }
    $rows = New-Object System.Collections.Generic.List[object]
    $overall = 'SHADOW_MATCH'
    foreach ($entry in @($current.artifacts)) {
        $id = [string]$entry.artifact_id
        if (-not $baselineById.ContainsKey($id)) {
            $rows.Add([ordered]@{ artifact_id = $id; result = 'SHADOW_REJECTED'; reason = 'BASELINE_ARTIFACT_MISSING' })
            $overall = 'SHADOW_REJECTED'
            continue
        }
        $old = $baselineById[$id]
        $digestSame = [string]$entry.artifact_source_digest -eq [string]$old.artifact_source_digest
        $toolchainSame = (ConvertTo-ArtifactCanonicalJson $entry.toolchain_identity) -eq (ConvertTo-ArtifactCanonicalJson $old.toolchain_identity)
        $result = if ($digestSame -and $toolchainSame) { 'SHADOW_MATCH' } else { 'SHADOW_DIFFERENT' }
        if ($result -eq 'SHADOW_DIFFERENT' -and $overall -eq 'SHADOW_MATCH') { $overall = 'SHADOW_DIFFERENT' }
        $rows.Add([ordered]@{ artifact_id = $id; result = $result; input_digest_same = $digestSame; toolchain_same = $toolchainSame })
    }
    $currentIds = @($current.artifacts | ForEach-Object { [string]$_.artifact_id })
    foreach ($baselineEntry in @($baseline.artifacts)) {
        $baselineId = [string]$baselineEntry.artifact_id
        if ($baselineId -notin $currentIds) {
            $rows.Add([ordered]@{ artifact_id = $baselineId; result = 'SHADOW_REJECTED'; reason = 'CURRENT_ARTIFACT_MISSING' })
            $overall = 'SHADOW_REJECTED'
        }
    }
    return New-Object PSObject -Property ([ordered]@{ result = $overall; artifacts = @($rows.ToArray()) })
}

Export-ModuleMember -Function Get-P2ArtifactInputIdentity, Assert-P2ArtifactManifestV2, Compare-P2ArtifactBindingShadow
