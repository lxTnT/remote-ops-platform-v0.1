[CmdletBinding()]
param(
    [string]$SourceCommit = ''
)

$ErrorActionPreference = 'Stop'
$mavenDigestReference = 'maven@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4'
$mavenOfflineReference = 'maven:remote-ops-offline-b595d844'
$mavenOfflineImageId = 'sha256:9f6afe3614000e4d676585f3e64d26235788709a34d1189e086a5c5abcf8da09'
$mavenAmd64OfflineReference = 'maven:remote-ops-offline-b595d844-amd64-eafcdbd2'
$mavenAmd64OfflineImageId = 'sha256:eafcdbd2dc380e5f960eeea462612a735f70509c64ddabc8afc0a778f136722d'

function Get-FixedMavenImageInspect([string]$Reference) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $fields = '{{json .Id}}|{{json .Os}}|{{json .Architecture}}|{{json .RepoDigests}}'
        $output = @(& docker image inspect $Reference --format $fields 2>&1)
        $inspectExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($inspectExitCode -ne 0) {
        $missing = '^(?:Error response from daemon:\s*)?No such image:\s*' + [regex]::Escape($Reference) + '$'
        if ($output.Count -eq 1 -and ([string]$output[0]).Trim() -match $missing) { return $null }
        throw 'Fixed Docker Maven image inspect failed'
    }
    try {
        if ($output.Count -ne 1) { throw 'field count' }
        $parts = ([string]$output[0]).Split('|')
        if ($parts.Count -ne 4) { throw 'field count' }
        foreach ($part in $parts[0..2]) {
            if (-not $part.Trim().StartsWith('"') -or -not $part.Trim().EndsWith('"')) { throw 'field type' }
        }
        $digestField = $parts[3].Trim()
        if ($digestField -cne 'null' -and (-not $digestField.StartsWith('[') -or -not $digestField.EndsWith(']'))) { throw 'field type' }
        $id = ConvertFrom-Json -InputObject $parts[0] -ErrorAction Stop
        $os = ConvertFrom-Json -InputObject $parts[1] -ErrorAction Stop
        $architecture = ConvertFrom-Json -InputObject $parts[2] -ErrorAction Stop
        $repoDigests = ConvertFrom-Json -InputObject $parts[3] -ErrorAction Stop
        if ($id -isnot [string] -or $id -cnotmatch '^sha256:[0-9a-f]{64}$' -or
            $os -isnot [string] -or [string]::IsNullOrWhiteSpace($os) -or
            $architecture -isnot [string] -or [string]::IsNullOrWhiteSpace($architecture) -or
            ($null -ne $repoDigests -and @($repoDigests | Where-Object { $_ -isnot [string] }).Count -gt 0)) { throw 'field type' }
    }
    catch { throw 'Fixed Docker Maven image inspect response is malformed' }
    return [pscustomobject]@{ Id = $id; Os = $os; Architecture = $architecture; RepoDigests = @($repoDigests) }
}

function Resolve-FixedMavenImage {
    $inspect = Get-FixedMavenImageInspect $mavenDigestReference
    if ($null -ne $inspect) {
        $repoDigests = ConvertTo-Json -InputObject $inspect.RepoDigests -Compress
        if ($repoDigests -notmatch [regex]::Escape($mavenDigestReference)) {
            throw 'Fixed Docker Maven digest could not be verified'
        }
        return [pscustomobject]@{ Reference = $mavenDigestReference; Id = $inspect.Id; Branch = 'DIGEST' }
    }
    $inspect = Get-FixedMavenImageInspect $mavenOfflineReference
    if ($null -ne $inspect) {
        if (-not [String]::Equals($inspect.Id, $mavenOfflineImageId, [StringComparison]::Ordinal)) {
            throw 'Offline-imported Docker Maven image ID could not be verified'
        }
        return [pscustomobject]@{ Reference = $mavenOfflineReference; Id = $inspect.Id; Branch = 'LEGACY_OFFLINE' }
    }
    $inspect = Get-FixedMavenImageInspect $mavenAmd64OfflineReference
    if ($null -ne $inspect) {
        if (-not [String]::Equals($inspect.Id, $mavenAmd64OfflineImageId, [StringComparison]::Ordinal) -or
            -not [String]::Equals($inspect.Os, 'linux', [StringComparison]::Ordinal) -or
            -not [String]::Equals($inspect.Architecture, 'amd64', [StringComparison]::Ordinal)) {
            throw 'Fixed linux/amd64 offline Maven image identity could not be verified'
        }
        return [pscustomobject]@{ Reference = $mavenAmd64OfflineReference; Id = $inspect.Id; Branch = 'FIXED_AMD64_OFFLINE' }
    }
    throw 'Fixed Docker Maven image is unavailable; refusing implicit pull'
}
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

$selectedMavenImage = Resolve-FixedMavenImage
$mavenImage = $selectedMavenImage.Reference
Write-Output "MAVEN_IMAGE_REFERENCE=$mavenImage"
Write-Output "MAVEN_IMAGE_ID=$($selectedMavenImage.Id)"
Write-Output "MAVEN_IMAGE_SELECTION=$($selectedMavenImage.Branch)"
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
