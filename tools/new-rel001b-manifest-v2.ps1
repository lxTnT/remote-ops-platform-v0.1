[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)] [string]$Repository,
    [Parameter(Mandatory = $true)] [string]$SourceCommit,
    [Parameter(Mandatory = $true)] [string]$PackageRoot,
    [Parameter(Mandatory = $true)] [string]$MetadataPath,
    [Parameter(Mandatory = $true)] [string]$OutputPath
)

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'P2ArtifactIdentity.psm1') -Force

function Read-StrictJson([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "metadata file is missing: $Path" }
    try {
        $utf8 = New-Object Text.UTF8Encoding($false, $true)
        return ([IO.File]::ReadAllText($Path, $utf8) | ConvertFrom-Json)
    }
    catch { throw "metadata JSON is invalid: $Path" }
}

function Assert-SafeRelativeFile([string]$Path) {
    if ($Path.Contains('\')) { throw "unsafe artifact_path: $Path" }
    $normalized = $Path
    if ([string]::IsNullOrWhiteSpace($normalized) -or $normalized.StartsWith('/') -or
        $normalized -match '^[A-Za-z]:/' -or $normalized -match '(^|/)\.\.(/|$)' -or
        $normalized -match '(^|/)\./' -or $normalized.Contains('//') -or $normalized.EndsWith('/')) {
        throw "unsafe artifact_path: $Path"
    }
    return $normalized
}

if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'SourceCommit must be a full 40-character commit SHA' }
$metadata = Read-StrictJson $MetadataPath
if ([int]$metadata.schema_version -ne 1 -or @($metadata.artifacts).Count -eq 0) { throw 'metadata schema is invalid' }
$seen = @{}
$entries = New-Object System.Collections.Generic.List[object]
foreach ($item in @($metadata.artifacts)) {
    $artifactId = [string]$item.artifact_id
    if ([string]::IsNullOrWhiteSpace($artifactId) -or $seen.ContainsKey($artifactId)) { throw 'metadata artifact_id is missing or duplicated' }
    $seen[$artifactId] = $true
    if ([string]$item.artifact_version -notmatch '^\S+$') { throw "metadata artifact_version is invalid: $artifactId" }
    $artifactPath = Assert-SafeRelativeFile ([string]$item.artifact_path)
    $absoluteArtifactPath = Join-Path $PackageRoot ($artifactPath.Replace('/', [IO.Path]::DirectorySeparatorChar))
    if (-not (Test-Path -LiteralPath $absoluteArtifactPath -PathType Leaf)) { throw "metadata artifact is missing: $artifactPath" }
    $toolchain = $item.toolchain_identity
    if ($toolchain -isnot [pscustomobject] -or @($toolchain.PSObject.Properties.Name).Count -eq 0) { throw "metadata toolchain_identity is missing: $artifactId" }
    $buildStatus = [string]$item.build_status
    if ($buildStatus -notin @('BUILT', 'REUSED')) { throw "metadata build_status is invalid: $artifactId" }
    if ($buildStatus -eq 'REUSED') { throw "REUSE_DISABLED: generator only emits BUILT artifacts in REL-001B" }
    $approvalStatus = [string]$item.approval_status
    if ($approvalStatus -notin @('APPROVED', 'LOCAL_ONLY')) { throw "metadata approval_status is invalid: $artifactId" }
    $identity = Get-P2ArtifactInputIdentity -Repository $Repository -SourceCommit $SourceCommit -ArtifactId $artifactId
    $sourceArtifactCommit = if ($buildStatus -eq 'BUILT') { $SourceCommit } else { [string]$item.artifact_source_commit }
    if ($sourceArtifactCommit -notmatch '^[0-9a-fA-F]{40}$') { throw "metadata artifact_source_commit is invalid: $artifactId" }
    $reused = $null
    if ($buildStatus -eq 'REUSED') {
        if ($approvalStatus -ne 'APPROVED') { throw "REUSED artifact must be APPROVED: $artifactId" }
        if ($null -eq $item.reused_from_package -or [string]$item.reused_from_package.package_name -notmatch '^\S+$' -or [string]$item.reused_from_package.package_sha256 -notmatch '^[0-9a-fA-F]{64}$') {
            throw "metadata reused_from_package is invalid: $artifactId"
        }
        $reused = [ordered]@{ package_name = [string]$item.reused_from_package.package_name; package_sha256 = ([string]$item.reused_from_package.package_sha256).ToLowerInvariant() }
    }
    elseif ($null -ne $item.reused_from_package) {
        throw "BUILT artifact must not declare reused_from_package: $artifactId"
    }
    $entries.Add([ordered]@{
        artifact_id = $artifactId
        artifact_type = [string]$identity.artifact_type
        artifact_version = [string]$item.artifact_version
        artifact_path = $artifactPath
        release_source_commit = $SourceCommit.ToLowerInvariant()
        artifact_source_commit = $sourceArtifactCommit.ToLowerInvariant()
        artifact_source_digest = [string]$identity.artifact_source_digest
        artifact_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $absoluteArtifactPath).Hash.ToLowerInvariant()
        toolchain_identity = $toolchain
        build_status = $buildStatus
        approval_status = $approvalStatus
        reused_from_package = $reused
    })
}
$manifest = [ordered]@{ schema_version = 2; release_source_commit = $SourceCommit.ToLowerInvariant(); artifacts = @($entries.ToArray()) }
$outputDirectory = Split-Path -Parent ([IO.Path]::GetFullPath($OutputPath))
New-Item -ItemType Directory -Force -Path $outputDirectory | Out-Null
$utf8NoBom = New-Object Text.UTF8Encoding($false)
[IO.File]::WriteAllText($OutputPath, ((ConvertTo-Json -InputObject $manifest -Depth 30) + "`n"), $utf8NoBom)
if (@($manifest.artifacts | Where-Object { [string]$_.build_status -eq 'REUSED' }).Count -eq 0) {
    Assert-P2ArtifactManifestV2 -ManifestPath $OutputPath -Repository $Repository -ReleaseCommit $SourceCommit -PackageRoot $PackageRoot | Out-Null
}
Write-Output 'RESULT: PASS'
Write-Output "MANIFEST_V2=$OutputPath"
Write-Output "ARTIFACT_COUNT=$(@($manifest.artifacts).Count)"
