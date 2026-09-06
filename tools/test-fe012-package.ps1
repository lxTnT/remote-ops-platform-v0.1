[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$repoRoot = $repo
$validator = Join-Path $repo 'tools/validate-delivery-package.ps1'
$builder = Join-Path $repo 'tools/build-fe012-package.ps1'
$root = Join-Path ([IO.Path]::GetTempPath()) ('fe012-package-contract-' + [guid]::NewGuid().ToString('N'))
$utf8 = New-Object Text.UTF8Encoding($false)
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Require-Text {
    param([string]$Path, [string]$Pattern, [string]$Reason)
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "missing FE-012 release-chain file: $Path" }
    $text = [IO.File]::ReadAllText($Path)
    if ($text -notmatch $Pattern) { throw "FE-012 release-chain contract missing: $Reason" }
}

function Get-OfficialNativeLoadFunctionsForTest {
    $tokens = $null
    $errors = $null
    $ast = [System.Management.Automation.Language.Parser]::ParseFile($builder, [ref]$tokens, [ref]$errors)
    if ($errors.Count -ne 0) { throw 'FE-012 builder cannot be parsed for native-load binding fixture' }
    $functionNames = @(
        'Get-OfficialNativeLoadProperty',
        'Throw-OfficialNativeLoadEvidenceBlocked',
        'Get-NormalizedOfficialNativeLoadPath',
        'Get-OfficialNativeLoadImageSet',
        'Initialize-OfficialNativeLoadNativeMethods',
        'Open-OfficialNativeLoadStream',
        'Assert-OfficialNativeLoadHandle',
        'Assert-OfficialNativeLoadEvidence',
        'Assert-OfficialNativeLoadEvidenceBinding'
    )
    $functions = @($ast.FindAll({
        param($node)
        $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and
            $functionNames -contains $node.Name
    }, $true) | Sort-Object { $_.Extent.StartOffset })
    if ($functions.Count -ne $functionNames.Count) {
        throw 'FE-012 builder native-load binding functions are incomplete'
    }
    return (($functions | ForEach-Object { $_.Extent.Text }) -join "`n`n")
}

function New-TestJar {
    param([string]$Path, [string]$SourceCommit)
    $stream = [IO.File]::Open($Path, [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $archive = New-Object IO.Compression.ZipArchive($stream, [IO.Compression.ZipArchiveMode]::Create, $false)
    try {
        $entry = $archive.CreateEntry('META-INF/MANIFEST.MF')
        $writer = New-Object IO.StreamWriter($entry.Open(), [Text.Encoding]::ASCII)
        try { $writer.Write("Manifest-Version: 1.0`r`nRemoteOps-Source-Commit: $SourceCommit`r`n`r`n") }
        finally { $writer.Dispose() }
    }
    finally { $archive.Dispose(); $stream.Dispose() }
}

function New-TestZip {
    param([string]$Directory, [string]$ZipPath)
    $stream = [IO.File]::Open($ZipPath, [IO.FileMode]::Create, [IO.FileAccess]::Write, [IO.FileShare]::None)
    $archive = New-Object IO.Compression.ZipArchive($stream, [IO.Compression.ZipArchiveMode]::Create, $false)
    try {
        foreach ($file in @(Get-ChildItem -LiteralPath $Directory -Recurse -File)) {
            $relative = $file.FullName.Substring($Directory.Length + 1).Replace('\', '/')
            $entry = $archive.CreateEntry($relative, [IO.Compression.CompressionLevel]::Optimal)
            $input = [IO.File]::OpenRead($file.FullName)
            $output = $null
            try { $output = $entry.Open(); $input.CopyTo($output) }
            finally { if ($null -ne $output) { $output.Dispose() }; $input.Dispose() }
        }
    }
    finally { $archive.Dispose(); $stream.Dispose() }
}

function Write-TestManifestSha {
    param([string]$Directory)
    $manifestPath = Join-Path $Directory 'MANIFEST-SHA256.txt'
    $rows = @(Get-ChildItem -LiteralPath $Directory -Recurse -File |
        Where-Object { $_.FullName -ne $manifestPath } |
        ForEach-Object {
            $relative = $_.FullName.Substring($Directory.Length + 1).Replace('\', '/')
            $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
            "$hash  $relative"
        } | Sort-Object)
    [IO.File]::WriteAllText($manifestPath, (($rows -join "`n") + "`n"), $utf8)
}

function Rebuild-TestZip {
    param([string]$Directory, [string]$ZipPath)
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    Write-TestManifestSha -Directory $Directory
    New-TestZip -Directory $Directory -ZipPath $ZipPath
}

function New-TestImageManifest {
    param([string]$ImageDirectory, [string]$SourceCommit)
    $archives = @(
        'remote-ops_api_fe012-test-linux-amd64.tar',
        'remote-ops_gateway_fe012-test-linux-amd64.tar',
        'mysql_8.4-linux-amd64.tar',
        'mysql_8.0-linux-amd64.tar',
        'guacamole_guacamole_1.6.0-linux-amd64.tar',
        'guacamole_guacd_1.6.0-linux-amd64.tar',
        'remote-ops_frontend_fe012-test-linux-amd64.tar',
        'nginx_1.27-alpine-linux-amd64.tar'
    )
    $images = @(
        'remote-ops/api:fe012-test',
        'remote-ops/gateway:fe012-test',
        'mysql:8.4',
        'mysql:8.0',
        'guacamole/guacamole:1.6.0',
        'guacamole/guacd:1.6.0',
        'remote-ops/frontend:fe012-test',
        'nginx:1.27-alpine'
    )
    $entries = @()
    for ($index = 0; $index -lt $archives.Count; $index++) {
        $archivePath = Join-Path $ImageDirectory $archives[$index]
        [IO.File]::WriteAllText($archivePath, "fixture-$index`n", [Text.Encoding]::ASCII)
        $official = $index -ge 2 -and $index -ne 6
        $entries += [ordered]@{
            image = $images[$index]
            image_id = "sha256:$('a' * 64)"
            platform = 'linux/amd64'
            source_commit = $SourceCommit
            repo_digest = if ($official) { "$($images[$index].Split(':')[0])@sha256:$('d' * 64)" } else { '' }
            build_mode = if ($official) { 'official' } else { 'online' }
            baseline_image_id = ''
            baseline_original_revision = ''
            baseline_reference = ''
            archive = $archives[$index]
            sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash.ToLowerInvariant()
        }
    }
    [IO.File]::WriteAllText((Join-Path $ImageDirectory 'MANIFEST.json'), (($entries | ConvertTo-Json -Depth 6) + "`n"), $utf8)
    [IO.File]::WriteAllText((Join-Path $ImageDirectory 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)
}

function New-TestPackage {
    param(
        [string]$Directory,
        [string]$ZipPath,
        [string]$SourceCommit,
        [string]$Version = '0.9.0-r4',
        [bool]$DuplicateCompanyGuide = $false,
        [bool]$IncludePoc = $false,
        [string]$OmitCompanyMarker = '',
        [string]$MalformedCompanyMarker = '',
        [bool]$CompanyGuideCrlf = $false
    )
    New-Item -ItemType Directory -Force -Path $Directory | Out-Null
    $imageDirectory = Join-Path $Directory 'deploy/p2-003/offline-images'
    New-Item -ItemType Directory -Force -Path $imageDirectory | Out-Null
    New-TestImageManifest -ImageDirectory $imageDirectory -SourceCommit $SourceCommit
    $envDirectory = Join-Path $Directory 'deploy/p2-003'
    [IO.File]::WriteAllText((Join-Path $envDirectory '.env.example'), "API_IMAGE=remote-ops/api:fe012-test`nGATEWAY_IMAGE=remote-ops/gateway:fe012-test`nFRONTEND_IMAGE=remote-ops/frontend:fe012-test`n", $utf8)

    New-Item -ItemType Directory -Force -Path (Join-Path $Directory 'extensions') | Out-Null
    $jarPath = Join-Path $Directory 'extensions/remote-ops-guacamole.jar'
    New-TestJar -Path $jarPath -SourceCommit $SourceCommit
    $jarHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarPath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $Directory 'extensions/remote-ops-guacamole.jar.sha256'), "$jarHash  remote-ops-guacamole.jar`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $Directory 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)

    $readme = @(
        "# FE-012 Remote Ops cumulative internal pilot delivery v$Version",
        '',
        'ReleaseFamily: FE-012',
        "Package-Version: $Version",
        "Source Git commit: $SourceCommit",
        'Company execution entry: read docs/development/FE-012-company-guide.md first; it is the only FE-012 company entry.',
        'FE-012-04 POC is not included.',
        'Do not add real credentials, hospital data, IPs, tokens, certificates or runtime logs to this package.'
    ) -join "`n"
    [IO.File]::WriteAllText((Join-Path $Directory 'P2-003-DELIVERY-README.md'), "$readme`n", $utf8)

    foreach ($relative in @(
        'docs/tasks/FE-009A-support.md',
        'docs/tasks/FE-009B-support.md',
        'docs/tasks/FE-009C-support.md',
        'docs/tasks/FE-009-history.md',
        'docs/adr/ADR-0058-support.md',
        'docs/adr/ADR-0060-support.md',
        'docs/adr/ADR-0061-support.md',
        'docs/adr/ADR-0062-support.md',
        'docs/adr/ADR-0064-support.md',
        'docs/development/FE-009A-support.md',
        'docs/development/FE-009B-support.md',
        'docs/development/FE-009C-support.md',
        'docs/reports/FE-009A-support.md',
        'docs/reports/FE-009B-support.md',
        'docs/reports/FE-009C-support.md',
        'docs/reports/FE-009-history.md',
        'docs/tasks/FE-011-support.md',
        'docs/tasks/FE-011-R2-support.md',
        'docs/adr/ADR-0065-support.md',
        'docs/development/FE-011-support.md',
        'docs/reports/FE-011-support.md',
        'docs/tasks/FE-012-main.md',
        'docs/tasks/FE-012-05-task.md',
        'docs/tasks/FE-012-07-task.md',
        'docs/tasks/FE-012-10-v0.9.0-r2-task.md',
        'docs/tasks/FE-012-11-v0.9.0-r3-task.md',
        'docs/tasks/FE-012-12-v0.9.0-r3-task.md',
        'docs/adr/ADR-0066-fe012.md',
        'docs/adr/ADR-0067-fe012.md',
        'docs/reports/FE-012-matrix.md'
    )) {
        $path = Join-Path $Directory $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $path) | Out-Null
        [IO.File]::WriteAllText($path, "FE-012 cumulative release fixture`n", $utf8)
    }
    $companyGuide = Join-Path $Directory 'docs/development/FE-012-company-guide.md'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $companyGuide) | Out-Null
    $companyGuideLines = @(
        'FE012_COMPANY_ENTRY=YES',
        "Package-Version: $Version",
        'TRANSFER_ID_UNIQUE=PASS|FAIL|PENDING',
        'TRANSFER_AUDIT_PAIRING=PASS|FAIL|PENDING',
        'TRANSFER_STATUS_RECOVERY=PASS|FAIL|PENDING',
        'TRANSFER_DENIAL_ATTRIBUTION=PASS|FAIL|PENDING',
        'OLD_MONITOR_ISOLATION=PASS|FAIL|PENDING',
        'EXPIRY_WORKER_PVE_EGRESS=PASS|FAIL|PENDING',
        'EXPIRY_REFRESH_BUDGET=PASS|FAIL|PENDING',
        'EXPIRY_DEDICATED_REUSE=PASS|FAIL|PENDING',
        'EXPIRY_POOL_REUSE=PASS|FAIL|PENDING',
        'PVE_ERROR_FAIL_CLOSED=PASS|FAIL|PENDING',
        'TSCLIENT_DRIVE_NAME=PASS|FAIL|PENDING',
        'RDPDR_FILESYSTEM_OPEN=PASS|FAIL|PENDING',
        'TSCLIENT_READ=PASS|FAIL|PENDING',
        'TSCLIENT_WRITE=PASS|FAIL|PENDING',
        'UPLOAD_ONLY_RDPDR=PASS|FAIL|PENDING',
        'BOTH_RDPDR=PASS|FAIL|PENDING',
        'ROLLBACK_TARGET=BLOCKED'
    )
    if (-not [string]::IsNullOrWhiteSpace($OmitCompanyMarker)) {
        $companyGuideLines = @($companyGuideLines | Where-Object { $_ -notmatch ('^' + [regex]::Escape($OmitCompanyMarker) + '=') })
    }
    if (-not [string]::IsNullOrWhiteSpace($MalformedCompanyMarker)) {
        $companyGuideLines = @($companyGuideLines | ForEach-Object {
            if ($_ -match ('^' + [regex]::Escape($MalformedCompanyMarker) + '=')) {
                "$MalformedCompanyMarker=UNKNOWN"
            }
            else { $_ }
        })
    }
    $companyGuideText = $companyGuideLines -join "`n"
    $companyGuideTerminator = "`n"
    if ($CompanyGuideCrlf) {
        $companyGuideText = $companyGuideText.Replace("`n", "`r`n")
        $companyGuideTerminator = "`r`n"
    }
    [IO.File]::WriteAllText($companyGuide, "$companyGuideText$companyGuideTerminator", $utf8)
    if ($DuplicateCompanyGuide) {
        [IO.File]::WriteAllText((Join-Path $Directory 'docs/development/FE-012-company-guide-duplicate.md'), "FE012_COMPANY_ENTRY=YES`n", $utf8)
    }
    if ($IncludePoc) {
        $poc = Join-Path $Directory 'deploy/p2-003/fe012-04-poc/README.md'
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $poc) | Out-Null
        [IO.File]::WriteAllText($poc, 'POC must not be packaged.' + "`n", $utf8)
        $pocManifest = Join-Path $Directory 'gateway/guacamole-extension/production/src/main/resources/guac-manifest-fe012-04-poc.json'
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $pocManifest) | Out-Null
        [IO.File]::WriteAllText($pocManifest, '{"poc":true}' + "`n", $utf8)
    }
    Rebuild-TestZip -Directory $Directory -ZipPath $ZipPath
}

function Invoke-Validator {
    param([string]$ZipPath)
    $ps51 = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    if (-not (Test-Path -LiteralPath $ps51 -PathType Leaf)) { $ps51 = (Get-Command pwsh.exe).Source }
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $output = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $validator -ZipPath $ZipPath 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $old }
    return [pscustomobject]@{ Output = $output; ExitCode = $exitCode }
}

function Assert-ValidatorFail {
    param([object]$Result, [string]$Pattern, [string]$Reason)
    if ($Result.ExitCode -eq 0 -or $Result.Output -notmatch $Pattern) {
        throw "FE-012 validator negative fixture was accepted: $Reason`n$($Result.Output)"
    }
}

Require-Text $builder 'FE-012' 'FE-012 builder family marker'
Require-Text $builder 'FE-012-remote-ops-v0\.9\.0-r4\.zip' 'fixed FE-012 bundle name'
Require-Text $builder 'deploy/p2-003/fe012-04-poc' 'POC exclusion in builder'
Require-Text $builder 'deploy/p2-003/offline-images(?:/|\$)' 'historical offline image exclusion in builder'
Require-Text $builder 'ADR-0067' 'FE-012 worker PVE ADR inclusion in builder'
Require-Text $builder "Copy-TrackedFilesByPattern 'docs/reports'" 'FE-012 report selection in builder'
Require-Text $builder 'Publish-P2ValidatedPackage' 'atomic validated publish'
Require-Text $builder '\$stageRootOwnerMarker' 'FE-012 package stage root has no owner marker path'
Require-Text $builder 'function New-StageRootWithOwnerMarker' 'FE-012 package stage root ownership is not established explicitly'
Require-Text $builder 'function Assert-StageRootOwned' 'FE-012 package stage root ownership is not revalidated before cleanup'
Require-Text $builder 'function Assert-StageRootTreeSafe' 'FE-012 package stage root cleanup lacks a recursive reparse guard'
Require-Text $builder 'BLOCKED_CODE=STAGE_ROOT_CLEANUP_FAILED' 'FE-012 package stage root cleanup failure is not fixed-code blocked'
Require-Text $builder 'function Remove-OwnedStageRoot' 'FE-012 package stage root cleanup is not ownership guarded'
if ($builder.Contains('Remove-Item -LiteralPath $stageRoot -Recurse -Force')) {
    throw 'FE-012 package builder still recursively removes stageRoot without the ownership guard'
}
Require-Text $builder 'OfficialNativeLoadEvidence' 'FE-012 package builder does not accept the official native-load sidecar'
Require-Text $builder 'function Assert-OfficialNativeLoadEvidence' 'official native-load evidence validator is missing'
Require-Text $builder 'COMPANY_OFFICIAL_NATIVE_LOAD' 'native-load evidence does not identify the company official scope'
Require-Text $builder 'OFFICIAL_NATIVE_LOAD_EVIDENCE_MISSING' 'missing native-load evidence is not a fixed blocked result'
Require-Text $builder 'OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' 'invalid native-load evidence is not a fixed blocked result'
Require-Text $builder 'manifest_sha256' 'native-load evidence is not bound to the image Manifest SHA'
Require-Text $builder 'daemon_version' 'native-load evidence does not record the Docker daemon version'
Require-Text $builder 'String\]::Equals\(\$daemonVersion, ''29\.1\.3''' 'native-load evidence does not compare the company Docker 29.1.3 daemon case-sensitively'
Require-Text $builder 'images.Count -ne 8' 'native-load evidence does not require the complete eight-image set'
Require-Text $builder 'String\]::Equals\(\$loadMethod, ''docker-load''' 'native-load evidence does not compare the native load method case-sensitively'
Require-Text $builder 'String\]::Equals\(\$schema, ''fe012-official-native-load-v1''' 'native-load evidence schema comparison is not case-sensitive'
Require-Text $builder 'String\]::Equals\(\$result, ''PASS''' 'native-load evidence result comparison is not case-sensitive'
Require-Text $builder 'String\]::Equals\(\$origin, ''COMPANY_OFFICIAL_NATIVE_LOAD''' 'native-load evidence origin comparison is not case-sensitive'
Require-Text $builder 'Compare-Object \$expectedImages \$actualImages -CaseSensitive' 'native-load evidence image tags are not compared case-sensitively'
Require-Text $builder '\[StringComparison\]::Ordinal' 'native-load evidence exact tag binding is missing ordinal comparison'
Require-Text $builder 'Assert-OfficialNativeLoadEvidenceBinding -Evidence' 'native-load evidence is not checked against the exact image Manifest'
Require-Text $builder 'PACKAGE_PENDING' 'missing official native-load evidence does not remain PACKAGE_PENDING'
Require-Text $builder 'ls-files --error-unmatch' 'repository-resident native-load evidence is not rejected as an external-sidecar violation'
Require-Text $builder 'external sidecar' 'native-load evidence path guard does not require an external sidecar'
Require-Text $builder 'parent is a reparse point' 'native-load evidence parent reparse guard is missing'
Require-Text $builder 'Get-NormalizedOfficialNativeLoadPath' 'extended-length native-load evidence paths are not normalized before the repository-boundary check'
Require-Text $builder 'device paths are not allowed' 'device-path native-load evidence is not rejected'
Require-Text $builder 'extended paths must be drive or UNC paths' 'unsupported extended native-load evidence paths are not rejected'
Require-Text $builder 'FILE_FLAG_OPEN_REPARSE_POINT' 'native-load evidence open does not request the reparse-safe native flag'
Require-Text $builder 'dwShareMode' 'native-load evidence does not specify a read-sharing handle'
Require-Text $builder '0x00000001' 'native-load evidence does not hold a read-sharing handle during parsing'
Require-Text $builder 'FileOptions\.OpenReparsePoint' 'native-load evidence is not opened with a reparse-point-safe option'
Require-Text $builder 'GetFileInformationByHandleEx' 'native-load evidence handle attributes are not revalidated'
Require-Text $builder 'GetFinalPathNameByHandle' 'native-load evidence handle identity is not revalidated'
Require-Text $builder 'CreateFile' 'native-load evidence is not opened through a reparse-safe native handle'
Require-Text $builder 'Open-OfficialNativeLoadStream' 'native-load evidence does not hold a native reparse-safe handle'
Require-Text $builder 'Assert-OfficialNativeLoadHandle -Stream' 'native-load evidence is parsed without handle-held revalidation'
Require-Text $builder 'FileStream\]::new\(\$handle, \[IO\.FileAccess\]::Read, 4096, \$false\)' 'native-load evidence stream does not wrap the synchronous native handle safely'
Require-Text $validator 'isFe012Package' 'FE-012 validator branch'
Require-Text $validator 'FE-012 package version must be 0\.9\.0-r4' 'FE-012 fixed version'
Require-Text $validator 'FE-012 company entry' 'FE-012 company entry gate'
Require-Text $validator 'fe012-04-poc' 'FE-012 POC exclusion gate'
Require-Text $validator 'ADR-0067' 'FE-012 worker PVE ADR inclusion gate'
Require-Text $validator 'docs/reports/FE-012-\*\.md' 'FE-012 report presence gate'
$provenanceTest = Join-Path $repo 'tools/tests/test_validate_image_provenance_loaded.py'
$provenanceText = (Get-Content -Raw -LiteralPath $provenanceTest).Replace("`r`n", "`n").Replace("`r", "`n")
Require-Text $provenanceTest 'official_owned_tags' 'official native-load cleanup is not bound to expected image IDs'
Require-Text $provenanceTest 'def _remove_owned_tag' 'all disposable tag cleanup does not use a single ownership helper'
Require-Text $provenanceTest 'second = inspect\(\)' 'owned tag cleanup has no immediate second immutable ID inspect'
Require-Text $provenanceTest 'after = inspect\(\)' 'owned tag cleanup is not verified after removal'
Require-Text $provenanceTest 'cls\.owned_tags: list\[tuple\[str, str\]\]' 'business owned tag cleanup is not bound to expected image IDs'
Require-Text $provenanceTest 'for image, expected_id in getattr\(cls, "owned_tags", \[\]\)' 'business owned tag cleanup does not carry expected image IDs'
Require-Text $provenanceTest 'confirm = run_command' 'business owned tag cleanup has no second immutable ID inspect'
Require-Text $provenanceTest 'verify-absent' 'business owned tag cleanup is not verified after removal'
if ($provenanceText.Contains('for image in getattr(cls, "owned_tags", [])')) {
    throw 'business owned tag cleanup still removes a tag without an expected immutable ID'
}
foreach ($unsafeNegativeCleanup in @(
        'run_command("docker", "image", "rm", cross_component_tag',
        'run_command("docker", "image", "rm", wrong_prefix_tag',
        'run_command("docker", "image", "rm", daemon_old_tag')) {
    if ($provenanceText.Contains($unsafeNegativeCleanup)) {
        throw "negative tag cleanup still removes a mutable tag directly: $unsafeNegativeCleanup"
    }
}
Require-Text $provenanceTest 'official_restore_tags' 'official native-load test does not restore original target tags'
Require-Text $provenanceTest 'restore-source-missing' 'official native-load restore path does not fail closed when the source alias is missing'
Require-Text $provenanceTest 'BLOCKED official native Docker load failed' 'official native-load failures are not classified as BLOCKED'
Require-Text $provenanceTest 'BLOCKED native Docker load failed' 'business native-load failures are not classified as BLOCKED'
Require-Text $provenanceTest 'legacy_inspect_output' 'legacy negative does not classify Docker inspect outcomes'
Require-Text $provenanceTest 'legacy tag absence check' 'legacy negative can pass without an explicit absent tag result'
Require-Text $provenanceTest '_assert_tag_absent' 'official native-load test does not preflight target tags'
Require-Text $provenanceTest 'target_absent=1' 'official native-load test does not record a clean target-tag precondition'
Require-Text $provenanceTest 'source_id_captured=1' 'official native-load test does not capture an immutable source ID'

$nativeLoadFunctionText = Get-OfficialNativeLoadFunctionsForTest
. ([scriptblock]::Create($nativeLoadFunctionText))

$ps51 = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
if (-not (Test-Path -LiteralPath $ps51 -PathType Leaf)) { $ps51 = (Get-Command pwsh.exe).Source }
foreach ($wrongBuilderVersion in @('0.9.0-r1', '0.9.0-r2', '0.9.0-r3')) {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $builderWrongVersion = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version $wrongBuilderVersion -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test 2>&1 | Out-String)
        $builderWrongExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($builderWrongExitCode -eq 0 -or $builderWrongVersion -notmatch 'FE-012 package version must be 0\.9\.0-r4') {
        throw "FE-012 builder wrong-version negative gate was not enforced for $wrongBuilderVersion`n$builderWrongVersion"
    }
}

$previousPreference = $ErrorActionPreference
$ErrorActionPreference = 'Continue'
try {
    $protectedOutputResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
        -Version '0.9.0-r4' -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test `
        -OutputDirectory '.\artifacts\fe012-r3' 2>&1 | Out-String)
    $protectedOutputExitCode = $LASTEXITCODE
}
finally { $ErrorActionPreference = $previousPreference }
if ($protectedOutputExitCode -eq 0 -or $protectedOutputResult -notmatch 'output directory must be artifacts/fe012-r4') {
    throw "FE-012 protected output-directory negative gate was not enforced`n$protectedOutputResult"
}

New-Item -ItemType Directory -Force -Path $root | Out-Null
try {
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $missingEvidenceResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version '0.9.0-r4' -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test 2>&1 | Out-String)
        $missingEvidenceExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($missingEvidenceExitCode -eq 0 -or
        $missingEvidenceResult -notmatch 'PACKAGE_PENDING' -or
        $missingEvidenceResult -notmatch 'BLOCKED_CODE=OFFICIAL_NATIVE_LOAD_EVIDENCE_MISSING') {
        throw "FE-012 builder accepted missing official native-load evidence`n$missingEvidenceResult"
    }

    $localEvidencePath = Join-Path $root 'local-business-load.json'
    $localEvidence = [ordered]@{
        schema = 'fe012-official-native-load-v1'
        result = 'PASS'
        evidence_origin = 'LOCAL_BUSINESS_LOAD'
        load_method = 'docker-load'
        source_commit = ('a' * 40)
        image_tag = 'fe012-test'
        manifest_sha256 = ('b' * 64)
        daemon_version = '29.1.3'
        images = @()
    }
    [IO.File]::WriteAllText($localEvidencePath, ($localEvidence | ConvertTo-Json -Depth 8), $utf8)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $localEvidenceResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version '0.9.0-r4' -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test `
            -OfficialNativeLoadEvidence $localEvidencePath 2>&1 | Out-String)
        $localEvidenceExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($localEvidenceExitCode -eq 0 -or
        $localEvidenceResult -notmatch 'PACKAGE_PENDING' -or
        $localEvidenceResult -notmatch 'BLOCKED_CODE=OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID') {
        throw "FE-012 builder accepted local business load as official native-load evidence`n$localEvidenceResult"
    }

    $repoEvidenceDirectory = Join-Path $repo ('artifacts/fe012-r4/native-load-path-negative-' + [guid]::NewGuid().ToString('N'))
    $repoEvidencePath = Join-Path $repoEvidenceDirectory 'official-native-load.json'
    New-Item -ItemType Directory -Force -Path $repoEvidenceDirectory | Out-Null
    [IO.File]::WriteAllText($repoEvidencePath, '{}', $utf8)
    try {
        $previousPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $repoEvidenceResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
                -Version '0.9.0-r4' -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test `
                -OfficialNativeLoadEvidence $repoEvidencePath 2>&1 | Out-String)
            $repoEvidenceExitCode = $LASTEXITCODE
        }
        finally { $ErrorActionPreference = $previousPreference }
        if ($repoEvidenceExitCode -eq 0 -or
            $repoEvidenceResult -notmatch 'PACKAGE_PENDING' -or
            $repoEvidenceResult -notmatch 'BLOCKED_CODE=OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' -or
            $repoEvidenceResult -notmatch 'external sidecar') {
            throw "FE-012 builder accepted repository-resident official native-load evidence`n$repoEvidenceResult"
        }

        $extendedRepoEvidencePath = '\\?\' + $repoEvidencePath
        $previousPreference = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $extendedRepoEvidenceResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
                -Version '0.9.0-r4' -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test `
                -OfficialNativeLoadEvidence $extendedRepoEvidencePath 2>&1 | Out-String)
            $extendedRepoEvidenceExitCode = $LASTEXITCODE
        }
        finally { $ErrorActionPreference = $previousPreference }
        if ($extendedRepoEvidenceExitCode -eq 0 -or
            $extendedRepoEvidenceResult -notmatch 'PACKAGE_PENDING' -or
            $extendedRepoEvidenceResult -notmatch 'BLOCKED_CODE=OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID' -or
            $extendedRepoEvidenceResult -notmatch 'external sidecar') {
            throw "FE-012 builder accepted extended-length repository-resident official native-load evidence`n$extendedRepoEvidenceResult"
        }
    }
    finally {
        if (Test-Path -LiteralPath $repoEvidencePath -PathType Leaf) {
            Remove-Item -LiteralPath $repoEvidencePath -Force
        }
        if (Test-Path -LiteralPath $repoEvidenceDirectory -PathType Container) {
            Remove-Item -LiteralPath $repoEvidenceDirectory -Force
        }
    }

    $wrongDaemonEvidencePath = Join-Path $root 'wrong-daemon-native-load.json'
    $wrongDaemonImages = @(
        'remote-ops/api:fe012-test',
        'remote-ops/gateway:fe012-test',
        'mysql:8.4',
        'mysql:8.0',
        'guacamole/guacamole:1.6.0',
        'guacamole/guacd:1.6.0',
        'remote-ops/frontend:fe012-test',
        'nginx:1.27-alpine'
    ) | ForEach-Object {
        [ordered]@{ image = $_; image_id = ('sha256:' + ('c' * 64)); native_load = 'PASS' }
    }
    $wrongDaemonEvidence = [ordered]@{
        schema = 'fe012-official-native-load-v1'
        result = 'PASS'
        evidence_origin = 'COMPANY_OFFICIAL_NATIVE_LOAD'
        load_method = 'docker-load'
        source_commit = ('a' * 40)
        image_tag = 'fe012-test'
        manifest_sha256 = ('b' * 64)
        daemon_version = '29.7.2'
        images = @($wrongDaemonImages)
    }
    [IO.File]::WriteAllText($wrongDaemonEvidencePath, ($wrongDaemonEvidence | ConvertTo-Json -Depth 8), $utf8)
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $wrongDaemonResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version '0.9.0-r4' -ImageDirectory missing -ExtensionJar missing -ImageTag fe012-test `
            -OfficialNativeLoadEvidence $wrongDaemonEvidencePath 2>&1 | Out-String)
        $wrongDaemonExitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($wrongDaemonExitCode -eq 0 -or
        $wrongDaemonResult -notmatch 'PACKAGE_PENDING' -or
        $wrongDaemonResult -notmatch 'BLOCKED_CODE=OFFICIAL_NATIVE_LOAD_EVIDENCE_INVALID') {
        throw "FE-012 builder accepted non-29.1.3 native-load evidence`n$wrongDaemonResult"
    }

    $bindingDirectory = Join-Path $root 'native-load-binding-positive'
    $bindingImageDirectory = Join-Path $bindingDirectory 'images'
    New-Item -ItemType Directory -Force -Path $bindingImageDirectory | Out-Null
    $bindingSourceCommit = 'a' * 40
    New-TestImageManifest -ImageDirectory $bindingImageDirectory -SourceCommit $bindingSourceCommit
    $bindingManifestPath = Join-Path $bindingImageDirectory 'MANIFEST.json'
    $bindingManifestDocument = ('{"entries":' + [IO.File]::ReadAllText($bindingManifestPath) + '}') | ConvertFrom-Json
    $bindingManifestEntries = @($bindingManifestDocument.entries)
    $bindingImageRows = @($bindingManifestEntries | ForEach-Object {
        [ordered]@{ image = $_.image; image_id = $_.image_id; native_load = 'PASS' }
    })
    $bindingEvidencePath = Join-Path $bindingDirectory 'official-native-load.json'
    $bindingEvidence = [ordered]@{
        schema = 'fe012-official-native-load-v1'
        result = 'PASS'
        evidence_origin = 'COMPANY_OFFICIAL_NATIVE_LOAD'
        load_method = 'docker-load'
        source_commit = $bindingSourceCommit
        image_tag = 'fe012-test'
        manifest_sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $bindingManifestPath).Hash.ToLowerInvariant()
        daemon_version = '29.1.3'
        images = $bindingImageRows
    }
    [IO.File]::WriteAllText($bindingEvidencePath, ($bindingEvidence | ConvertTo-Json -Depth 8), $utf8)
    $validatedBindingEvidence = Assert-OfficialNativeLoadEvidence -Path $bindingEvidencePath -ImageTag 'fe012-test'
    Assert-OfficialNativeLoadEvidenceBinding -Evidence $validatedBindingEvidence `
        -ManifestEntries $bindingManifestEntries -ManifestPath $bindingManifestPath `
        -SourceCommit $bindingSourceCommit -ImageTag 'fe012-test'
    $caseEvidencePath = Join-Path $bindingDirectory 'official-native-load-case-negative.json'
    $caseEvidence = ($bindingEvidence | ConvertTo-Json -Depth 8 | ConvertFrom-Json)
    $caseEvidence.image_tag = 'FE012-test'
    [IO.File]::WriteAllText($caseEvidencePath, ($caseEvidence | ConvertTo-Json -Depth 8), $utf8)
    $caseRejected = $false
    try {
        Assert-OfficialNativeLoadEvidence -Path $caseEvidencePath -ImageTag 'fe012-test' | Out-Null
    }
    catch {
        if ($_.Exception.Message -like 'BLOCKED:*') {
            $caseRejected = $true
        }
        else { throw }
    }
    if (-not $caseRejected) {
        throw 'FE-012 builder accepted case-variant official native-load image tag'
    }
    $caseFieldVariants = @(
        @{ Name = 'schema'; Value = 'FE012-OFFICIAL-NATIVE-LOAD-V1' },
        @{ Name = 'result'; Value = 'pass' },
        @{ Name = 'evidence_origin'; Value = 'company_official_native_load' },
        @{ Name = 'load_method'; Value = 'DOCKER-LOAD' }
    )
    foreach ($variant in $caseFieldVariants) {
        $fieldCaseEvidencePath = Join-Path $bindingDirectory ("official-native-load-$($variant.Name)-case-negative.json")
        $fieldCaseEvidence = ($bindingEvidence | ConvertTo-Json -Depth 8 | ConvertFrom-Json)
        $fieldCaseEvidence.($variant.Name) = $variant.Value
        [IO.File]::WriteAllText($fieldCaseEvidencePath, ($fieldCaseEvidence | ConvertTo-Json -Depth 8), $utf8)
        $fieldRejected = $false
        try {
            Assert-OfficialNativeLoadEvidence -Path $fieldCaseEvidencePath -ImageTag 'fe012-test' | Out-Null
        }
        catch {
            if ($_.Exception.Message -like 'BLOCKED:*') { $fieldRejected = $true }
            else { throw }
        }
        if (-not $fieldRejected) {
            throw "FE-012 builder accepted case-variant official native-load $($variant.Name)"
        }
    }
    $nativeCaseEvidencePath = Join-Path $bindingDirectory 'official-native-load-native-load-case-negative.json'
    $nativeCaseEvidence = ($bindingEvidence | ConvertTo-Json -Depth 8 | ConvertFrom-Json)
    $nativeCaseEvidence.images[0].native_load = 'pass'
    [IO.File]::WriteAllText($nativeCaseEvidencePath, ($nativeCaseEvidence | ConvertTo-Json -Depth 8), $utf8)
    $nativeCaseRejected = $false
    try {
        Assert-OfficialNativeLoadEvidence -Path $nativeCaseEvidencePath -ImageTag 'fe012-test' | Out-Null
    }
    catch {
        if ($_.Exception.Message -like 'BLOCKED:*') { $nativeCaseRejected = $true }
        else { throw }
    }
    if (-not $nativeCaseRejected) {
        throw 'FE-012 builder accepted case-variant native_load status'
    }
    foreach ($invalidExtendedPath in @(
        '\\?\GLOBALROOT\Device\HarddiskVolumeShadowCopy1\evidence.json',
        '\\?\Volume{00000000-0000-0000-0000-000000000000}\evidence.json'
    )) {
        $pathRejected = $false
        try {
            Get-NormalizedOfficialNativeLoadPath $invalidExtendedPath | Out-Null
        }
        catch {
            if ($_.Exception.Message -like 'BLOCKED:*') { $pathRejected = $true }
            else { throw }
        }
        if (-not $pathRejected) {
            throw "FE-012 builder accepted unsupported extended sidecar path: $invalidExtendedPath"
        }
    }
    Write-Output 'CHECK: FE-012 official native-load evidence binding positive fixture'
    Write-Output 'CHECK: FE-012 official native-load evidence missing/local negatives'

    $sourceCommit = 'a' * 40
    $positiveDirectory = Join-Path $root 'positive'
    $positiveZip = Join-Path $root 'FE-012-remote-ops-v0.9.0-r4.zip'
    New-TestPackage -Directory $positiveDirectory -ZipPath $positiveZip -SourceCommit $sourceCommit
    $positive = Invoke-Validator -ZipPath $positiveZip
    if ($positive.ExitCode -ne 0 -or $positive.Output -notmatch 'RESULT: PASS') {
        throw "FE-012 positive fixture did not pass`n$($positive.Output)"
    }

    $crlfDirectory = Join-Path $root 'positive-company-guide-crlf'
    $crlfZip = Join-Path $root 'FE-012-positive-company-guide-crlf.zip'
    New-TestPackage -Directory $crlfDirectory -ZipPath $crlfZip -SourceCommit $sourceCommit -CompanyGuideCrlf:$true
    $crlfPositive = Invoke-Validator -ZipPath $crlfZip
    if ($crlfPositive.ExitCode -ne 0 -or $crlfPositive.Output -notmatch 'RESULT: PASS') {
        throw "FE-012 CRLF company-guide fixture did not pass`n$($crlfPositive.Output)"
    }

    foreach ($wrongPackageVersion in @('0.9.0-r1', '0.9.0-r2', '0.9.0-r3')) {
        $wrongVersionDirectory = Join-Path $root ("wrong-version-" + $wrongPackageVersion)
        $wrongVersionZip = Join-Path $root ("FE-012-wrong-version-" + $wrongPackageVersion + '.zip')
        New-TestPackage -Directory $wrongVersionDirectory -ZipPath $wrongVersionZip -SourceCommit $sourceCommit -Version $wrongPackageVersion
        Assert-ValidatorFail (Invoke-Validator $wrongVersionZip) 'FE-012 package version must be 0\.9\.0-r4' "wrong version $wrongPackageVersion"
    }

    $duplicateDirectory = Join-Path $root 'duplicate-entry'
    $duplicateZip = Join-Path $root 'FE-012-duplicate-entry.zip'
    New-TestPackage -Directory $duplicateDirectory -ZipPath $duplicateZip -SourceCommit $sourceCommit -DuplicateCompanyGuide:$true
    Assert-ValidatorFail (Invoke-Validator $duplicateZip) 'exactly one FE-012 company entry' 'duplicate company guide'

    $pocDirectory = Join-Path $root 'poc-entry'
    $pocZip = Join-Path $root 'FE-012-poc-entry.zip'
    New-TestPackage -Directory $pocDirectory -ZipPath $pocZip -SourceCommit $sourceCommit -IncludePoc:$true
    Assert-ValidatorFail (Invoke-Validator $pocZip) 'FE-012 package contains excluded POC' 'POC runtime directory'

    $companyStatusMarkers = @(
        'TRANSFER_ID_UNIQUE',
        'TRANSFER_AUDIT_PAIRING',
        'TRANSFER_STATUS_RECOVERY',
        'TRANSFER_DENIAL_ATTRIBUTION',
        'OLD_MONITOR_ISOLATION',
        'EXPIRY_WORKER_PVE_EGRESS',
        'EXPIRY_REFRESH_BUDGET',
        'EXPIRY_DEDICATED_REUSE',
        'EXPIRY_POOL_REUSE',
        'PVE_ERROR_FAIL_CLOSED',
        'TSCLIENT_DRIVE_NAME',
        'RDPDR_FILESYSTEM_OPEN',
        'TSCLIENT_READ',
        'TSCLIENT_WRITE',
        'UPLOAD_ONLY_RDPDR',
        'BOTH_RDPDR'
    )
    foreach ($companyMarker in $companyStatusMarkers) {
        $missingMarkerDirectory = Join-Path $root ("missing-" + $companyMarker.ToLowerInvariant())
        $missingMarkerZip = Join-Path $root ("FE-012-missing-" + $companyMarker.ToLowerInvariant() + '.zip')
        New-TestPackage -Directory $missingMarkerDirectory -ZipPath $missingMarkerZip -SourceCommit $sourceCommit -OmitCompanyMarker $companyMarker
        Assert-ValidatorFail (Invoke-Validator $missingMarkerZip) ("missing or invalid " + $companyMarker) "missing $companyMarker"

        $malformedMarkerDirectory = Join-Path $root ("malformed-" + $companyMarker.ToLowerInvariant())
        $malformedMarkerZip = Join-Path $root ("FE-012-malformed-" + $companyMarker.ToLowerInvariant() + '.zip')
        New-TestPackage -Directory $malformedMarkerDirectory -ZipPath $malformedMarkerZip -SourceCommit $sourceCommit -MalformedCompanyMarker $companyMarker
        Assert-ValidatorFail (Invoke-Validator $malformedMarkerZip) ("missing or invalid " + $companyMarker) "malformed $companyMarker"
    }

    $rollbackDirectory = Join-Path $root 'rollback-not-blocked'
    $rollbackZip = Join-Path $root 'FE-012-rollback-not-blocked.zip'
    New-TestPackage -Directory $rollbackDirectory -ZipPath $rollbackZip -SourceCommit $sourceCommit -MalformedCompanyMarker 'ROLLBACK_TARGET'
    Assert-ValidatorFail (Invoke-Validator $rollbackZip) 'must freeze ROLLBACK_TARGET=BLOCKED' 'rollback target is not frozen as BLOCKED'

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-012 release builder static contracts, positive validator, fixed-version/output/company-entry/POC/cumulative-field negative gates'
}
finally {
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
