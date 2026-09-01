[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$modulePath = Join-Path $repo 'tools/P2ArtifactIdentity.psm1'
$manifestPath = Join-Path $repo 'tools/artifact-inputs/guacamole-extension-jar.json'
Import-Module $modulePath -Force

if ($null -ne (Get-Command Assert-ArtifactInputMetadata -ErrorAction SilentlyContinue)) {
    throw 'artifact input metadata validator must remain private'
}
$moduleText = [IO.File]::ReadAllText($modulePath)
if ($moduleText -notmatch 'Export-ModuleMember -Function Get-P2ArtifactInputIdentity, Assert-P2ArtifactManifestV2, Compare-P2ArtifactBindingShadow') {
    throw 'REL-001B public artifact identity surface changed'
}

$head = (git -C $repo rev-parse HEAD).Trim()
$descriptor = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json

function Copy-Descriptor([object]$Value) {
    return ($Value | ConvertTo-Json -Depth 20 | ConvertFrom-Json)
}

function Invoke-Identity([object]$Candidate) {
    $fixture = Join-Path ([IO.Path]::GetTempPath()) ('fe012-05b-metadata-' + [guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Directory -Path (Join-Path $fixture 'tools/artifact-inputs') -Force | Out-Null
        $Candidate.tracked_roots = @()
        foreach ($file in @($Candidate.tracked_files)) {
            $filePath = Join-Path $fixture ($file -replace '/', '\')
            $parent = Split-Path -Parent $filePath
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
            [IO.File]::WriteAllText($filePath, 'fixture input', (New-Object Text.UTF8Encoding($false)))
        }
        $descriptorPath = Join-Path $fixture 'tools/artifact-inputs/guacamole-extension-jar.json'
        [IO.File]::WriteAllText($descriptorPath,
            ($Candidate | ConvertTo-Json -Depth 20), (New-Object Text.UTF8Encoding($false)))
        & git -C $fixture init -q --initial-branch=main
        if ($LASTEXITCODE -ne 0) { throw 'metadata fixture git init failed' }
        & git -C $fixture config user.email 'fixture@example.invalid'
        & git -C $fixture config user.name 'fixture'
        & git -C $fixture add -- tools/artifact-inputs/guacamole-extension-jar.json tools/build-fe009-production-jar.ps1 tools/validate-fe009-production-jar.ps1
        if ($LASTEXITCODE -ne 0) { throw 'metadata fixture git add failed' }
        & git -C $fixture commit -qm fixture
        if ($LASTEXITCODE -ne 0) { throw 'metadata fixture git commit failed' }
        $fixtureCommit = (git -C $fixture rev-parse HEAD).Trim()
        Get-P2ArtifactInputIdentity -Repository $fixture -SourceCommit $fixtureCommit -ArtifactId 'guacamole-extension-jar' |
            Out-Null
    }
    finally {
        if (Test-Path -LiteralPath $fixture) {
            Remove-Item -LiteralPath $fixture -Recurse -Force
        }
    }
}

function Assert-MetadataRejected([string]$Name, [object]$Candidate) {
    $rejected = $false
    try { Invoke-Identity (Copy-Descriptor $Candidate) }
    catch { $rejected = $true }
    if (-not $rejected) {
        throw "metadata negative fixture was accepted: $Name"
    }
    Write-Output "NEGATIVE_PASS=$Name"
}

Get-P2ArtifactInputIdentity -Repository $repo -SourceCommit $head -ArtifactId 'guacamole-extension-jar' |
    Out-Null
Write-Output 'POSITIVE_PASS=complete metadata through public API'

$missingProperty = Copy-Descriptor $descriptor
$missingProperty.PSObject.Properties.Remove('tracked_file_metadata')
Assert-MetadataRejected 'missing metadata property' $missingProperty

$missing = Copy-Descriptor $descriptor
$missing.tracked_file_metadata = @($missing.tracked_file_metadata | Select-Object -Skip 1)
Assert-MetadataRejected 'missing metadata item' $missing

$duplicate = Copy-Descriptor $descriptor
$duplicate.tracked_file_metadata[1].path = $duplicate.tracked_file_metadata[0].path
Assert-MetadataRejected 'duplicate metadata path' $duplicate

$extra = Copy-Descriptor $descriptor
$extra.tracked_file_metadata = @($extra.tracked_file_metadata) + [pscustomobject]@{
    path = 'tools/not-a-tracked-input.ps1'
    purpose = 'fixture only'
    summary = 'fixture only'
}
Assert-MetadataRejected 'extra metadata item' $extra

$emptyPurpose = Copy-Descriptor $descriptor
$emptyPurpose.tracked_file_metadata[0].purpose = ' '
Assert-MetadataRejected 'empty purpose' $emptyPurpose

$emptySummary = Copy-Descriptor $descriptor
$emptySummary.tracked_file_metadata[0].summary = ''
Assert-MetadataRejected 'empty summary' $emptySummary

$missingPath = Copy-Descriptor $descriptor
$missingPath.tracked_file_metadata[0].path = 'tools/does-not-exist.ps1'
Assert-MetadataRejected 'nonexistent metadata path' $missingPath

$unsafePath = Copy-Descriptor $descriptor
$unsafePath.tracked_file_metadata[0].path = '../outside.ps1'
Assert-MetadataRejected 'unsafe metadata path' $unsafePath

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-012-05B artifact input metadata public API contract'
