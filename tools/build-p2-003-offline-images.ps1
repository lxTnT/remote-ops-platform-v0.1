[CmdletBinding()]
param(
    [string]$OutputDirectory,
    [string]$ImageTag = 'p2-003d',
    [string]$SourceCommit,
    [switch]$NoPull,
    [switch]$ForcePull
)

$ErrorActionPreference = 'Stop'
$scriptRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if ([string]::IsNullOrWhiteSpace($OutputDirectory)) { $OutputDirectory = Join-Path $scriptRoot '..\\deploy\\p2-003\\offline-images' }
$repo = (Resolve-Path (Join-Path $scriptRoot '..')).Path
$out = [IO.Path]::GetFullPath($OutputDirectory)
New-Item -ItemType Directory -Force -Path $out | Out-Null

if ([string]::IsNullOrWhiteSpace($SourceCommit)) {
    $SourceCommit = (& git -C $repo rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0) { throw 'unable to resolve the current source commit' }
}
if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'SourceCommit must be a full 40-character commit SHA' }

function Run([string]$File, [string[]]$Arguments) {
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "command failed: $File $($Arguments -join ' ')" }
}

function Test-ImagePresent([string]$Image) {
    & docker image inspect $Image *> $null
    return ($LASTEXITCODE -eq 0)
}

Run 'docker' @('buildx','build','--platform','linux/amd64','--file',(Join-Path $repo 'deploy/p2-003/Dockerfile.app'),'--build-arg',"SOURCE_COMMIT=$SourceCommit",'--tag',"remote-ops/api:$ImageTag",'--load',$repo)
Run 'docker' @('buildx','build','--platform','linux/amd64','--file',(Join-Path $repo 'deploy/p2-003/Dockerfile.gateway'),'--build-arg',"SOURCE_COMMIT=$SourceCommit",'--tag',"remote-ops/gateway:$ImageTag",'--load',$repo)

$images = @(
    "remote-ops/api:$ImageTag",
    "remote-ops/gateway:$ImageTag",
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
    if (-not (Test-ImagePresent $image)) {
        throw "required image is unavailable after pull: $image"
    }
    $architecture = docker image inspect --format '{{.Architecture}}' $image
    if ($LASTEXITCODE -ne 0 -or $architecture -ne 'amd64') {
        throw "image is not linux/amd64: $image (architecture=$architecture)"
    }
    $safe = $image.Replace('/','_').Replace(':','_')
    $archive = Join-Path $out "$safe-linux-amd64.tar"
    Run 'docker' @('save','--output',$archive,$image)
}

$manifest = @()
foreach ($image in $images) {
    $inspect = docker image inspect --format '{{json .}}' $image | ConvertFrom-Json
    $repoDigest = @($inspect.RepoDigests) | Select-Object -First 1
    if ($image -like 'remote-ops/*') {
        $imageSource = [string]$inspect.Config.Labels.'org.opencontainers.image.revision'
        if ($imageSource -ne $SourceCommit) { throw "custom image source label mismatch: $image ($imageSource)" }
    }
    else {
        $imageSource = [string]$repoDigest
        if ([string]::IsNullOrWhiteSpace($imageSource)) { throw "official image has no immutable repo digest: $image" }
    }
    $safe = $image.Replace('/','_').Replace(':','_')
    $archive = Join-Path $out "$safe-linux-amd64.tar"
    $sha = (Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash.ToLowerInvariant()
    $manifest += [ordered]@{ image=$image; platform='linux/amd64'; source_commit=$SourceCommit; repo_digest=[string]$repoDigest; archive=(Split-Path $archive -Leaf); sha256=$sha }
}
$manifestPath = Join-Path $out 'MANIFEST.json'
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$manifestJson = ($manifest | ConvertTo-Json -Depth 5).Replace("`r`n", "`n")
[IO.File]::WriteAllText($manifestPath, $manifestJson + "`n", $utf8NoBom)
$manifestSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $manifestPath).Hash.ToLowerInvariant()
[IO.File]::WriteAllText((Join-Path $out 'MANIFEST.sha256'), "$manifestSha  MANIFEST.json`n", [Text.Encoding]::ASCII)
$archiveLines = foreach ($entry in $manifest) {
    "$($entry.sha256)  $($entry.archive)"
}
[IO.File]::WriteAllText((Join-Path $out 'ARCHIVES.sha256'), (($archiveLines -join "`n") + "`n"), [Text.Encoding]::ASCII)
[IO.File]::WriteAllText((Join-Path $out 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)
if (-not (Test-Path (Join-Path $out 'ARCHIVES.sha256'))) { throw 'failed to write ARCHIVES.sha256' }
Write-Output "RESULT: PASS"
Write-Output "OUTPUT: $out"
Write-Output "SOURCE-COMMIT: $SourceCommit"
