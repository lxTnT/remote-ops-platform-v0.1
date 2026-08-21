[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Read-Repo([string]$Path) {
    $full = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $full -PathType Leaf)) { throw "REL-001B file is missing: $Path" }
    return [IO.File]::ReadAllText($full)
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "REL-001B contract missing: $Reason" }
}

function Forbid([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -match $Pattern) { throw "REL-001B forbidden contract: $Reason" }
}

function Require-Tracked([string]$Path) {
    git -c core.quotepath=false -C $repo ls-files --error-unmatch -- $Path 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "REL-001B file is not tracked: $Path" }
}

$taskCandidates = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/tasks') -Filter 'REL-001B-*.md' -File)
if ($taskCandidates.Count -ne 1) { throw "REL-001B task candidate count is not one: $($taskCandidates.Count)" }
$task = [IO.File]::ReadAllText($taskCandidates[0].FullName)
$module = Read-Repo 'tools/P2ArtifactIdentity.psm1'
$validator = Read-Repo 'tools/validate-delivery-package.ps1'
$builder = Read-Repo 'tools/build-p2-003-package.ps1'
$identityTest = Read-Repo 'tools/test-rel001b-artifact-identity.ps1'
$generator = Read-Repo 'tools/new-rel001b-manifest-v2.ps1'

Require $task 'CHANGE_CLASS=RC-RELEASE' 'RC classification'
Require $task 'REUSE_DISABLED' 'formal reuse remains disabled'
Require $task 'Get-P2ArtifactInputIdentity' 'input identity seam'
Require $task 'Assert-P2ArtifactManifestV2' 'Manifest v2 seam'
Require $task 'Compare-P2ArtifactBindingShadow' 'shadow seam'
Require $task 'PowerShell 5\.1' 'PowerShell 5.1 gate'
Require $task 'REUSED' 'reuse status contract'
Require $task 'APPROVED' 'approved reuse contract'
Require $module 'Export-ModuleMember -Function Get-P2ArtifactInputIdentity, Assert-P2ArtifactManifestV2, Compare-P2ArtifactBindingShadow' 'three public functions'
Require $module 'artifact input digest mismatch' 'digest fail-closed check'
Require $module 'SourcePackagePath is required for reuse' 'source package fail-closed check'
Require $module 'SourceManifestPath is required for reuse' 'source Manifest fail-closed check'
Require $module 'toolchain_identity' 'toolchain identity check'
Require $module 'revoked' 'revocation check'
Require $validator 'MANIFEST-v2\.json' 'optional Manifest v2 validation seam'
Require $validator 'Assert-P2ArtifactManifestV2' 'validator invokes Manifest v2'
Require $validator 'LEGACY_SKIPPED' 'legacy Manifest compatibility'
Forbid $builder 'Assert-P2ArtifactManifestV2|build_status\s*=\s*[''\"]REUSED' 'formal builder reuse remains disabled in REL-001B'
Require $identityTest 'non-input documentation does not change digest' 'documentation shadow behavior'
Require $identityTest 'input blob change changes digest' 'input change behavior'
Require $identityTest 'toolchain drift is rejected' 'toolchain negative behavior'
Require $generator 'Get-P2ArtifactInputIdentity' 'Manifest v2 generator uses input identity seam'
Require $generator 'Assert-P2ArtifactManifestV2' 'Manifest v2 generator validates built output'
Require $generator 'REUSE_DISABLED' 'Manifest v2 generator does not emit unproven reuse'
Require-Tracked 'tools/new-rel001b-manifest-v2.ps1'

foreach ($artifactId in @('backend-image', 'gateway-image', 'frontend-image', 'guacamole-extension-jar')) {
    $path = "tools/artifact-inputs/$artifactId.json"
    Require-Tracked $path
    $descriptor = Read-Repo $path | ConvertFrom-Json
    if ([string]$descriptor.artifact_id -ne $artifactId) { throw "descriptor id mismatch: $artifactId" }
    if ([int]$descriptor.schema_version -ne 1) { throw "descriptor schema mismatch: $artifactId" }
    if (@($descriptor.tracked_roots).Count -eq 0 -and @($descriptor.tracked_files).Count -eq 0) { throw "descriptor is empty: $artifactId" }
}
Require-Tracked 'tools/artifact-revocations.json'

Write-Output 'RESULT: PASS'
Write-Output 'REL001B_CONTRACTS=PASS'
Write-Output 'REL001B_FORMAL_REUSE=DISABLED'
