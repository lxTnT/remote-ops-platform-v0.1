[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path

function Read-Repo([string]$Path) {
    $resolved = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
        throw "missing FE-009 file: $Path"
    }
    return [IO.File]::ReadAllText($resolved)
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "FE-009 contract missing: $Reason" }
}

function Require-Tracked([string]$Path) {
    git -C $repo ls-files --error-unmatch -- $Path 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "FE-009 file is not tracked: $Path" }
}

function Find-OneRepoFile([string]$Directory, [string]$Pattern, [string]$Reason) {
    $files = @(Get-ChildItem -LiteralPath (Join-Path $repo $Directory) -Filter $Pattern -File)
    if ($files.Count -ne 1) { throw "FE-009 file candidate count is not one: $Reason" }
    return $files[0]
}

$builder = Read-Repo 'tools/build-p2-003-package.ps1'
$validator = Read-Repo 'tools/validate-delivery-package.ps1'
$validatorTest = Read-Repo 'tools/test-fe009-validator.ps1'
$jarBuilder = Read-Repo 'tools/build-fe009-production-jar.ps1'
$taskFile = Find-OneRepoFile 'docs/tasks' 'FE-009-*.md' 'task'
$runbookFile = Find-OneRepoFile 'docs/development' 'FE-009-*.md' 'runbook'
$matrixFile = Find-OneRepoFile 'docs/reports' 'FE-009-*.md' 'matrix'
$taskPath = $taskFile.FullName.Substring($repo.Length + 1).Replace('\', '/')
$runbookPath = $runbookFile.FullName.Substring($repo.Length + 1).Replace('\', '/')
$matrixPath = $matrixFile.FullName.Substring($repo.Length + 1).Replace('\', '/')
$task = [IO.File]::ReadAllText($taskFile.FullName)
$runbook = [IO.File]::ReadAllText($runbookFile.FullName)
$matrix = [IO.File]::ReadAllText($matrixFile.FullName)
$status = Read-Repo 'docs/project/STATUS.md'
$backlog = Read-Repo 'docs/project/BACKLOG.md'
$roadmap = Read-Repo 'docs/project/ROADMAP.md'
$decisions = Read-Repo 'docs/project/DECISIONS.md'
$risks = Read-Repo 'docs/project/RISKS.md'
$future = Read-Repo 'docs/project/FUTURE-OPTIMIZATIONS.md'
$releaseChecklist = Read-Repo 'docs/project/RELEASE-CHECKLIST.md'
$knowledgeHome = [IO.File]::ReadAllText((Find-OneRepoFile 'docs/knowledge-base' '00-*.md' 'knowledge-base home').FullName)
$next = [IO.File]::ReadAllText((Find-OneRepoFile 'docs/knowledge-base' '05-*.md' 'knowledge-base next stage').FullName)
$kbDecisions = [IO.File]::ReadAllText((Find-OneRepoFile 'docs/knowledge-base' '06-*.md' 'knowledge-base decisions').FullName)
$kbLog = [IO.File]::ReadAllText((Find-OneRepoFile 'docs/knowledge-base' '08-*.md' 'knowledge-base log').FullName)
$canonicalFields = @(
    'ADMIN_CURRENT_OCCUPANT', 'OCCUPANT_RELEASED_DISAPPEARS', 'POOL_REASSIGNMENT_NEW_USER',
    'ADMIN_FILTER_HOSPITAL', 'ADMIN_FILTER_USER', 'ORDINARY_USER_403', 'ORDINARY_USER_NO_ENTRY',
    'NO_UUID_ACCOUNT_CONTACT_CREDENTIAL_ECHO', 'API_READ_ONLY_CURRENT_OCCUPANCY',
    'ADMIN_RESOURCE_UI', 'ADMIN_RESOURCE_403', 'ADMIN_RESOURCE_FOCUS_LOADING', 'DEDICATED_REGRESSION',
    'CATALOG_RELOAD_FRESH', 'CATALOG_SECRET_REDACTION', 'LEASE_EXPIRY_SCAN_LOG', 'REVOKE_WORKER_CONFIG_MATCH'
)

Require $builder "ValidateSet\('FE-004', 'FE-005', 'FE-008', 'FE-009'\)" 'FE-009 release family selector'
Require $builder "ReleaseFamily -in @\('FE-005', 'FE-008', 'FE-009'\)" 'FE-009 frontend image requirement'
Require $builder "ReleaseFamily -eq 'FE-009'" 'FE-009 package branch'
Require $builder "FE-009 package version must be 0.7.0-r1" 'FE-009 fixed package version'
Require $builder 'Assert-ExtensionJarSourceCommit' 'FE-009 JAR source binding'
Require $builder 'ReleaseFamily: FE-009' 'FE-009 README release metadata'
Require $builder 'Package-Version: 0.7.0-r1' 'FE-009 README version metadata'
Require $builder 'FE-009-remote-ops-v' 'FE-009 package name'
Require $builder '\$fe009RunbookRelative' 'FE-009 unique company entry point'
Require $builder "-Filter 'FE-009-\*\.md'" 'FE-009 runbook lookup is PS5.1-safe'
Require $builder "Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009-\*\.md'" 'FE-009 task inclusion'
Require $builder "Copy-DocsByPattern 'docs/adr' 'ADR-0058-\*\.md'" 'FE-009 resource ADR inclusion'
Require $builder "Copy-DocsByPattern 'docs/adr' 'ADR-0060-\*\.md'" 'FE-009 expiry ADR inclusion'
Require $validator 'isFe009Package' 'FE-009 validator branch'
Require $validator "FE-009 package version must be 0.7.0-r1" 'FE-009 validator fixed package version'
Require $validator 'Assert-PackageManifestSha' 'package MANIFEST-SHA256 validation'
Require $validator 'Assert-NoSensitivePackageContent' 'package sensitive scan'
Require $validator 'Assert-ExtensionJarSourceCommit' 'validator JAR source binding'
Require $validator 'fe009Marker' 'validator FE-009 metadata detection'
Require $validator 'FE-009 package metadata is missing' 'validator FE-009 metadata boundary'
Require $validator 'FE-009 package contains excluded historical/FE-010 entries' 'FE-009 exclusion validator'
Require $validator 'FE-009 package README must identify' 'FE-009 README validator'
Require $jarBuilder 'remoteops.sourceCommit' 'production JAR frozen source injection'
Require $jarBuilder 'maven:3.9-eclipse-temurin-8' 'production JAR Docker Maven image'
Require $jarBuilder 'SourceCommit must equal frozen HEAD' 'production JAR frozen HEAD guard'
Require $jarBuilder 'Frozen worktree must be clean before production JAR build' 'production JAR clean worktree guard'
Require $jarBuilder 'clean test package' 'production JAR clean Maven build'
Require $validator "SENSITIVE_SCAN_DECODE_FAILED" 'strict sensitive scan UTF-8 failure'
Require $validator 'placeholderPattern' 'explicit sensitive-scan placeholder allowlist'
Require $validator 'bareSecretPattern' 'unquoted sensitive literal scan'
Require $validator 'controlledTestPlaceholderPattern' 'controlled test-path exact allowlist'
Require $validator 'bareSecretPattern' 'line-terminated bare secret capture'
Require $validator 'codeReferenceExtensions' 'code-only identifier reference allowlist'
Require $validator 'isQuotedValue' 'quoted identifier values are not references'
Require $validatorTest 'test_local_auth.py' 'real source tree test fixture coverage'
Require $validatorTest 'AdminUsers.test.ts' 'real frontend test fixture coverage'
Require $validator 'ReadAllLines\(\$manifestFiles\[0\]\.File\.FullName' 'UTF-8 manifest path handling'
foreach ($extension in @('.py', '.ts', '.tsx', '.js', '.jsx', '.java', '.vue', '.toml', '.ini', '.html', '.css')) {
    Require $validator ([regex]::Escape($extension)) "sensitive scan extension $extension"
}

Require $task 'v0\.7\.0-r1' 'independent FE-009 pilot version'
Require $task 'FE-010.*(deferred|POC_BLOCKED)' 'deferred FE-010 boundary'
Require $task 'ADMIN_CURRENT_OCCUPANT=PASS\|FAIL\|PENDING' 'admin occupancy evidence field'
Require $task 'POOL_REASSIGNMENT_NEW_USER' 'pool reassignment evidence field'
Require $task 'OCCUPANT_RELEASED_DISAPPEARS' 'released lease disappears evidence field'
Require $task 'ORDINARY_USER_403' 'ordinary-user denial evidence field'
Require $task 'NO_UUID_ACCOUNT_CONTACT_CREDENTIAL_ECHO' 'no UUID exposure evidence field'
Require $task 'LEASE_EXPIRY_SCAN_LOG=PASS\|FAIL\|PENDING' 'lease scan log evidence field'
Require $task 'REVOKE_WORKER_CONFIG_MATCH=PASS\|FAIL\|PENDING' 'worker config evidence field'
Require $task 'CATALOG_RELOAD_FRESH=PASS\|FAIL\|PENDING' 'catalog fresh evidence field'
Require $task 'CATALOG_SECRET_REDACTION=PASS\|FAIL\|PENDING' 'catalog redaction evidence field'
Require $task 'ADMIN_RESOURCE_403=PASS\|FAIL\|PENDING' 'admin resource 403 evidence field'
Require $task 'ADMIN_RESOURCE_FOCUS_LOADING=PASS\|FAIL\|PENDING' 'admin focus evidence field'
Require $task 'ORDINARY_USER_NO_ENTRY=PASS\|FAIL\|PENDING' 'ordinary user no-entry evidence field'
Require $task 'FE-009-.{1,64}\.md' 'task links current company runbook'

Require $runbook 'v0\.7\.0-r1' 'runbook version boundary'
Require $runbook 'ADMIN_CURRENT_OCCUPANT=PASS\|FAIL\|PENDING' 'admin occupancy field'
Require $runbook 'OCCUPANT_RELEASED_DISAPPEARS=PASS\|FAIL\|PENDING' 'release disappearance field'
Require $runbook 'POOL_REASSIGNMENT_NEW_USER=PASS\|FAIL\|PENDING' 'pool reassignment field'
Require $runbook 'ADMIN_FILTER_HOSPITAL=PASS\|FAIL\|PENDING' 'hospital filter field'
Require $runbook 'ADMIN_FILTER_USER=PASS\|FAIL\|PENDING' 'user filter field'
Require $runbook 'ORDINARY_USER_403=PASS\|FAIL\|PENDING' 'ordinary-user 403 field'
Require $runbook 'NO_UUID_ACCOUNT_CONTACT_CREDENTIAL_ECHO=PASS\|FAIL\|PENDING' 'sensitive echo field'
Require $runbook 'API_READ_ONLY_CURRENT_OCCUPANCY=PASS\|FAIL\|PENDING' 'read-only API field'
Require $runbook 'FE-010.*(deferred|POC_BLOCKED)' 'runbook FE-010 boundary'

Require $matrix 'v0\.7\.0-r1' 'matrix version boundary'
Require $matrix 'ADMIN_CURRENT_OCCUPANT' 'matrix admin occupancy field'
Require $matrix 'OCCUPANT_RELEASED_DISAPPEARS' 'matrix release disappearance field'
Require $matrix 'POOL_REASSIGNMENT_NEW_USER' 'matrix pool reassignment field'
Require $matrix 'ORDINARY_USER_403' 'matrix ordinary-user field'
Require $matrix 'NO_UUID_ACCOUNT_CONTACT_CREDENTIAL_ECHO' 'matrix privacy field'
Require $matrix 'LEASE_EXPIRY_SCAN_LOG=PASS\|FAIL\|PENDING' 'matrix lease scan log field'
Require $matrix 'REVOKE_WORKER_CONFIG_MATCH=PASS\|FAIL\|PENDING' 'matrix worker config field'
Require $matrix 'CATALOG_RELOAD_FRESH=PASS\|FAIL\|PENDING' 'matrix catalog fresh field'
Require $matrix 'CATALOG_SECRET_REDACTION=PASS\|FAIL\|PENDING' 'matrix catalog redaction field'
Require $matrix 'ADMIN_RESOURCE_403=PASS\|FAIL\|PENDING' 'matrix admin resource 403 field'
Require $matrix 'ADMIN_RESOURCE_FOCUS_LOADING=PASS\|FAIL\|PENDING' 'matrix admin focus field'
Require $matrix 'ORDINARY_USER_NO_ENTRY=PASS\|FAIL\|PENDING' 'matrix ordinary user no-entry field'
Require $matrix 'FE-010.*(deferred|POC_BLOCKED)' 'matrix FE-010 boundary'

foreach ($field in $canonicalFields) {
    $pattern = [regex]::Escape($field) + '=PASS\|FAIL\|PENDING'
    Require $task $pattern "task canonical field $field"
    Require $runbook $pattern "runbook canonical field $field"
    Require $matrix $pattern "matrix canonical field $field"
}

Require $status 'FE-009.*v0\.7\.0-r1' 'current project status'
Require $status 'FE-010.*(deferred|POC_BLOCKED)' 'current project FE-010 status'
Require $backlog 'FE-009.*PACKAGE_BUILDER_READY' 'backlog package-ready status'
Require $backlog 'FE-010.*(DEFERRED|POC_BLOCKED)' 'backlog FE-010 deferred status'
Require $roadmap 'FE-009.*v0\.7\.0-r1' 'roadmap FE-009 release status'
Require $decisions 'FE-009.*v0\.7\.0-r1' 'decision FE-009 release decision'
Require $risks 'FE-009.*v0\.7\.0-r1' 'risk FE-009 release boundary'
Require $future 'FE-010.*(DEFERRED|POC_BLOCKED)' 'future optimization FE-010 boundary'
Require $releaseChecklist 'FE-009 v0\.7\.0-r1' 'release checklist FE-009 independent section'
Require $releaseChecklist 'ReleaseFamily FE-009' 'release checklist FE-009 release family'
Require $releaseChecklist 'FE-010 POC' 'release checklist FE-010 exclusion'
Require $releaseChecklist 'No formal ZIP is generated in this round' 'release checklist no formal ZIP in this round'
Require $knowledgeHome 'FE-009.*v0\.7\.0-r1' 'knowledge-base home status'
Require $next 'FE-009.*v0\.7\.0-r1' 'knowledge-base next-stage status'
Require $kbDecisions 'FE-009.*v0\.7\.0-r1' 'knowledge-base decision status'
Require $kbLog 'v0\.7\.0-r1' 'knowledge-base log status'

Require-Tracked $taskPath
Require-Tracked $runbookPath
Require-Tracked $matrixPath
Require-Tracked 'tools/test-fe009-validator.ps1'
Require-Tracked 'tools/test-fe009-production-jar.ps1'
Require-Tracked 'tools/build-fe009-production-jar.ps1'
$adr58 = Find-OneRepoFile 'docs/adr' 'ADR-0058-*.md' 'ADR-0058'
$adr60 = Find-OneRepoFile 'docs/adr' 'ADR-0060-*.md' 'ADR-0060'
Require-Tracked $adr58.FullName.Substring($repo.Length + 1).Replace('\', '/')
Require-Tracked $adr60.FullName.Substring($repo.Length + 1).Replace('\', '/')

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE-009 independent release family, occupancy evidence and deferred FE-010 boundary'
