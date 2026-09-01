[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Import-Module (Join-Path $repo 'tools/P2ArtifactIdentity.psm1') -Force

function Read-Repo([string]$Path) {
    $resolved = Join-Path $repo $Path
    if (-not (Test-Path -LiteralPath $resolved -PathType Leaf)) {
        throw "missing FE-009A file: $Path"
    }
    return [IO.File]::ReadAllText($resolved)
}

function Require([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -notmatch $Pattern) { throw "FE-009A contract missing: $Reason" }
}

function Forbid([string]$Text, [string]$Pattern, [string]$Reason) {
    if ($Text -match $Pattern) { throw "FE-009A contract still contains forbidden legacy entry: $Reason" }
}

function Require-Tracked([string]$Path) {
    git -C $repo ls-files --error-unmatch -- $Path 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "FE-009A file is not tracked: $Path" }
}

function Find-OneRepoFile([string]$Directory, [string]$Pattern, [string]$Reason) {
    $files = @(Get-ChildItem -LiteralPath (Join-Path $repo $Directory) -Filter $Pattern -File)
    if ($files.Count -ne 1) { throw "FE-009A file candidate count is not one: $Reason" }
    return $files[0]
}

function Relative([IO.FileInfo]$File) {
    return $File.FullName.Substring($repo.Length + 1).Replace('\', '/')
}

$builder = Read-Repo 'tools/build-p2-003-package.ps1'
$validator = Read-Repo 'tools/validate-delivery-package.ps1'
$validatorTest = Read-Repo 'tools/test-fe009-validator.ps1'
$packageTest = Read-Repo 'tools/test-fe009-package-ps51.ps1'
$jarBuilder = Read-Repo 'tools/build-fe009-production-jar.ps1'
$jarValidator = Read-Repo 'tools/validate-fe009-production-jar.ps1'
$mysqlGate = Read-Repo 'tools/test-fe012-05b-mysql.ps1'
$artifactInputManifest = Read-Repo 'tools/artifact-inputs/guacamole-extension-jar.json'

$taskFile = Find-OneRepoFile 'docs/tasks' 'FE-009A-*.md' 'FE-009A task'
$adrFile = Find-OneRepoFile 'docs/adr' 'ADR-0061-*.md' 'ADR-0061'
$matrixFile = Find-OneRepoFile 'docs/reports' 'FE-009A-*.md' 'FE-009A matrix'
$manualFile = Find-OneRepoFile 'docs/development' 'FE-009A-*.md' 'FE-009A company manual'
$historicalTaskFile = Find-OneRepoFile 'docs/tasks' 'FE-009-*.md' 'historical FE-009 task'
$historicalReportFile = Find-OneRepoFile 'docs/reports' 'FE-009-*.md' 'historical FE-009 report'
$currentTaskFile = Find-OneRepoFile 'docs/tasks' 'FE-009C-*.md' 'FE-009C task'
$currentMatrixFile = Find-OneRepoFile 'docs/reports' 'FE-009C-*.md' 'FE-009C matrix'
$currentManualFiles = @(Get-ChildItem -LiteralPath (Join-Path $repo 'docs/development') -Filter 'FE-009C-*.md' -File |
    Where-Object { [IO.File]::ReadAllText($_.FullName) -match 'FE009C_COMPANY_ENTRY=YES' })
if ($currentManualFiles.Count -ne 1) { throw 'FE-009C company entry manual must be unique' }
$currentManualFile = $currentManualFiles[0]
$adr58 = Find-OneRepoFile 'docs/adr' 'ADR-0058-*.md' 'ADR-0058'
$adr60 = Find-OneRepoFile 'docs/adr' 'ADR-0060-*.md' 'ADR-0060'
$adr64 = Find-OneRepoFile 'docs/adr' 'ADR-0064-*.md' 'ADR-0064'
$oldManual = Find-OneRepoFile 'docs/development' 'FE-009-*.md' 'historical FE-009 manual'

$task = [IO.File]::ReadAllText($taskFile.FullName)
$adr = [IO.File]::ReadAllText($adrFile.FullName)
$matrix = [IO.File]::ReadAllText($matrixFile.FullName)
$manual = [IO.File]::ReadAllText($manualFile.FullName)
$currentTask = [IO.File]::ReadAllText($currentTaskFile.FullName)
$currentMatrix = [IO.File]::ReadAllText($currentMatrixFile.FullName)
$currentManual = [IO.File]::ReadAllText($currentManualFile.FullName)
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
    'FE009A_PACKAGE_SOURCE_MATCH', 'FE009A_CURRENT_FENCE', 'FE009A_WORKER_DELIVERY',
    'FE009A_RETRY_A_B_A_IDEMPOTENCY', 'FE009A_CONCURRENT_RETRY', 'FE009A_ADMIN_REDACTION',
    'FE009A_GATEWAY_409_NEGATIVE', 'FE009A_RUNTIME_STATUS_CONFLICT', 'FE009A_MIGRATION_RETENTION',
    'FE009A_MYSQL84', 'FE009A_JAVA_COMPOSE', 'FE009A_ROLLBACK', 'FE009A_COMPANY_RESULT'
)

Require $builder "ValidateSet\('FE-004', 'FE-005', 'FE-008', 'FE-009'\)" 'FE-009 release family selector'
Require $builder "ReleaseFamily -in @\('FE-005', 'FE-008', 'FE-009'\)" 'FE-009 frontend image requirement'
Require $builder "ReleaseFamily -eq 'FE-009'" 'FE-009 package branch'
Require $builder "FE-009 package version must be 0.7.0-r3" 'FE-009B fixed r3 package version'
Forbid $builder '0\.7\.0-r1' 'builder must not retain r1 as the FE-009 version'
Require $builder 'Assert-ExtensionJarSourceCommit' 'FE-009 JAR source binding'
Require $builder 'ReleaseFamily: FE-009' 'FE-009 README release metadata'
Require $builder 'Package-Version: 0.7.0-r3' 'FE-009B README version metadata'
Forbid $builder 'Package-Version: 0\.7\.0-r1' 'builder README r1 metadata'
Require $builder 'FE-009-remote-ops-v' 'FE-009 package name'
Require $builder 'FE-009A-\*\.md' 'FE-009A exact current documentation selection'
Require $builder 'FE-009C-\*\.md' 'FE-009C current documentation selection'
Require $builder "Copy-DocsByPattern 'docs/adr' 'ADR-0061-\*\.md'" 'FE-009A ADR inclusion'
Require $builder "Copy-DocsByPattern 'docs/adr' 'ADR-0064-\*\.md'" 'FE-009C ADR inclusion'
Require $builder 'FE-009C company entry manual must be unique' 'FE-009C company entry lookup'
Require $builder '\$fe009cManualRelative' 'FE-009C README manual binding'
Require $builder "Copy-TrackedFilesByPattern 'docs/tasks' 'FE-009-\*\.md'" 'historical FE-009 task inclusion'
Require $builder "Copy-DocsByPattern 'docs/adr' 'ADR-0058-\*\.md'" 'FE-009 resource ADR inclusion'
Require $builder "Copy-DocsByPattern 'docs/adr' 'ADR-0060-\*\.md'" 'FE-009 expiry ADR inclusion'
Forbid $builder "Copy-DocsByPattern 'docs/development' 'FE-009-\*\.md'" 'old FE-009 company manual must not be shipped as an execution entry'
Forbid $builder '\$fe009RunbookRelative' 'legacy runbook first-entry lookup'

Require $validator 'isFe009Package' 'FE-009 validator branch'
Require $validator "FE-009 package version must be 0.7.0-r3" 'FE-009B validator fixed r3 package version'
Forbid $validator '0\.7\.0-r1' 'validator must not retain r1 package acceptance'
Require $validator 'Assert-PackageManifestSha' 'package MANIFEST-SHA256 validation'
Require $validator 'Assert-NoSensitivePackageContent' 'package sensitive scan'
Require $validator 'Assert-ExtensionJarSourceCommit' 'validator JAR source binding'
Require $validator 'fe009Marker' 'validator FE-009 metadata detection'
Require $validator 'FE-009 package metadata is missing' 'validator FE-009 metadata boundary'
Require $validator 'FE-009 package contains excluded historical/FE-010 entries' 'FE-009 exclusion validator'
Require $validator 'FE-009A' 'validator FE-009A current docs'
Require $validator 'FE-009C' 'validator FE-009C current docs'
Require $validator 'ADR-0064' 'validator FE-009C ADR'
Require $validator 'FE009C_COMPANY_ENTRY=YES' 'validator FE-009C company entry marker'
Require $validator 'FE-009 package README must identify' 'FE-009 README validator'
Require $validator 'old FE-009 company runbook' 'validator old execution entry exclusion'

Require $jarBuilder 'remoteops.sourceCommit' 'production JAR frozen source injection'
Require $jarBuilder 'maven@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4' 'production JAR fixed Docker Maven digest'
Require $jarBuilder '--platform linux/amd64' 'production JAR linux/amd64 builder platform'
Require $jarBuilder 'docker image inspect' 'production JAR no-implicit-pull image gate'
Require $jarBuilder 'remoteops-fe009-production-maven-cache' 'production JAR isolated Maven cache'
Require $jarBuilder 'SourceCommit must equal frozen HEAD' 'production JAR frozen HEAD guard'
Require $jarBuilder 'Frozen worktree must be clean before production JAR build' 'production JAR clean worktree guard'
Require $jarBuilder 'clean test package' 'production JAR clean Maven build'
Forbid $jarBuilder 'maven:3\.9-eclipse-temurin-8' 'production JAR must not use floating Maven tag'
Require $jarValidator 'RemoteOps-Source-Commit' 'production JAR Manifest source binding'
Require $jarValidator 'ProductionAuthenticationProvider' 'production provider content gate'
Require $jarValidator 'ProductionTunnelEventListener' 'production listener content gate'
Require $jarValidator 'LeaseTransferStatusMonitor' 'production transfer monitor content gate'
Require $jarValidator 'LeaseTransferRegistry' 'production transfer registry content gate'
Require $jarValidator 'LeaseTransferPathResolver' 'production path resolver content gate'
Require $jarValidator 'LeaseTransferProtocol' 'production protocol content gate'
Require $jarValidator 'guac-manifest-fe012-04-poc' 'POC manifest exclusion gate'
Require $jarValidator 'Surefire reports' 'production Surefire gate'
Require $mysqlGate 'mysql@sha256:b3b90af2a6552ae30c266fdb7d5dd55f3afb72404bb78d37fe8a23eb857fd3fb' 'FE-012-05B fixed MySQL digest'
Require $mysqlGate '--platform.*linux/amd64' 'FE-012-05B MySQL linux/amd64 gate'
Require $mysqlGate 'refusing implicit pull' 'FE-012-05B no-implicit-pull MySQL gate'
Require $mysqlGate 'test_fe012_05b_mysql_migration.py' 'FE-012-05B migration gate'
Require $mysqlGate 'test_fe012_05b_mysql_barrier.py' 'FE-012-05B concurrency gate'
$artifactInput = $artifactInputManifest | ConvertFrom-Json
if (@($artifactInput.tracked_files) -notcontains 'tools/validate-fe009-production-jar.ps1') {
    throw 'FE-012-05B artifact input manifest must register the production JAR validator'
}
if (@($artifactInput.PSObject.Properties.Name) -notcontains 'tracked_file_metadata') {
    throw 'FE-012-05B artifact input manifest must declare tracked_file_metadata'
}
$artifactSourceCommit = (git -C $repo rev-parse HEAD).Trim()
Get-P2ArtifactInputIdentity -Repository $repo -SourceCommit $artifactSourceCommit -ArtifactId 'guacamole-extension-jar' |
    Out-Null

Require $validator "SENSITIVE_SCAN_DECODE_FAILED" 'strict sensitive scan UTF-8 failure'
Require $validator 'placeholderPattern' 'explicit sensitive-scan placeholder allowlist'
Require $validator 'bareSecretPattern' 'unquoted sensitive literal scan'
Require $validator 'controlledTestPlaceholderPattern' 'controlled test-path exact allowlist'
Require $validator 'codeReferenceExtensions' 'code-only identifier reference allowlist'
Require $validator 'isQuotedValue' 'quoted identifier values are not references'
Require $validator 'ReadAllLines\(\$manifestFiles\[0\]\.File\.FullName' 'UTF-8 manifest path handling'
foreach ($extension in @('.py', '.ts', '.tsx', '.js', '.jsx', '.java', '.vue', '.toml', '.ini', '.html', '.css')) {
    Require $validator ([regex]::Escape($extension)) "sensitive scan extension $extension"
}
Require $validatorTest 'test_local_auth.py' 'real source tree test fixture coverage'
Require $validatorTest 'AdminUsers.test.ts' 'real frontend test fixture coverage'
Require $validatorTest '0\.7\.0-r3' 'validator r3 fixture'
Require $validatorTest 'FE-009C' 'validator FE-009C fixture docs'
Require $validatorTest 'duplicate' 'validator duplicate FE-009A document negative fixture'
Require $validatorTest 'wrong-version' 'validator wrong version negative fixture'
Require $packageTest "\$version = '0\.7\.0-r3'" 'PS5.1 r3 builder fixture'
Require $packageTest '0\.7\.0-r1' 'PS5.1 r1 wrong-version negative fixture'
Require $packageTest '9\.9\.9-r9' 'PS5.1 arbitrary wrong-version negative fixture'

Require $task 'v0\.7\.0-r2' 'FE-009A candidate version'
Require $task 'FE-010.*(deferred|POC_BLOCKED)' 'deferred FE-010 boundary'
Require $adr 'FE-009A' 'ADR-0061 scope'
Require $matrix 'v0\.7\.0-r2' 'FE-009A matrix candidate version'
Require $manual 'v0\.7\.0-r2' 'FE-009A manual version'
foreach ($field in $canonicalFields) {
    $pattern = [regex]::Escape($field) + '=PASS\|FAIL\|PENDING'
    Require $manual $pattern "manual canonical field $field"
}
Require $manual 'MySQL 8\.4' 'manual runtime pending boundary'
Require $matrix 'PENDING' 'matrix company pending boundary'
Forbid $manual 'PARTIAL' 'manual uses only PASS/FAIL/PENDING'
Forbid $matrix 'LOCAL PASS' 'matrix does not invent local status values'

Require $currentTask 'v0\.7\.0-r3' 'FE-009C candidate version'
Require $currentTask 'DEDICATED.*1' 'FE-009C DEDICATED refresh cap'
Require $currentTask 'POOL.*2' 'FE-009C POOL refresh cap'
Require $currentTask '900' 'FE-009C snapshot safety window'
Require $currentTask 'FE-010' 'FE-009C FE-010 boundary'
Require $currentMatrix 'v0\.7\.0-r3' 'FE-009C matrix candidate version'
Require $currentMatrix 'PENDING' 'FE-009C company pending boundary'
Require $currentManual 'FE009C_COMPANY_ENTRY=YES' 'FE-009C current company entry marker'
Require $currentManual 'MySQL 8\.4' 'FE-009C runtime pending boundary'
Require $currentManual 'rollback' 'FE-009C rollback procedure'

Require $status 'FE-009A.*v0\.7\.0-r2' 'current FE-009A project status'
Require $status 'LOCAL_GATES_PASS' 'status local gates state'
Require $status 'PACKAGE_BUILDER_READY' 'status package builder state'
Require $status 'COMPANY_PENDING' 'status company pending state'
Require $status 'FE-010.*(deferred|POC_BLOCKED)' 'current project FE-010 status'
Require $backlog 'FE-009A.*PACKAGE_BUILDER_READY' 'backlog FE-009A package-ready status'
Require $backlog 'FE-010.*(DEFERRED|POC_BLOCKED)' 'backlog FE-010 deferred status'
Require $roadmap 'FE-009A.*v0\.7\.0-r2' 'roadmap FE-009A release status'
Require $decisions 'D-084' 'decision D-084 release fence'
Require $decisions 'D-085.*FE-009B' 'decision FE-009B scope'
Require $risks 'R-089' 'risk R-089 release blocker'
Require $risks 'FE-009A.*v0\.7\.0-r2' 'risk FE-009A release boundary'
Require $future 'FE-010.*(DEFERRED|POC_BLOCKED)' 'future optimization FE-010 boundary'
Require $releaseChecklist 'FE-009A.*v0\.7\.0-r2' 'release checklist FE-009A section'
Require $releaseChecklist 'ReleaseFamily FE-009' 'release checklist FE-009 release family'
Require $releaseChecklist 'FE-010 POC' 'release checklist FE-010 exclusion'
Forbid $releaseChecklist 'ZIP (is|does not exist)' 'release checklist dynamic ZIP state'
Require $knowledgeHome 'FE-009A.*v0\.7\.0-r2' 'knowledge-base home current status'
Require $next 'FE-009A.*v0\.7\.0-r2' 'knowledge-base next-stage status'
Require $kbDecisions 'D-084' 'knowledge-base decision status'
Require $kbLog 'FE-009A' 'knowledge-base log status'
Require $kbLog 'v0\.7\.0-r2' 'knowledge-base log release version'

foreach ($file in @($taskFile, $adrFile, $matrixFile, $manualFile, $historicalTaskFile, $historicalReportFile, $currentTaskFile, $currentMatrixFile, $currentManualFile, $adr58, $adr60, $adr64, $oldManual)) {
    Require-Tracked (Relative $file)
}
foreach ($path in @('tools/test-fe009-validator.ps1', 'tools/test-fe009-production-jar.ps1', 'tools/build-fe009-production-jar.ps1', 'tools/validate-fe009-production-jar.ps1', 'tools/test-fe012-05b-mysql.ps1')) {
    Require-Tracked $path
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: FE009C r3 package contracts and FE009B inheritance'
