[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$modulePath = Join-Path $repo 'tools/P2ArtifactIdentity.psm1'
$manifestPath = Join-Path $repo 'tools/artifact-inputs/guacamole-extension-jar.json'
Import-Module $modulePath -Force

if ($null -eq (Get-Command Assert-ArtifactInputMetadata -ErrorAction SilentlyContinue)) {
    throw 'artifact input metadata validator is not exported'
}

$head = (git -C $repo rev-parse HEAD).Trim()
$descriptor = Get-Content -LiteralPath $manifestPath -Raw | ConvertFrom-Json

function Copy-Descriptor([object]$Value) {
    return ($Value | ConvertTo-Json -Depth 20 | ConvertFrom-Json)
}

function Assert-MetadataRejected([string]$Name, [object]$Candidate) {
    $rejected = $false
    try {
        Assert-ArtifactInputMetadata -Repository $repo -SourceCommit $head -Descriptor $Candidate |
            Out-Null
    }
    catch {
        $rejected = $true
    }
    if (-not $rejected) {
        throw "metadata negative fixture was accepted: $Name"
    }
    Write-Output "NEGATIVE_PASS=$Name"
}

Assert-ArtifactInputMetadata -Repository $repo -SourceCommit $head -Descriptor $descriptor |
    Out-Null
Write-Output 'POSITIVE_PASS=complete metadata'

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

$empty = Copy-Descriptor $descriptor
$empty.tracked_file_metadata[0].purpose = ' '
Assert-MetadataRejected 'empty purpose' $empty

$missingPath = Copy-Descriptor $descriptor
$missingPath.tracked_file_metadata[0].path = 'tools/does-not-exist.ps1'
Assert-MetadataRejected 'nonexistent metadata path' $missingPath

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-012-05B artifact input metadata positive and negative contract'
