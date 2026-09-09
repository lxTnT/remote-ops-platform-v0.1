[CmdletBinding()]
param(
    [string]$SourceCommit = ''
)

$ErrorActionPreference = 'Stop'
$mavenDigestReference = 'maven@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4'
$mavenOfflineReference = 'maven:remote-ops-offline-b595d844'
$mavenOfflineImageId = 'sha256:9f6afe3614000e4d676585f3e64d26235788709a34d1189e086a5c5abcf8da09'
$mavenImage = $mavenDigestReference
$mavenCacheVolume = 'remoteops-fe009-production-maven-cache'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$productionRoot = (Resolve-Path (Join-Path $repoRoot 'gateway/guacamole-extension/production')).Path
$head = (git -C $repoRoot rev-parse HEAD).Trim()
if ($head -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve frozen HEAD' }
if ([string]::IsNullOrWhiteSpace($SourceCommit)) { $SourceCommit = $head }
if ($SourceCommit -ne $head) { throw 'SourceCommit must equal frozen HEAD' }
$worktreeStatus = @(git -C $repoRoot status --porcelain --untracked-files=all)
if ($worktreeStatus.Count -gt 0) { throw 'Frozen worktree must be clean before production JAR build' }
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { throw 'Docker is required for the production JAR build' }

$imageInspect = @(& docker image inspect $mavenImage 2>&1)
if ($LASTEXITCODE -ne 0 -or $imageInspect.Count -eq 0) {
    $mavenImage = $mavenOfflineReference
    $imageInspect = @(& docker image inspect $mavenImage 2>&1)
    if ($LASTEXITCODE -ne 0 -or $imageInspect.Count -eq 0) {
        throw 'Fixed Docker Maven image is unavailable; refusing implicit pull'
    }
}
if ($mavenImage -eq $mavenDigestReference) {
    $repoDigests = (& docker image inspect $mavenImage --format '{{json .RepoDigests}}' 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or $repoDigests -notmatch [regex]::Escape($mavenDigestReference)) {
        throw 'Fixed Docker Maven digest could not be verified'
    }
}
else {
    $loadedImageId = (& docker image inspect $mavenImage --format '{{.Id}}' 2>&1 | Out-String).Trim()
    if ($LASTEXITCODE -ne 0 -or -not [String]::Equals($loadedImageId, $mavenOfflineImageId, [StringComparison]::Ordinal)) {
        throw 'Offline-imported Docker Maven image ID could not be verified'
    }
}
$previousPreference = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    & docker volume inspect $mavenCacheVolume *> $null
    $volumeInspectExitCode = $LASTEXITCODE
}
finally { $ErrorActionPreference = $previousPreference }
if ($volumeInspectExitCode -ne 0) {
    $null = & docker volume create $mavenCacheVolume 2>&1
    if ($LASTEXITCODE -ne 0) { throw 'Unable to create isolated Maven cache volume' }
}
$mountSource = $productionRoot.Replace('\', '/')
& docker run --rm --platform linux/amd64 --network none `
    --mount "type=bind,source=$mountSource,target=/workspace" `
    --mount "type=volume,source=$mavenCacheVolume,target=/root/.m2" `
    -w /workspace $mavenImage mvn -o -B -q "-Dremoteops.sourceCommit=$head" "-Djar.forceCreation=true" clean test package
if ($LASTEXITCODE -ne 0) { throw 'Docker Maven production JAR build failed' }

$jarPath = Join-Path $productionRoot 'target/remote-ops-guacamole-extension-0.1.0.jar'
if (-not (Test-Path -LiteralPath $jarPath -PathType Leaf)) { throw 'Production JAR was not built' }
$validator = Join-Path $PSScriptRoot 'validate-fe009-production-jar.ps1'
if (-not (Test-Path -LiteralPath $validator -PathType Leaf)) {
    throw 'Production JAR validator is missing'
}
& $validator -JarPath $jarPath -SourceCommit $head -ProductionRoot $productionRoot
if ($LASTEXITCODE -ne 0) { throw 'Production JAR content validation failed' }
