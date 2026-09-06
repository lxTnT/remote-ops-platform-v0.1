[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Import-Module (Join-Path $PSScriptRoot 'P2ImageProvenance.psm1') -Force
$sourceCommit = (git -C $repo rev-parse HEAD).Trim()
$baselineRevision = (git -C $repo rev-parse HEAD~1).Trim()
$hexA = 'a' * 64
$hexB = 'b' * 64
$hexC = 'c' * 64
$hexD = 'd' * 64
$hexE = 'e' * 64
$hexF = 'f' * 64
$hexG = '1' * 64
$hexH = '2' * 64
$tag = 'provenance-test'

function New-Entry {
    param(
        [string]$Image,
        [string]$ImageId,
        [string]$BuildMode,
        [string]$RepoDigest = '',
        [string]$BaselineImageId = '',
        [string]$BaselineRevision = '',
        [string]$BaselineReference = ''
    )
    [pscustomobject]@{
        image = $Image
        image_id = "sha256:$ImageId"
        platform = 'linux/amd64'
        source_commit = $sourceCommit
        repo_digest = $RepoDigest
        build_mode = $BuildMode
        baseline_image_id = $BaselineImageId
        baseline_original_revision = $BaselineRevision
        baseline_reference = $BaselineReference
        archive = ($Image.Replace('/', '_').Replace(':', '_') + '-linux-amd64.tar')
        sha256 = $hexA
    }
}

function New-Manifest([switch]$Offline, [switch]$Frontend) {
    $mode = if ($Offline) { 'offline-rebase' } else { 'online' }
    $baselineId = if ($Offline) { "sha256:$hexC" } else { '' }
    $baseline = if ($Offline) { $baselineRevision } else { '' }
    $reference = if ($Offline) { 'remote-ops/api:audited-baseline' } else { '' }
    $entries = @(
        (New-Entry "remote-ops/api:$tag" $hexA $mode -BaselineImageId $baselineId -BaselineRevision $baseline -BaselineReference $reference),
        (New-Entry "remote-ops/gateway:$tag" $hexB $mode -BaselineImageId $(if ($Offline) { "sha256:$hexD" } else { '' }) -BaselineRevision $baseline -BaselineReference $(if ($Offline) { 'remote-ops/gateway:audited-baseline' } else { '' })),
        (New-Entry 'mysql:8.4' $hexC 'official' -RepoDigest "mysql@sha256:$hexC"),
        (New-Entry 'mysql:8.0' $hexD 'official' -RepoDigest "mysql@sha256:$hexD"),
        (New-Entry 'guacamole/guacamole:1.6.0' $hexE 'official' -RepoDigest "guacamole/guacamole@sha256:$hexE"),
        (New-Entry 'guacamole/guacd:1.6.0' $hexF 'official' -RepoDigest "guacamole/guacd@sha256:$hexF")
    )
    if ($Frontend) {
        $entries += New-Entry "remote-ops/frontend:$tag" $hexG 'online'
        $entries += New-Entry 'nginx:1.27-alpine' $hexH 'official' -RepoDigest "nginx@sha256:$hexH"
    }
    return $entries
}

function Expect-Failure([scriptblock]$Action, [string]$Expected) {
    try {
        & $Action
        throw 'negative case unexpectedly passed'
    }
    catch {
        if (-not $_.Exception.Message.Contains($Expected)) { throw }
    }
}

$online = New-Manifest
Assert-P2ImageManifest -Entries $online -SourceCommit $sourceCommit -GitRepository $repo
$offline = New-Manifest -Offline
Assert-P2ImageManifest -Entries $offline -SourceCommit $sourceCommit -GitRepository $repo
$frontendManifest = New-Manifest -Frontend
Assert-P2ImageManifest -Entries $frontendManifest -SourceCommit $sourceCommit -GitRepository $repo

$bad = New-Manifest -Offline
$bad[0].baseline_original_revision = 'f' * 40
Expect-Failure { Assert-P2ImageManifest -Entries $bad -SourceCommit $sourceCommit -GitRepository $repo } 'baseline revision is not in Git'
$bad = New-Manifest -Offline
$bad[0].baseline_image_id = $bad[0].image_id
Expect-Failure { Assert-P2ImageManifest -Entries $bad -SourceCommit $sourceCommit -GitRepository $repo } 'did not create a new image'
$bad = New-Manifest
$bad[2].build_mode = 'online'
Expect-Failure { Assert-P2ImageManifest -Entries $bad -SourceCommit $sourceCommit -GitRepository $repo } 'official image build_mode is invalid'
$bad = New-Manifest
$bad[0].baseline_reference = 'must-be-empty'
Expect-Failure { Assert-P2ImageManifest -Entries $bad -SourceCommit $sourceCommit -GitRepository $repo } 'baseline_reference must be empty'

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('remote-ops-provenance-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $tempRoot | Out-Null
try {
    $shellValidator = (Join-Path $repo 'deploy/p2-003/scripts/validate-image-provenance.sh').Replace('\', '/')
    $shellValidatorText = Get-Content -Raw -LiteralPath (Join-Path $repo 'deploy/p2-003/scripts/validate-image-provenance.sh')
    if (-not $shellValidatorText.Contains('actual_archive_sha') -or
        -not $shellValidatorText.Contains('loaded image archive SHA-256 differs from Manifest')) {
        throw 'loaded image provenance gate does not bind the archive SHA to its Manifest entry'
    }
    $manifest = Join-Path $tempRoot 'MANIFEST.json'
    [IO.File]::WriteAllText($manifest, (($offline | ConvertTo-Json -Depth 5).Replace("`r`n", "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
    $gitBash = 'C:\Program Files\Git\bin\bash.exe'
    if (-not (Test-Path -LiteralPath $gitBash -PathType Leaf)) { throw 'Git Bash is required for Ubuntu provenance tests' }
    & $gitBash $shellValidator manifest $manifest.Replace('\', '/') $sourceCommit
    if ($LASTEXITCODE -ne 0) { throw 'Ubuntu Manifest provenance validator rejected valid offline provenance' }
    [IO.File]::WriteAllText($manifest, (($frontendManifest | ConvertTo-Json -Depth 5).Replace("`r`n", "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
    & $gitBash $shellValidator manifest $manifest.Replace('\', '/') $sourceCommit
    if ($LASTEXITCODE -ne 0) { throw 'Ubuntu Manifest provenance validator rejected valid FE-004 provenance' }
    $invalid = New-Manifest -Offline
    $invalid[0].baseline_image_id = ''
    [IO.File]::WriteAllText($manifest, (($invalid | ConvertTo-Json -Depth 5).Replace("`r`n", "`n") + "`n"), (New-Object Text.UTF8Encoding($false)))
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $gitBash $shellValidator manifest $manifest.Replace('\', '/') $sourceCommit *> $null
        $negativeExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($negativeExitCode -eq 0) { throw 'Ubuntu Manifest provenance validator accepted missing baseline provenance' }
}
finally {
    Remove-Item -LiteralPath $tempRoot -Recurse -Force
}

$packageBuilder = Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/build-p2-003-package.ps1')
$packageValidator = Get-Content -Raw -LiteralPath (Join-Path $repo 'tools/validate-delivery-package.ps1')
foreach ($text in @($packageBuilder, $packageValidator)) {
    if (-not $text.Contains('Assert-P2ImageManifest')) { throw 'downstream package provenance gate is missing' }
}

Write-Output 'RESULT: PASS'
