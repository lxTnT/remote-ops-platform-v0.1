Set-StrictMode -Version Latest

function Assert-EmptyProvenanceField {
    param([object]$Entry, [string]$Name)
    if (-not [string]::IsNullOrWhiteSpace([string]$Entry.$Name)) {
        throw "$Name must be empty for $($Entry.image)"
    }
}

function Assert-P2ImageManifest {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [object[]]$Entries,
        [Parameter(Mandatory = $true)] [string]$SourceCommit,
        [string]$ApiImage,
        [string]$GatewayImage,
        [string]$FrontendImage,
        [string]$ArchiveRoot,
        [string]$GitRepository
    )

    if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'Manifest source commit is not a full SHA' }
    $Entries = @($Entries)
    $hasFrontend = $Entries | Where-Object { [string]$_.image -like 'remote-ops/frontend:*' }
    $expectedEntryCount = if ($hasFrontend) { 8 } else { 6 }
    if ($Entries.Count -ne $expectedEntryCount) { throw "Image Manifest must contain exactly $expectedEntryCount entries" }
    if ([string]::IsNullOrWhiteSpace($ApiImage)) {
        $matches = @($Entries | Where-Object { [string]$_.image -like 'remote-ops/api:*' })
        if ($matches.Count -ne 1) { throw 'Image Manifest must contain exactly one API image' }
        $ApiImage = [string]$matches[0].image
    }
    if ([string]::IsNullOrWhiteSpace($GatewayImage)) {
        $matches = @($Entries | Where-Object { [string]$_.image -like 'remote-ops/gateway:*' })
        if ($matches.Count -ne 1) { throw 'Image Manifest must contain exactly one Gateway image' }
        $GatewayImage = [string]$matches[0].image
    }
    if ($hasFrontend -and [string]::IsNullOrWhiteSpace($FrontendImage)) {
        if (@($hasFrontend).Count -ne 1) { throw 'Image Manifest must contain exactly one Frontend image' }
        $FrontendImage = [string]$hasFrontend.image
    }
    $apiTag = $ApiImage.Substring($ApiImage.LastIndexOf(':') + 1)
    if ($apiTag -ne $GatewayImage.Substring($GatewayImage.LastIndexOf(':') + 1)) {
        throw 'API and Gateway image tags differ'
    }
    if ($hasFrontend -and $apiTag -ne $FrontendImage.Substring($FrontendImage.LastIndexOf(':') + 1)) {
        throw 'API, Gateway and Frontend image tags differ'
    }
    $expected = @(
        $ApiImage, $GatewayImage, 'mysql:8.4', 'mysql:8.0',
        'guacamole/guacamole:1.6.0', 'guacamole/guacd:1.6.0'
    )
    if ($hasFrontend) {
        $expected += @($FrontendImage, 'nginx:1.27-alpine')
    }
    $actual = @($Entries | ForEach-Object { [string]$_.image })
    if (@(Compare-Object $expected $actual).Count -ne 0) { throw 'Image Manifest image set mismatch' }

    foreach ($entry in $Entries) {
        $image = [string]$entry.image
        if ([string]$entry.source_commit -ne $SourceCommit) { throw "source_commit mismatch for $image" }
        if ([string]$entry.platform -ne 'linux/amd64') { throw "platform mismatch for $image" }
        if ([string]$entry.image_id -notmatch '^sha256:[0-9a-f]{64}$') { throw "image_id is invalid for $image" }
        if ([string]$entry.archive -notmatch '^[A-Za-z0-9_.-]+\.tar$') { throw "archive name is unsafe for $image" }
        if ([string]$entry.sha256 -notmatch '^[0-9a-f]{64}$') { throw "archive sha256 is invalid for $image" }

        if ($image -eq $ApiImage -or $image -eq $GatewayImage -or ($hasFrontend -and $image -eq $FrontendImage)) {
            $mode = [string]$entry.build_mode
            if ($mode -notin @('online', 'offline-rebase')) { throw "custom image build_mode is invalid for $image" }
            if ($mode -eq 'online') {
                Assert-EmptyProvenanceField $entry 'baseline_image_id'
                Assert-EmptyProvenanceField $entry 'baseline_original_revision'
                Assert-EmptyProvenanceField $entry 'baseline_reference'
            }
            else {
                if ([string]$entry.baseline_image_id -notmatch '^sha256:[0-9a-f]{64}$') { throw "baseline_image_id is invalid for $image" }
                if ([string]$entry.baseline_original_revision -notmatch '^[0-9a-f]{40}$') { throw "baseline_original_revision is invalid for $image" }
                if ([string]::IsNullOrWhiteSpace([string]$entry.baseline_reference)) { throw "baseline_reference is missing for $image" }
                if ([string]$entry.baseline_image_id -eq [string]$entry.image_id) { throw "offline rebase did not create a new image for $image" }
                if (-not [string]::IsNullOrWhiteSpace($GitRepository)) {
                    $previousPreference = $ErrorActionPreference
                    $ErrorActionPreference = 'Continue'
                    try {
                        & git -C $GitRepository cat-file -e "$($entry.baseline_original_revision)`^{commit}" *> $null
                        $gitExitCode = $LASTEXITCODE
                    }
                    finally { $ErrorActionPreference = $previousPreference }
                    if ($gitExitCode -ne 0) { throw "baseline revision is not in Git for $image" }
                }
            }
        }
        else {
            if ([string]$entry.build_mode -ne 'official') { throw "official image build_mode is invalid for $image" }
            Assert-EmptyProvenanceField $entry 'baseline_image_id'
            Assert-EmptyProvenanceField $entry 'baseline_original_revision'
            Assert-EmptyProvenanceField $entry 'baseline_reference'
            if ([string]$entry.repo_digest -notmatch '@sha256:[0-9a-f]{64}$') { throw "official image repo_digest is invalid for $image" }
        }

        if (-not [string]::IsNullOrWhiteSpace($ArchiveRoot)) {
            $archive = Join-Path $ArchiveRoot ([string]$entry.archive)
            if (-not (Test-Path -LiteralPath $archive -PathType Leaf)) { throw "archive is missing for $image" }
            $actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLowerInvariant()
            if ($actualHash -ne [string]$entry.sha256) { throw "archive hash mismatch for $image" }
        }
    }
}

Export-ModuleMember -Function Assert-P2ImageManifest
