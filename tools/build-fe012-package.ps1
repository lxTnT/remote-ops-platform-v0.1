[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidateSet('ROLLBACK_BASELINE', 'CONTROLLED_RELEASE')]
    [string]$ReleaseRole,
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version,
    [Parameter(Mandatory = $true)]
    [string]$ImageDirectory,
    [Parameter(Mandatory = $true)]
    [string]$ExtensionJar,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')]
    [string]$ImageTag,
    [string]$FrontendImage,
    [string]$OutputDirectory,
    [Alias('NativeLoadEvidence', 'NativeLoadEvidencePath')]
    [string]$OfficialNativeLoadEvidence,
    [string]$ApprovedRollbackEvidence
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$releaseContract = if ($ReleaseRole -ceq 'ROLLBACK_BASELINE') {
    [pscustomobject]@{
        Version = '0.9.0-r5'
        ImageTag = 'fe012-v0.9.0-r5'
        OutputDirectory = 'artifacts/fe012-r5'
        BundleName = 'FE-012-remote-ops-v0.9.0-r5.zip'
        EntryMarker = 'FE012_ROLLBACK_ENTRY=YES'
    }
}
else {
    [pscustomobject]@{
        Version = '0.9.0-r6'
        ImageTag = 'fe012-v0.9.0-r6'
        OutputDirectory = 'artifacts/fe012-r6'
        BundleName = 'FE-012-remote-ops-v0.9.0-r6.zip'
        EntryMarker = 'FE012_COMPANY_ENTRY=YES'
    }
}
if (-not [String]::Equals($Version, $releaseContract.Version, [StringComparison]::Ordinal)) {
    throw "FE-012 release role/version mismatch: $ReleaseRole requires $($releaseContract.Version)"
}
if (-not [String]::Equals($ImageTag, $releaseContract.ImageTag, [StringComparison]::Ordinal)) {
    throw "FE-012 release role/image tag mismatch: $ReleaseRole requires $($releaseContract.ImageTag)"
}
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) { $OutputDirectory = $releaseContract.OutputDirectory }
$outputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$expectedOutputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $releaseContract.OutputDirectory))
if (-not $outputRoot.Equals($expectedOutputRoot, [StringComparison]::OrdinalIgnoreCase)) {
    throw "FE-012 $ReleaseRole output directory must be $($releaseContract.OutputDirectory)"
}

function Get-OfficialNativeLoadProperty {
    param([object]$Evidence, [string]$Name)
    if ($null -eq $Evidence) { return $null }
    $property = @($Evidence.PSObject.Properties | Where-Object { $_.Name -ceq $Name })
    if ($property.Count -ne 1) { return $null }
    return $property[0].Value
}

function Throw-OfficialNativeLoadEvidenceBlocked {
    param([string]$Code, [string]$Message)
    [Console]::WriteLine('PACKAGE_PENDING')
    [Console]::WriteLine("BLOCKED_CODE=$Code")
    throw "BLOCKED: $Message"
}

function Get-NormalizedOfficialNativeLoadPath {
    param([string]$Path)
    # Windows extended-length paths otherwise retain a \\?\ prefix through
    # GetFullPath and can evade the repository-boundary prefix check. Normalize
    # drive and UNC forms before comparing against the frozen repository root;
    # device paths have no trustworthy repository relation and are rejected.
    $candidate = $Path
    if ($candidate.StartsWith('\\.\', [StringComparison]::OrdinalIgnoreCase)) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence device paths are not allowed'
    }
    elseif ($candidate.StartsWith('\\?\', [StringComparison]::OrdinalIgnoreCase)) {
        if ($candidate.StartsWith('\\?\UNC\', [StringComparison]::OrdinalIgnoreCase)) {
            $candidate = '\\' + $candidate.Substring(8)
        }
        elseif ($candidate -match '^\\\\\?\\[A-Za-z]:[\\/]') {
            $candidate = $candidate.Substring(4)
        }
        else {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
                'official native-load evidence extended paths must be drive or UNC paths'
        }
    }
    try { return [IO.Path]::GetFullPath($candidate) }
    catch {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence path is not valid'
    }
}

function Get-OfficialNativeLoadImageSet {
    param([string]$ImageTag)
    return @(
        "remote-ops/api:$ImageTag",
        "remote-ops/gateway:$ImageTag",
        'mysql:8.4',
        'mysql:8.0',
        'guacamole/guacamole:1.6.0',
        'guacamole/guacd:1.6.0',
        "remote-ops/frontend:$ImageTag",
        'nginx:1.27-alpine'
    )
}

function Initialize-OfficialNativeLoadNativeMethods {
    # FileOptions.OpenReparsePoint is not named by every .NET runtime used by
    # the PowerShell 5.1 release host. Its Windows value is stable, so use the
    # numeric value while retaining the semantic guard in the source contract.
    if ($null -eq ('RemoteOps.NativeMethods' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
using Microsoft.Win32.SafeHandles;

namespace RemoteOps {
    public enum FILE_INFO_BY_HANDLE_CLASS {
        FileAttributeTagInfo = 9
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct FILE_ATTRIBUTE_TAG_INFO {
        public UInt32 FileAttributes;
        public UInt32 ReparseTag;
    }

    public static class NativeMethods {
        [DllImport("kernel32.dll", EntryPoint = "CreateFileW", ExactSpelling = true, CharSet = CharSet.Unicode, SetLastError = true)]
        public static extern SafeFileHandle CreateFile(
            string lpFileName,
            UInt32 dwDesiredAccess,
            UInt32 dwShareMode,
            IntPtr lpSecurityAttributes,
            UInt32 dwCreationDisposition,
            UInt32 dwFlagsAndAttributes,
            IntPtr hTemplateFile);

        [DllImport("kernel32.dll", SetLastError = true)]
        public static extern bool GetFileInformationByHandleEx(
            SafeFileHandle hFile,
            FILE_INFO_BY_HANDLE_CLASS fileInformationClass,
            out FILE_ATTRIBUTE_TAG_INFO fileInformation,
            UInt32 dwBufferSize);

        [DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
        public static extern UInt32 GetFinalPathNameByHandle(
            SafeFileHandle hFile,
            StringBuilder lpszFilePath,
            UInt32 cchFilePath,
            UInt32 dwFlags);
    }
}
'@
    }
}

function Assert-OfficialNativeLoadHandle {
    param(
        [IO.FileStream]$Stream,
        [string]$ExpectedPath
    )
    Initialize-OfficialNativeLoadNativeMethods
    if ($null -eq $Stream -or $Stream.SafeFileHandle.IsInvalid) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence sidecar handle is invalid'
    }
    $tagInfo = New-Object RemoteOps.FILE_ATTRIBUTE_TAG_INFO
    $tagSize = [Runtime.InteropServices.Marshal]::SizeOf($tagInfo)
    $tagRead = [RemoteOps.NativeMethods]::GetFileInformationByHandleEx(
        $Stream.SafeFileHandle,
        [RemoteOps.FILE_INFO_BY_HANDLE_CLASS]::FileAttributeTagInfo,
        [ref]$tagInfo,
        [uint32]$tagSize
    )
    if (-not $tagRead) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence sidecar handle attributes could not be read'
    }
    if (($tagInfo.FileAttributes -band 0x400) -ne 0) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence sidecar handle is a reparse point'
    }

    $capacity = 32768
    while ($true) {
        $buffer = New-Object Text.StringBuilder($capacity)
        $length = [RemoteOps.NativeMethods]::GetFinalPathNameByHandle(
            $Stream.SafeFileHandle,
            $buffer,
            [uint32]$capacity,
            0
        )
        if ($length -eq 0) {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
                'official native-load evidence sidecar handle path could not be read'
        }
        if ($length -lt ($capacity - 1)) { break }
        if ($capacity -ge 1048576) {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
                'official native-load evidence sidecar handle path is too long'
        }
        $capacity *= 2
    }
    try { $handlePath = Get-NormalizedOfficialNativeLoadPath $buffer.ToString() }
    catch { throw }
    $expectedComparable = $ExpectedPath.TrimEnd([char[]]@('\', '/'))
    $handleComparable = $handlePath.TrimEnd([char[]]@('\', '/'))
    if (-not [String]::Equals($handleComparable, $expectedComparable, [StringComparison]::OrdinalIgnoreCase)) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence sidecar handle path changed during validation'
    }
}

function Open-OfficialNativeLoadStream {
    param([string]$Path)
    # .NET Framework used by PowerShell 5.1 rejects the numeric
    # FileOptions.OpenReparsePoint flag in FileStream, so use the equivalent
    # Win32 FILE_FLAG_OPEN_REPARSE_POINT at handle creation and wrap that
    # already-open handle in a read-only FileStream.
    Initialize-OfficialNativeLoadNativeMethods
    $handle = [RemoteOps.NativeMethods]::CreateFile(
        $Path,
        [uint32]2147483648,
        [uint32]0x00000001,
        [IntPtr]::Zero,
        [uint32]3,
        [uint32](0x00000080 -bor 0x00200000),
        [IntPtr]::Zero
    )
    if ($null -eq $handle -or $handle.IsInvalid) {
        $lastError = [Runtime.InteropServices.Marshal]::GetLastWin32Error()
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            "official native-load evidence sidecar could not be opened with OpenReparsePoint (win32=$lastError)"
    }
    # FileStream takes ownership of the SafeFileHandle; the final argument is
    # isAsync and must remain false because CreateFileW opened a synchronous handle.
    try { return [IO.FileStream]::new($handle, [IO.FileAccess]::Read, 4096, $false) }
    catch {
        $handle.Dispose()
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence sidecar handle could not be wrapped'
    }
}

function Assert-OfficialNativeLoadEvidence {
    param([string]$Path, [string]$ImageTag)
    if ([string]::IsNullOrWhiteSpace($Path)) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_MISSING' `
            'a company-official native-load evidence sidecar is required before FE-012 packaging'
    }
    $fullPath = Get-NormalizedOfficialNativeLoadPath $Path
    $repoRootFullPath = [IO.Path]::GetFullPath($repoRoot).TrimEnd('\')
    $repoPathPrefix = $repoRootFullPath + '\'
    $isRepoPath = [String]::Equals($fullPath, $repoRootFullPath, [StringComparison]::OrdinalIgnoreCase) -or
        $fullPath.StartsWith($repoPathPrefix, [StringComparison]::OrdinalIgnoreCase)
    if ($isRepoPath) {
        $relativePath = if ([String]::Equals($fullPath, $repoRootFullPath, [StringComparison]::OrdinalIgnoreCase)) {
            '.'
        }
        else {
            $fullPath.Substring($repoPathPrefix.Length).Replace('\', '/')
        }
        # Keep the tracked-path check explicit: ignored repository paths are
        # rejected by the lexical guard above as well, and must not become a
        # trusted evidence channel merely because they are not tracked.
        $gitErrorPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            & git -C $repoRoot ls-files --error-unmatch -- $relativePath 2>$null | Out-Null
        }
        finally { $ErrorActionPreference = $gitErrorPreference }
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence must be an external sidecar; repo paths are not allowed'
    }
    if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_MISSING' `
            "official native-load evidence sidecar is missing: $Path"
    }
    try {
        $item = Get-Item -LiteralPath $fullPath -Force -ErrorAction Stop
        if ($item.PSIsContainer -or (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
                "official native-load evidence sidecar is not a regular file: $Path"
        }
        $parent = $item.Directory
        while ($null -ne $parent) {
            $parentItem = Get-Item -LiteralPath $parent.FullName -Force -ErrorAction Stop
            if (($parentItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
                    "official native-load evidence sidecar parent is a reparse point: $($parent.FullName)"
            }
            if ($null -eq $parentItem.Parent) { break }
            $parent = $parentItem.Parent
        }
        # Hold a read-only handle while parsing so a validated sidecar cannot
        # be replaced or deleted during the read. OpenReparsePoint plus the
        # handle-held identity/attribute recheck closes the pre-open path
        # validation TOCTOU; parent checks above still reject aliases before
        # this handle opens.
        $stream = Open-OfficialNativeLoadStream -Path $fullPath
        try {
            Assert-OfficialNativeLoadHandle -Stream $stream -ExpectedPath $fullPath
            $reader = [IO.StreamReader]::new($stream, [Text.Encoding]::UTF8, $true)
            try { $evidence = $reader.ReadToEnd() | ConvertFrom-Json }
            finally { $reader.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    catch {
        if ($_.Exception.Message -like 'BLOCKED:*') { throw }
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            "official native-load evidence sidecar is not valid JSON: $Path"
    }

    $schema = [string](Get-OfficialNativeLoadProperty $evidence 'schema')
    $result = [string](Get-OfficialNativeLoadProperty $evidence 'result')
    $origin = [string](Get-OfficialNativeLoadProperty $evidence 'evidence_origin')
    $loadMethod = [string](Get-OfficialNativeLoadProperty $evidence 'load_method')
    $sourceCommit = [string](Get-OfficialNativeLoadProperty $evidence 'source_commit')
    $evidenceImageTag = [string](Get-OfficialNativeLoadProperty $evidence 'image_tag')
    $manifestSha = [string](Get-OfficialNativeLoadProperty $evidence 'manifest_sha256')
    $daemonVersion = [string](Get-OfficialNativeLoadProperty $evidence 'daemon_version')
    $runtimeGate = [string](Get-OfficialNativeLoadProperty $evidence 'native_load_runtime_gate')
    $archiveCount = [int](Get-OfficialNativeLoadProperty $evidence 'native_load_archive_count')
    $scope = [string](Get-OfficialNativeLoadProperty $evidence 'validation_scope')
    $cleanInstall = [string](Get-OfficialNativeLoadProperty $evidence 'clean_install')
    $primaryHealth = [string](Get-OfficialNativeLoadProperty $evidence 'primary_docker_health')
    $expectedImages = @(Get-OfficialNativeLoadImageSet $ImageTag)
    $images = @((Get-OfficialNativeLoadProperty $evidence 'images'))
    $invalid =
        -not [String]::Equals($schema, 'fe012-official-native-load-v1', [StringComparison]::Ordinal) -or
        -not [String]::Equals($result, 'PASS', [StringComparison]::Ordinal) -or
        -not [String]::Equals($origin, 'COMPANY_OFFICIAL_NATIVE_LOAD', [StringComparison]::Ordinal) -or
        -not [String]::Equals($loadMethod, 'docker-load', [StringComparison]::Ordinal) -or
        $sourceCommit -notmatch '^[0-9a-fA-F]{40}$' -or
        -not [String]::Equals($evidenceImageTag, $ImageTag, [StringComparison]::Ordinal) -or
        $manifestSha -notmatch '^[0-9a-fA-F]{64}$' -or
        -not [String]::Equals($daemonVersion, '29.1.3', [StringComparison]::Ordinal) -or
        -not [String]::Equals($runtimeGate, 'PASS', [StringComparison]::Ordinal) -or
        $archiveCount -ne 8 -or
        -not [String]::Equals($scope, 'EXISTING_HOST_UPGRADE', [StringComparison]::Ordinal) -or
        -not [String]::Equals($cleanInstall, 'DEFERRED_NOT_REQUIRED_FOR_CURRENT_UPGRADE', [StringComparison]::Ordinal) -or
        -not [String]::Equals($primaryHealth, 'PASS', [StringComparison]::Ordinal)
    if ($invalid -or $images.Count -ne 8) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence must be a company-scoped PASS for the complete eight-image set'
    }
    $actualImages = @($images | ForEach-Object { [string](Get-OfficialNativeLoadProperty $_ 'image') })
    if (@(Compare-Object $expectedImages $actualImages -CaseSensitive).Count -ne 0) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
            'official native-load evidence image tags do not match the FE-012 eight-image set'
    }
    foreach ($image in $images) {
        $imageId = [string](Get-OfficialNativeLoadProperty $image 'image_id')
        $nativeLoad = [string](Get-OfficialNativeLoadProperty $image 'native_load')
        if ($imageId -notmatch '^(?i:sha256:[0-9a-f]{64})$' -or
            -not [String]::Equals($nativeLoad, 'PASS', [StringComparison]::Ordinal)) {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' `
                'every evidence image must contain a full image ID and native_load=PASS'
        }
    }
    return $evidence
}

function Assert-OfficialNativeLoadEvidenceBinding {
    param(
        [object]$Evidence,
        [object[]]$ManifestEntries,
        [string]$ManifestPath,
        [string]$SourceCommit,
        [string]$ImageTag
    )
    $evidenceSourceCommit = [string](Get-OfficialNativeLoadProperty $Evidence 'source_commit')
    $manifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $ManifestPath).Hash.ToLowerInvariant()
    $evidenceManifestSha = [string](Get-OfficialNativeLoadProperty $Evidence 'manifest_sha256')
    $evidenceImageTag = [string](Get-OfficialNativeLoadProperty $Evidence 'image_tag')
    if ($evidenceSourceCommit.ToLowerInvariant() -ne $SourceCommit.ToLowerInvariant() -or
        $evidenceManifestSha.ToLowerInvariant() -ne $manifestSha -or
        -not [String]::Equals($evidenceImageTag, $ImageTag, [StringComparison]::Ordinal)) {
        Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_MISMATCH' `
            'official native-load evidence is not bound to this source commit, image tag, or image Manifest'
    }
    foreach ($load in @((Get-OfficialNativeLoadProperty $Evidence 'images'))) {
        $image = [string](Get-OfficialNativeLoadProperty $load 'image')
        $matchingEntries = @($ManifestEntries | Where-Object {
                [String]::Equals([string]$_.image, $image, [StringComparison]::Ordinal)
            })
        if ($matchingEntries.Count -ne 1) {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_MISMATCH' `
                "official native-load evidence image does not match exactly one MANIFEST entry: $image"
        }
        $entry = $matchingEntries[0]
        $loadId = ([string](Get-OfficialNativeLoadProperty $load 'image_id')).ToLowerInvariant()
        if ($loadId -ne ([string]$entry.image_id).ToLowerInvariant()) {
            Throw-OfficialNativeLoadEvidenceBlocked 'OFFICIAL_NATIVE_LOAD_EVIDENCE_MISMATCH' `
                "official native-load evidence Image ID does not match MANIFEST.json: $image"
        }
    }
}

function Throw-ApprovedRollbackEvidenceBlocked {
    param([string]$Code, [string]$Message)
    [Console]::WriteLine('PACKAGE_PENDING')
    [Console]::WriteLine("BLOCKED_CODE=$Code")
    throw "BLOCKED: $Message"
}

function Assert-ApprovedRollbackEvidence {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) {
        Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_MISSING' `
            'CONTROLLED_RELEASE requires external approved rollback evidence'
    }
    $fullPath = Get-NormalizedOfficialNativeLoadPath $Path
    $repoRootFullPath = [IO.Path]::GetFullPath($repoRoot).TrimEnd([char[]]@('\', '/'))
    $repoPathPrefix = $repoRootFullPath + [IO.Path]::DirectorySeparatorChar
    if ([String]::Equals($fullPath, $repoRootFullPath, [StringComparison]::OrdinalIgnoreCase) -or
        $fullPath.StartsWith($repoPathPrefix, [StringComparison]::OrdinalIgnoreCase)) {
        Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_INVALID' `
            'approved rollback evidence must be external to the repository'
    }
    if (-not (Test-Path -LiteralPath $fullPath -PathType Leaf)) {
        Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_MISSING' `
            'approved rollback evidence file is missing'
    }
    try {
        $item = Get-Item -LiteralPath $fullPath -Force -ErrorAction Stop
        if ($item.PSIsContainer -or (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
            Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_INVALID' `
                'approved rollback evidence must be a regular file'
        }
        $parent = $item.Directory
        while ($null -ne $parent) {
            $parentItem = Get-Item -LiteralPath $parent.FullName -Force -ErrorAction Stop
            if (($parentItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
                Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_INVALID' `
                    'approved rollback evidence parent must not be a reparse point'
            }
            if ($null -eq $parentItem.Parent) { break }
            $parent = $parentItem.Parent
        }
        $stream = Open-OfficialNativeLoadStream -Path $fullPath
        try {
            Assert-OfficialNativeLoadHandle -Stream $stream -ExpectedPath $fullPath
            $strictUtf8 = New-Object Text.UTF8Encoding($false, $true)
            $reader = [IO.StreamReader]::new($stream, $strictUtf8, $true)
            try { $evidence = $reader.ReadToEnd() | ConvertFrom-Json }
            finally { $reader.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    catch {
        if ($_.Exception.Message -like 'BLOCKED:*approved rollback*') { throw }
        Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_INVALID' `
            'approved rollback evidence must be valid UTF-8 JSON'
    }

    $requiredProperties = @(
        'schema', 'result', 'approved_by', 'approved_at_utc',
        'file_name', 'source_commit', 'package_sha256', 'manifest_sha256'
    )
    $actualProperties = @($evidence.PSObject.Properties | ForEach-Object { $_.Name })
    if (@(Compare-Object $requiredProperties $actualProperties -CaseSensitive).Count -ne 0) {
        Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_INVALID' `
            'approved rollback evidence properties do not match fe012-approved-rollback-v1'
    }
    $schema = [string](Get-OfficialNativeLoadProperty $evidence 'schema')
    $result = [string](Get-OfficialNativeLoadProperty $evidence 'result')
    $approvedBy = [string](Get-OfficialNativeLoadProperty $evidence 'approved_by')
    $approvedAtUtc = [string](Get-OfficialNativeLoadProperty $evidence 'approved_at_utc')
    $fileName = [string](Get-OfficialNativeLoadProperty $evidence 'file_name')
    $sourceCommit = [string](Get-OfficialNativeLoadProperty $evidence 'source_commit')
    $packageSha = [string](Get-OfficialNativeLoadProperty $evidence 'package_sha256')
    $manifestSha = [string](Get-OfficialNativeLoadProperty $evidence 'manifest_sha256')
    $parsedApprovalTime = [DateTimeOffset]::MinValue
    $validApprovalTime = $approvedAtUtc -match '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?Z$' -and
        [DateTimeOffset]::TryParse(
            $approvedAtUtc,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::AssumeUniversal -bor [Globalization.DateTimeStyles]::AdjustToUniversal,
            [ref]$parsedApprovalTime
        )
    if (-not [String]::Equals($schema, 'fe012-approved-rollback-v1', [StringComparison]::Ordinal) -or
        -not [String]::Equals($result, 'PASS', [StringComparison]::Ordinal) -or
        -not [String]::Equals($approvedBy, 'PROJECT_MANAGER', [StringComparison]::Ordinal) -or
        -not $validApprovalTime -or
        -not [String]::Equals($fileName, 'FE-012-remote-ops-v0.9.0-r5.zip', [StringComparison]::Ordinal) -or
        $sourceCommit -notmatch '^[0-9a-f]{40}$' -or
        $packageSha -notmatch '^[0-9a-f]{64}$' -or
        $manifestSha -notmatch '^[0-9a-f]{64}$') {
        Throw-ApprovedRollbackEvidenceBlocked 'APPROVED_ROLLBACK_EVIDENCE_INVALID' `
            'approved rollback evidence identity or approval fields are invalid'
    }
    return [ordered]@{
        schema = $schema
        result = $result
        approved_by = $approvedBy
        approved_at_utc = $approvedAtUtc
        file_name = $fileName
        source_commit = $sourceCommit
        package_sha256 = $packageSha
        manifest_sha256 = $manifestSha
    }
}

$validatedOfficialNativeLoadEvidence = Assert-OfficialNativeLoadEvidence -Path $OfficialNativeLoadEvidence -ImageTag $ImageTag
$approvedRollbackSnapshot = $null
if ($ReleaseRole -ceq 'CONTROLLED_RELEASE') {
    $approvedRollbackSnapshot = Assert-ApprovedRollbackEvidence -Path $ApprovedRollbackEvidence
}
elseif (-not [string]::IsNullOrWhiteSpace($ApprovedRollbackEvidence)) {
    throw 'ROLLBACK_BASELINE must not accept ApprovedRollbackEvidence'
}
$imageRoot = (Resolve-Path (Join-Path $repoRoot $ImageDirectory)).Path
$jarPath = (Resolve-Path (Join-Path $repoRoot $ExtensionJar)).Path
$stageRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe012-package-' + [guid]::NewGuid().ToString('N'))
$manifestPath = Join-Path $stageRoot 'MANIFEST-SHA256.txt'
$stageRootOwnerMarker = "$stageRoot.owner"
$stageRootTransactionId = [guid]::NewGuid().ToString('N')
$stageRootCreated = $false
$stageRootMarkerCreated = $false
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

Import-Module (Join-Path $PSScriptRoot 'P2ImageProvenance.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackageEnv.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackagePublish.psm1') -Force

function Assert-StageRootPath {
    $fullRoot = [IO.Path]::GetFullPath($script:stageRoot).TrimEnd([char[]]@('\', '/'))
    $tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd([char[]]@('\', '/'))
    $prefix = $tempRoot + [IO.Path]::DirectorySeparatorChar
    $leaf = Split-Path -Leaf $fullRoot
    if (-not $fullRoot.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase) -or
        $leaf -notmatch '^fe012-package-[0-9a-f]{32}$') {
        throw "stage root path is outside the owned FE-012 temporary namespace: $($script:stageRoot)"
    }
    return $fullRoot
}

function Get-StageRootOwnerMarkerContent {
    $fullRoot = Assert-StageRootPath
    return "fe012-package-stage-v1`n$($fullRoot.ToLowerInvariant())`n$($script:stageRootTransactionId)`n"
}

function New-StageRootWithOwnerMarker {
    $fullRoot = Assert-StageRootPath
    $marker = [IO.Path]::GetFullPath($script:stageRootOwnerMarker)
    if (Test-Path -LiteralPath $fullRoot) {
        throw "stage root already exists: $fullRoot"
    }
    if (Test-Path -LiteralPath $marker) {
        throw "stage root owner marker already exists: $marker"
    }
    New-Item -ItemType Directory -Path $fullRoot -ErrorAction Stop | Out-Null
    $script:stageRootCreated = $true
    $markerStream = $null
    try {
        $markerStream = [IO.File]::Open(
            $marker,
            [IO.FileMode]::CreateNew,
            [IO.FileAccess]::Write,
            [IO.FileShare]::None)
        $markerBytes = $utf8NoBom.GetBytes((Get-StageRootOwnerMarkerContent))
        $markerStream.Write($markerBytes, 0, $markerBytes.Length)
        $markerStream.Flush($true)
        $script:stageRootMarkerCreated = $true
    }
    finally {
        if ($null -ne $markerStream) { $markerStream.Dispose() }
    }
}

function Assert-StageRootTreeSafe([IO.DirectoryInfo]$Directory) {
    foreach ($entry in $Directory.EnumerateFileSystemInfos()) {
        if (($entry.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "refusing to remove a reparse point inside stage root: $($entry.FullName)"
        }
        if ($entry -is [IO.DirectoryInfo]) {
            Assert-StageRootTreeSafe $entry
        }
    }
}

function Assert-StageRootOwned {
    if (-not $script:stageRootCreated -or -not $script:stageRootMarkerCreated) {
        throw 'stage root ownership was not established by this transaction'
    }
    $fullRoot = Assert-StageRootPath
    $rootInfo = Get-Item -LiteralPath $fullRoot -Force -ErrorAction Stop
    if (-not $rootInfo.PSIsContainer -or
        (($rootInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "stage root is not a regular non-reparse directory: $fullRoot"
    }
    $parent = $rootInfo.Parent
    while ($null -ne $parent) {
        if (($parent.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0) {
            throw "stage root parent is a reparse point: $($parent.FullName)"
        }
        $parent = $parent.Parent
    }
    $marker = [IO.Path]::GetFullPath($script:stageRootOwnerMarker)
    $markerInfo = Get-Item -LiteralPath $marker -Force -ErrorAction Stop
    if ($markerInfo.PSIsContainer -or
        (($markerInfo.Attributes -band [IO.FileAttributes]::ReparsePoint) -ne 0)) {
        throw "stage root owner marker is not a regular non-reparse file: $marker"
    }
    $actualMarker = [IO.File]::ReadAllText($marker)
    if (-not [String]::Equals($actualMarker, (Get-StageRootOwnerMarkerContent), [StringComparison]::Ordinal)) {
        throw "stage root owner marker does not match the transaction: $marker"
    }
    Assert-StageRootTreeSafe $rootInfo
}

function Remove-OwnedStageRoot {
    if (-not $script:stageRootCreated) { return }
    try {
        Assert-StageRootOwned
        $fullRoot = Assert-StageRootPath
        Remove-Item -LiteralPath $fullRoot -Recurse -Force -ErrorAction Stop
        if (Test-Path -LiteralPath $fullRoot) {
            throw "stage root remains after cleanup: $fullRoot"
        }
        $marker = [IO.Path]::GetFullPath($script:stageRootOwnerMarker)
        Remove-Item -LiteralPath $marker -Force -ErrorAction Stop
        if (Test-Path -LiteralPath $marker) {
            throw "stage root owner marker remains after cleanup: $marker"
        }
        $script:stageRootCreated = $false
        $script:stageRootMarkerCreated = $false
    }
    catch {
        Write-Output 'BLOCKED_CODE=STAGE_ROOT_CLEANUP_FAILED'
        throw "BLOCKED: FE-012 stage root cleanup failed: $($_.Exception.Message)"
    }
}

function Test-Fe012ExcludedPath {
    param([string]$RelativePath)
    $path = $RelativePath.Replace('\', '/')
    return $path -match '^deploy/p2-003/fe012-04-poc(?:/|$)' -or
        # The repository's historical offline-images directory is an input
        # from an earlier release.  Copy only the freshly validated image
        # set below so stale tar archives cannot accompany the new Manifest.
        $path -match '^deploy/p2-003/offline-images(?:/|$)' -or
        $path -match '^gateway/app/poc(?:/|$)' -or
        $path -match '^gateway/tests/.*poc' -or
        $path -match '^gateway/guacamole-extension/poc(?:/|$)' -or
        $path -match '^gateway/guacamole-extension/production/.*/poc(?:/|$)' -or
        $path -match '^gateway/guacamole-extension/production/.*/.*poc.*$' -or
        $path -match '^deploy/p2-003/offline-images/.*poc.*' -or
        $path -match '^extensions/.*poc.*\.(jar|sha256)$'
}

function Copy-TrackedFile {
    param([string]$RelativePath, [string]$DestinationRelativePath = $RelativePath)
    $source = Join-Path $repoRoot $RelativePath
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing package entry: $RelativePath" }
    git -C $repoRoot -c core.quotePath=false ls-files --error-unmatch -- $RelativePath | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "Package entry is not tracked: $RelativePath" }
    $target = Join-Path $stageRoot $DestinationRelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
    Copy-Item -LiteralPath $source -Destination $target -Force
}

function Copy-TrackedTree {
    param([string]$RelativeRoot)
    $files = @(git -C $repoRoot -c core.quotePath=false ls-files -- $RelativeRoot)
    if ($LASTEXITCODE -ne 0 -or $files.Count -eq 0) { throw "No tracked files under $RelativeRoot" }
    $copied = 0
    foreach ($relativeValue in $files) {
        $relative = ([string]$relativeValue).Replace('\', '/')
        if (Test-Fe012ExcludedPath $relative) { continue }
        Copy-TrackedFile $relative
        $copied++
    }
    if ($copied -eq 0) { throw "All tracked files under $RelativeRoot were excluded" }
}

function Copy-TrackedFilesByPattern {
    param(
        [string]$RelativeRoot,
        [string]$Pattern,
        [string]$ExcludePattern = '',
        [string]$ExcludeContentMarker = ''
    )
    $root = Join-Path $repoRoot $RelativeRoot
    $matches = @(Get-ChildItem -LiteralPath $root -Recurse -File | Where-Object {
        $_.Name -like $Pattern -and
        ([string]::IsNullOrWhiteSpace($ExcludePattern) -or $_.Name -notlike $ExcludePattern)
    })
    if ($matches.Count -eq 0) { throw "Expected at least one tracked file matching $RelativeRoot/$Pattern" }
    foreach ($match in $matches) {
        if (-not [string]::IsNullOrWhiteSpace($ExcludeContentMarker) -and
            [IO.File]::ReadAllText($match.FullName) -match ('(?m)^' + [regex]::Escape($ExcludeContentMarker) + '\r?$')) {
            continue
        }
        $relative = $match.FullName.Substring($repoRoot.Length + 1).Replace('\', '/')
        if (Test-Fe012ExcludedPath $relative) { continue }
        Copy-TrackedFile $relative
    }
}

function Copy-Fe012Docs {
    # Keep one cumulative company guide and the supporting FE-009C/FE-011 /
    # FE-012 history needed to execute and audit the trial.  The POC runtime
    # tree is deliberately not copied by Copy-TrackedTree above.
    Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009A-*.md'
    Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009B-*.md'
    Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009C-*.md'
    Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0058-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0060-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0061-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0062-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0064-*.md'
    Copy-TrackedFilesByPattern 'docs/development' 'FE-009A-*.md'
    Copy-TrackedFilesByPattern 'docs/development' 'FE-009B-*.md'
    Copy-TrackedFilesByPattern 'docs/development' 'FE-009C-*.md'
    Copy-TrackedFilesByPattern 'docs/reports' 'FE-009A-*.md'
    Copy-TrackedFilesByPattern 'docs/reports' 'FE-009B-*.md'
    Copy-TrackedFilesByPattern 'docs/reports' 'FE-009C-*.md'
    Copy-TrackedFilesByPattern 'docs/reports' 'FE-009-*.md'

    Copy-TrackedFilesByPattern 'docs/tasks' 'FE-011-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0065-*.md'
    Copy-TrackedFilesByPattern 'docs/development' 'FE-011-*.md'
    Copy-TrackedFilesByPattern 'docs/reports' 'FE-011-*.md'

    Copy-TrackedFilesByPattern 'docs/tasks' 'FE-012-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0066-*.md'
    Copy-TrackedFilesByPattern 'docs/adr' 'ADR-0067-*.md'
    $oppositeEntryMarker = if ($ReleaseRole -ceq 'ROLLBACK_BASELINE') {
        'FE012_COMPANY_ENTRY=YES'
    }
    else {
        'FE012_ROLLBACK_ENTRY=YES'
    }
    Copy-TrackedFilesByPattern 'docs/development' 'FE-012-*.md' '' $oppositeEntryMarker
    # Keep source ASCII for Windows PowerShell 5.1 UTF-8-without-BOM parsing.
    $companyIterationGuide = ([char[]]@(0x516c,0x53f8,0x65e5,0x5e38,0x8fed,0x4ee3,0x89c4,0x5219) -join '') + '.md'
    Copy-TrackedFilesByPattern 'docs/development' $companyIterationGuide
    Copy-TrackedFilesByPattern 'docs/reports' 'FE-012-*.md'
}

function Normalize-DeploymentText {
    param([string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or
        $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    foreach ($file in $files) {
        $text = [IO.File]::ReadAllText($file.FullName)
        [IO.File]::WriteAllText($file.FullName, $text.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
    }
}

function Assert-NoCrlfDeploymentText {
    param([string]$Root)
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or
        $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    foreach ($file in $files) {
        $bytes = [IO.File]::ReadAllBytes($file.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                throw "CRLF in deployment file: $($file.FullName)"
            }
        }
    }
}

function Assert-Utf8LfManifest {
    param([string]$Path)
    $bytes = [IO.File]::ReadAllBytes($Path)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xef -and $bytes[1] -eq 0xbb -and $bytes[2] -eq 0xbf) {
        throw "UTF-8 BOM in package Manifest: $Path"
    }
    for ($index = 1; $index -lt $bytes.Length; $index++) {
        if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
            throw "CRLF in package Manifest: $Path"
        }
    }
    $strictUtf8 = New-Object System.Text.UTF8Encoding($false, $true)
    try { $null = $strictUtf8.GetString($bytes) }
    catch { throw "Manifest is not valid UTF-8: $Path" }
}

function Assert-ExtensionJarSourceCommit {
    param([string]$JarPath, [string]$SourceCommit)
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = $null
    try {
        $archive = [IO.Compression.ZipFile]::OpenRead($JarPath)
        $manifestEntry = @($archive.Entries | Where-Object { $_.FullName -ieq 'META-INF/MANIFEST.MF' })
        if ($manifestEntry.Count -ne 1) { throw 'Extension JAR source commit binding is invalid' }
        $reader = New-Object IO.StreamReader($manifestEntry[0].Open(), [Text.Encoding]::UTF8)
        try { $manifestText = $reader.ReadToEnd() } finally { $reader.Dispose() }
        $matches = [regex]::Matches($manifestText, '(?im)^RemoteOps-Source-Commit:[ \t\r]*([0-9a-f]{40})[ \t\r]*$')
        if ($matches.Count -ne 1 -or $matches[0].Groups[1].Value -ne $SourceCommit) {
            throw 'Extension JAR source commit binding is invalid'
        }
    }
    catch [System.IO.InvalidDataException] { throw 'Extension JAR source commit binding is invalid' }
    finally {
        if ($null -ne $archive) { $archive.Dispose() }
    }
}

function Assert-FrozenWorktree {
    $changes = @(git -C $repoRoot status --porcelain=v1 --untracked-files=all)
    if ($LASTEXITCODE -ne 0) { throw 'Unable to inspect source worktree' }
    $unexpected = @($changes | Where-Object {
        $line = [string]$_
        if ($line.Length -lt 3) { return $false }
        $path = $line.Substring(3).Replace('\', '/')
        $path -ne 'skills-lock.json' -and $path -notlike '.agents/*' -and $path -notlike 'evidence/*'
    })
    if ($unexpected.Count -ne 0) {
        throw "Worktree is not frozen; commit or remove package-relevant changes: $($unexpected -join '; ')"
    }
}

New-Item -ItemType Directory -Force -Path $outputRoot | Out-Null
try {
    New-StageRootWithOwnerMarker
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve full source commit' }
    Assert-FrozenWorktree

    $imageSourceFile = Join-Path $imageRoot 'SOURCE-COMMIT.txt'
    $imageManifestFile = Join-Path $imageRoot 'MANIFEST.json'
    if (-not (Test-Path -LiteralPath $imageSourceFile -PathType Leaf)) { throw 'Image SOURCE-COMMIT.txt is missing' }
    if (-not (Test-Path -LiteralPath $imageManifestFile -PathType Leaf)) { throw 'Image MANIFEST.json is missing' }
    $imageSource = (Get-Content -Raw -LiteralPath $imageSourceFile).Trim()
    if ($imageSource -ne $sourceCommit) { throw "Image source commit $imageSource does not match $sourceCommit" }
    $imageManifest = Get-Content -Raw -LiteralPath $imageManifestFile | ConvertFrom-Json
    $expectedFrontend = "remote-ops/frontend:$ImageTag"
    if ([string]::IsNullOrWhiteSpace($FrontendImage)) { $FrontendImage = $expectedFrontend }
    if ($FrontendImage -ne $expectedFrontend) { throw 'FrontendImage must use the same ImageTag as API and Gateway' }
    Assert-P2ImageManifest -Entries @($imageManifest) -SourceCommit $sourceCommit `
        -ApiImage "remote-ops/api:$ImageTag" -GatewayImage "remote-ops/gateway:$ImageTag" `
        -FrontendImage $FrontendImage -ArchiveRoot $imageRoot -GitRepository $repoRoot
    Assert-OfficialNativeLoadEvidenceBinding -Evidence $validatedOfficialNativeLoadEvidence `
        -ManifestEntries @($imageManifest) -ManifestPath $imageManifestFile `
        -SourceCommit $sourceCommit -ImageTag $ImageTag

    Copy-TrackedTree 'backend'
    Copy-TrackedTree 'gateway'
    Copy-TrackedTree 'frontend'
    Copy-TrackedTree 'deploy/p2-003'
    Set-P2PackageImageTag -EnvPath (Join-Path $stageRoot 'deploy/p2-003/.env.example') -ImageTag $ImageTag
    Assert-P2PackageEnvImageManifest -EnvPath (Join-Path $stageRoot 'deploy/p2-003/.env.example') -Entries @($imageManifest)
    Copy-Fe012Docs

    $imageStage = Join-Path $stageRoot 'deploy/p2-003/offline-images'
    New-Item -ItemType Directory -Force -Path $imageStage | Out-Null
    foreach ($file in @(Get-ChildItem -LiteralPath $imageRoot -File)) {
        if ($file.Extension -eq '.zip') { throw 'Nested ZIP is forbidden in FE-012 package' }
        Copy-Item -LiteralPath $file.FullName -Destination (Join-Path $imageStage $file.Name) -Force
    }

    $jarTarget = Join-Path $stageRoot 'extensions/remote-ops-guacamole.jar'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $jarTarget) | Out-Null
    Copy-Item -LiteralPath $jarPath -Destination $jarTarget -Force
    Assert-ExtensionJarSourceCommit $jarTarget $sourceCommit
    $jarSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarTarget).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $stageRoot 'extensions/remote-ops-guacamole.jar.sha256'), "$jarSha  remote-ops-guacamole.jar`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $stageRoot 'SOURCE-COMMIT.txt'), "$sourceCommit`n", [Text.Encoding]::ASCII)

    $entryGuides = @(Get-ChildItem -LiteralPath (Join-Path $stageRoot 'docs/development') -File |
        Where-Object {
            $_.Name -like 'FE-012-*.md' -and
            [IO.File]::ReadAllText($_.FullName) -match ('(?m)^' + [regex]::Escape($releaseContract.EntryMarker) + '\r?$')
        })
    if ($entryGuides.Count -ne 1) { throw "FE-012 $ReleaseRole entry manual must be unique" }
    $entryGuideText = [IO.File]::ReadAllText($entryGuides[0].FullName)
    $entryGuideRelative = $entryGuides[0].FullName.Substring($stageRoot.Length + 1).Replace('\', '/')
    if ($entryGuideText -notmatch ('(?m)^RELEASE_ROLE=' + [regex]::Escape($ReleaseRole) + '\r?$')) {
        throw "FE-012 $ReleaseRole entry manual has the wrong RELEASE_ROLE"
    }

    if ($ReleaseRole -ceq 'ROLLBACK_BASELINE') {
        if ($entryGuideText -notmatch '(?m)^ROLLBACK_TARGET=BLOCKED\r?$') {
            throw 'FE-012 rollback-baseline manual must freeze ROLLBACK_TARGET=BLOCKED'
        }
    }
    else {
        $snapshotRelative = 'release/APPROVED-ROLLBACK.json'
        $snapshotPath = Join-Path $stageRoot $snapshotRelative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $snapshotPath) | Out-Null
        [IO.File]::WriteAllText(
            $snapshotPath,
            (($approvedRollbackSnapshot | ConvertTo-Json -Depth 4) + "`n"),
            $utf8NoBom
        )
        $rollbackGuideFields = [ordered]@{
            ROLLBACK_TARGET_PACKAGE = $approvedRollbackSnapshot.file_name
            ROLLBACK_TARGET_SOURCE_COMMIT = $approvedRollbackSnapshot.source_commit
            ROLLBACK_TARGET_PACKAGE_SHA256 = $approvedRollbackSnapshot.package_sha256
            ROLLBACK_TARGET_MANIFEST_SHA256 = $approvedRollbackSnapshot.manifest_sha256
        }
        foreach ($field in $rollbackGuideFields.GetEnumerator()) {
            $pattern = '(?m)^' + [regex]::Escape([string]$field.Key) + '=' + [regex]::Escape([string]$field.Value) + '\r?$'
            if ($entryGuideText -notmatch $pattern) {
                throw "FE-012 controlled-release manual does not bind approved r5 $($field.Key)"
            }
        }
    }

    $readme = @(
        "# FE-012 Remote Ops delivery v$Version",
        '',
        'ReleaseFamily: FE-012',
        "Package-Version: $Version",
        "Release-Role: $ReleaseRole",
        "Source Git commit: $sourceCommit",
        'Images are linux/amd64 offline TARs; the company Ubuntu host must not pull or build images.',
        'This package contains the cumulative FE-009C, FE-011 and FE-012 internal trial runtime and release evidence.',
        'The formal production extension JAR is bound to the same frozen source commit; FE-012-04 POC is not included.',
        "Execution entry: read $entryGuideRelative first; it is the only FE-012 $ReleaseRole entry.",
        'Do not add real credentials, hospital data, IPs, tokens, certificates or runtime logs to this package.',
        $(if ($ReleaseRole -ceq 'ROLLBACK_BASELINE') {
            'Formal-Trial-Candidate: NO'
        }
        else {
            'Formal-Trial-Candidate: YES'
        }),
        $(if ($ReleaseRole -ceq 'ROLLBACK_BASELINE') {
            'This package is only an approved rollback-baseline candidate and must not be reported as a formal trial release.'
        }
        else {
            'Company browser, Windows RDP, file transfer, audit, cleanup and rollback evidence remain COMPANY_PENDING until the entry manual is executed.'
        })
    ) -join "`n"
    [IO.File]::WriteAllText((Join-Path $stageRoot 'P2-003-DELIVERY-README.md'), "$readme`n", $utf8NoBom)

    Normalize-DeploymentText $stageRoot
    Assert-NoCrlfDeploymentText $stageRoot
    $rows = @(Get-ChildItem -LiteralPath $stageRoot -Recurse -File |
        Where-Object { $_.FullName -ne $manifestPath } |
        ForEach-Object {
            $relative = $_.FullName.Substring($stageRoot.Length + 1).Replace('\', '/')
            "$((Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant())  $relative"
        } | Sort-Object)
    [IO.File]::WriteAllText($manifestPath, (($rows -join "`n") + "`n"), $utf8NoBom)
    Assert-Utf8LfManifest $manifestPath

    $validator = Join-Path $repoRoot 'tools/validate-delivery-package.ps1'
    if (-not (Test-Path -LiteralPath $validator -PathType Leaf)) { throw 'Delivery package validator is unavailable' }
    $published = Publish-P2ValidatedPackage -ContentRoot $stageRoot -OutputRoot $outputRoot `
        -BundleName $releaseContract.BundleName -ValidatorPath $validator
    Write-Output 'RESULT: PASS'
    Write-Output "BUNDLE=$($published.BundlePath)"
    Write-Output "SHA256=$($published.BundleSha)"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "MANIFEST_ENTRIES=$($rows.Count)"
}
finally {
    Remove-OwnedStageRoot
}
