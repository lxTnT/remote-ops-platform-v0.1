[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$validator = Join-Path $repo 'tools/validate-delivery-package.ps1'
$root = Join-Path ([IO.Path]::GetTempPath()) ('fe009-validator-' + [guid]::NewGuid().ToString('N'))
$utf8 = New-Object Text.UTF8Encoding($false)
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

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
    param([string]$Directory, [bool]$Corrupt)
    $manifestPath = Join-Path $Directory 'MANIFEST-SHA256.txt'
    $rows = @(Get-ChildItem -LiteralPath $Directory -Recurse -File |
        Where-Object { $_.FullName -ne $manifestPath } |
        ForEach-Object {
            $relative = $_.FullName.Substring($Directory.Length + 1).Replace('\', '/')
            $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
            "$hash  $relative"
        } | Sort-Object)
    if ($Corrupt) { $rows[0] = ('f' * 64) + $rows[0].Substring(64) }
    [IO.File]::WriteAllText($manifestPath, (($rows -join "`n") + "`n"), $utf8)
}

function Rebuild-TestZip {
    param([string]$Directory, [string]$ZipPath, [bool]$CorruptManifest = $false)
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
    Write-TestManifestSha -Directory $Directory -Corrupt:$CorruptManifest
    New-TestZip -Directory $Directory -ZipPath $ZipPath
}

function New-TestPackage {
    param(
        [string]$Directory,
        [string]$ZipPath,
        [string]$SourceCommit,
        [string]$JarSourceCommit,
        [bool]$CorruptManifest,
        [bool]$IncludeSensitiveContent
    )
    $imageDir = Join-Path $Directory 'deploy/p2-003/offline-images'
    New-Item -ItemType Directory -Force -Path $imageDir | Out-Null
    $archives = @(
        'remote-ops_api_validator-linux-amd64.tar',
        'remote-ops_gateway_validator-linux-amd64.tar',
        'mysql_8.4-linux-amd64.tar',
        'mysql_8.0-linux-amd64.tar',
        'guacamole_guacamole_1.6.0-linux-amd64.tar',
        'guacamole_guacd_1.6.0-linux-amd64.tar',
        'remote-ops_frontend_validator-linux-amd64.tar',
        'nginx_1.27-alpine-linux-amd64.tar'
    )
    $images = @('remote-ops/api:validator', 'remote-ops/gateway:validator', 'mysql:8.4', 'mysql:8.0', 'guacamole/guacamole:1.6.0', 'guacamole/guacd:1.6.0', 'remote-ops/frontend:validator', 'nginx:1.27-alpine')
    $entries = @()
    for ($i = 0; $i -lt $archives.Count; $i++) {
        $archivePath = Join-Path $imageDir $archives[$i]
        [IO.File]::WriteAllText($archivePath, "validator-$i`n", [Text.Encoding]::ASCII)
        $official = $i -ge 2 -and $i -ne 6
        $entries += [ordered]@{
            image = $images[$i]; image_id = "sha256:$('a' * 64)"; platform = 'linux/amd64'; source_commit = $SourceCommit
            repo_digest = if ($official) { "$($images[$i].Split(':')[0])@sha256:$('d' * 64)" } else { '' }
            build_mode = if ($official) { 'official' } else { 'online' }; baseline_image_id = ''; baseline_original_revision = ''; baseline_reference = ''
            archive = $archives[$i]; sha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash.ToLowerInvariant()
        }
    }
    [IO.File]::WriteAllText((Join-Path $imageDir 'MANIFEST.json'), (($entries | ConvertTo-Json -Depth 6) + "`n"), $utf8)
    [IO.File]::WriteAllText((Join-Path $imageDir 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)
    $envDir = Join-Path $Directory 'deploy/p2-003'
    [IO.File]::WriteAllText((Join-Path $envDir '.env.example'), "API_IMAGE=remote-ops/api:validator`nGATEWAY_IMAGE=remote-ops/gateway:validator`nFRONTEND_IMAGE=remote-ops/frontend:validator`n", $utf8)
    New-Item -ItemType Directory -Force -Path (Join-Path $Directory 'extensions') | Out-Null
    $jarPath = Join-Path $Directory 'extensions/remote-ops-guacamole.jar'
    New-TestJar -Path $jarPath -SourceCommit $JarSourceCommit
    $jarHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarPath).Hash.ToLowerInvariant()
    [IO.File]::WriteAllText((Join-Path $Directory 'extensions/remote-ops-guacamole.jar.sha256'), "$jarHash  remote-ops-guacamole.jar`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $Directory 'SOURCE-COMMIT.txt'), "$SourceCommit`n", [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $Directory 'P2-003-DELIVERY-README.md'), "# FE-009 controlled pilot delivery v0.7.0-r3`nReleaseFamily: FE-009`nPackage-Version: 0.7.0-r3`nCompany Ubuntu execution: read docs/development/FE-009C-company-runbook.md first; it is the only FE-009C company entry.`nFE-010 is not included.`n", $utf8)
    foreach ($path in @(
        'docs/tasks/FE-009A-task.md',
        'docs/tasks/FE-009B-task.md',
        'docs/tasks/FE-009C-task.md',
        'docs/adr/ADR-0061-revocation.md',
        'docs/adr/ADR-0062-config.md',
        'docs/adr/ADR-0064-on-demand-refresh.md',
        'docs/reports/FE-009A-matrix.md',
        'docs/reports/FE-009B-matrix.md',
        'docs/reports/FE-009C-matrix.md',
        'docs/development/FE-009A-company-runbook.md',
        'docs/development/FE-009B-company-runbook.md',
        'docs/development/FE-009C-company-runbook.md',
        'docs/development/FE-009C-operator.md',
        'docs/development/FE-009C-feedback.md',
        'docs/tasks/FE-009-historical-task.md',
        'docs/reports/FE-009-historical-report.md',
        'docs/adr/ADR-0058-resource.md',
        'docs/adr/ADR-0060-expiry.md'
    )) {
        $full = Join-Path $Directory $path
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $full) | Out-Null
        $fixtureText = if ($path -eq 'docs/development/FE-009C-company-runbook.md') {
            "FE-009C v0.7.0-r3 supporting fixture`nFE009C_COMPANY_ENTRY=YES`n"
        } else {
            "FE-009A v0.7.0-r2 supporting fixture`n"
        }
        [IO.File]::WriteAllText($full, $fixtureText, $utf8)
    }
    if ($IncludeSensitiveContent) {
        $testSecret = 'hardcoded-' + 'token-123456'
        [IO.File]::WriteAllText((Join-Path $Directory 'config.json'), ('{"token":"' + $testSecret + '"}' + "`n"), $utf8)
        [IO.File]::WriteAllText((Join-Path $Directory 'Dockerfile'), ('SECRET=' + $testSecret + "`n"), $utf8)
        [IO.File]::WriteAllText((Join-Path $Directory 'settings.py'), ('TOKEN = "' + $testSecret + '"' + "`n"), $utf8)
        [IO.File]::WriteAllText((Join-Path $Directory 'client.ts'), ('const API_KEY = "' + $testSecret + '";' + "`n"), $utf8)
        [IO.File]::WriteAllText((Join-Path $Directory 'Extension.java'), ('String SECRET = "' + $testSecret + '";' + "`n"), $utf8)
        [IO.File]::WriteAllText((Join-Path $Directory 'Workspace.vue'), ('const PASSWORD = "' + $testSecret + '";' + "`n"), $utf8)
    }
    Rebuild-TestZip -Directory $Directory -ZipPath $ZipPath -CorruptManifest:$CorruptManifest
}

function Invoke-Validator {
    param([string]$ZipPath)
    $ps51 = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $output = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $validator -ZipPath $ZipPath 2>&1 | Out-String); $exit = $LASTEXITCODE }
    finally { $ErrorActionPreference = $old }
    return [pscustomobject]@{ Output = $output; ExitCode = $exit }
}

function Assert-ValidatorFail {
    param([object]$Result, [string]$Pattern, [string]$Reason)
    if ($Result.ExitCode -eq 0 -or $Result.Output -notmatch $Pattern) {
        throw "validator negative fixture was accepted: $Reason`n$($Result.Output)"
    }
}

New-Item -ItemType Directory -Force -Path $root | Out-Null
try {
    $sourceCommit = (git -C $repo rev-parse HEAD).Trim()
    $positiveDir = Join-Path $root 'positive'
    $positiveZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3.zip'
    New-Item -ItemType Directory -Force -Path $positiveDir | Out-Null
    New-TestPackage -Directory $positiveDir -ZipPath $positiveZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    $positive = Invoke-Validator -ZipPath $positiveZip
    if ($positive.ExitCode -ne 0 -or $positive.Output -notmatch 'RESULT: PASS') { throw "validator positive r3 fixture did not pass`n$($positive.Output)" }

    $renamedZip = Join-Path $root 'renamed-fe009-delivery.zip'
    Copy-Item -LiteralPath $positiveZip -Destination $renamedZip
    $renamed = Invoke-Validator -ZipPath $renamedZip
    if ($renamed.ExitCode -ne 0 -or $renamed.Output -notmatch 'RESULT: PASS') { throw 'renamed FE-009 package did not receive metadata-based validation' }

    $wrongVersionDir = Join-Path $root 'wrong-version'
    $wrongVersionZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1-wrong-version.zip'
    New-Item -ItemType Directory -Force -Path $wrongVersionDir | Out-Null
    New-TestPackage -Directory $wrongVersionDir -ZipPath $wrongVersionZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    $readmePath = Join-Path $wrongVersionDir 'P2-003-DELIVERY-README.md'
    $readmeText = [IO.File]::ReadAllText($readmePath).Replace('Package-Version: 0.7.0-r3', 'Package-Version: 0.7.0-r2')
    [IO.File]::WriteAllText($readmePath, $readmeText, $utf8)
    Rebuild-TestZip -Directory $wrongVersionDir -ZipPath $wrongVersionZip
    Assert-ValidatorFail (Invoke-Validator $wrongVersionZip) 'FE-009 package version must be 0.7.0-r3' 'wrong-version'

    $duplicateDir = Join-Path $root 'duplicate'
    $duplicateZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-duplicate.zip'
    New-Item -ItemType Directory -Force -Path $duplicateDir | Out-Null
    New-TestPackage -Directory $duplicateDir -ZipPath $duplicateZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    $duplicateDoc = Join-Path $duplicateDir 'docs/tasks/FE-009B-duplicate.md'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $duplicateDoc) | Out-Null
    [IO.File]::WriteAllText($duplicateDoc, 'duplicate current FE-009B task`n', $utf8)
    Rebuild-TestZip -Directory $duplicateDir -ZipPath $duplicateZip
    Assert-ValidatorFail (Invoke-Validator $duplicateZip) 'must contain exactly one docs/tasks/FE-009B-\*\.md' 'duplicate'

    $oldEntryDir = Join-Path $root 'old-entry'
    $oldEntryZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-old-entry.zip'
    New-Item -ItemType Directory -Force -Path $oldEntryDir | Out-Null
    New-TestPackage -Directory $oldEntryDir -ZipPath $oldEntryZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    $oldEntry = Join-Path $oldEntryDir 'docs/development/FE-009-legacy-company-runbook.md'
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $oldEntry) | Out-Null
    [IO.File]::WriteAllText($oldEntry, 'historical entry must not be executable`n', $utf8)
    Rebuild-TestZip -Directory $oldEntryDir -ZipPath $oldEntryZip
    Assert-ValidatorFail (Invoke-Validator $oldEntryZip) 'FE-009 package contains excluded historical/FE-010 entries|old FE-009 company runbook' 'old execution entry'

    $missingDir = Join-Path $root 'missing-current'
    $missingZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-missing-current.zip'
    New-Item -ItemType Directory -Force -Path $missingDir | Out-Null
    New-TestPackage -Directory $missingDir -ZipPath $missingZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    Remove-Item -LiteralPath (Join-Path $missingDir 'docs/development/FE-009B-company-runbook.md') -Force
    Rebuild-TestZip -Directory $missingDir -ZipPath $missingZip
    Assert-ValidatorFail (Invoke-Validator $missingZip) 'must contain exactly one docs/development/FE-009B-\*\.md' 'missing current document'

    $sourceTreeDir = Join-Path $root 'real-source-tree'
    $sourceTreeZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-real-source-tree.zip'
    New-TestPackage -Directory $sourceTreeDir -ZipPath $sourceTreeZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    foreach ($sourceRoot in @('backend', 'frontend/src', 'gateway', 'tools')) {
        $sourcePath = Join-Path $repo $sourceRoot
        $destination = Join-Path $sourceTreeDir ('source-tree/' + $sourceRoot)
        New-Item -ItemType Directory -Force -Path $destination | Out-Null
        Copy-Item -LiteralPath $sourcePath -Destination (Split-Path -Parent $destination) -Recurse -Force
    }
    foreach ($docPattern in @('docs/tasks/FE-009A-*.md', 'docs/tasks/FE-009B-*.md', 'docs/adr/ADR-0061-*.md', 'docs/adr/ADR-0062-*.md', 'docs/reports/FE-009A-*.md', 'docs/reports/FE-009B-*.md', 'docs/development/FE-009A-*.md', 'docs/development/FE-009B-*.md', 'docs/tasks/FE-009-*.md', 'docs/reports/FE-009-*.md', 'docs/adr/ADR-0058-*.md', 'docs/adr/ADR-0060-*.md')) {
        $doc = Get-ChildItem -LiteralPath (Join-Path $repo (Split-Path $docPattern -Parent)) -Filter (Split-Path $docPattern -Leaf) -File | Select-Object -First 1
        $docRelative = $doc.FullName.Substring($repo.Length + 1).Replace('\', '/')
        $docDestination = Join-Path $sourceTreeDir ('source-tree/' + $docRelative)
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $docDestination) | Out-Null
        Copy-Item -LiteralPath $doc.FullName -Destination $docDestination -Force
    }
    foreach ($docRelative in @('docs/v0.2/README.md', 'docs/project/BACKLOG.md', 'docs/project/ROADMAP.md', 'docs/project/DECISIONS.md', 'docs/project/RISKS.md', 'docs/project/RELEASE-CHECKLIST.md', 'docs/project/FUTURE-OPTIMIZATIONS.md')) {
        $docSource = Join-Path $repo $docRelative
        $docDestination = Join-Path $sourceTreeDir ('source-tree/' + $docRelative)
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $docDestination) | Out-Null
        Copy-Item -LiteralPath $docSource -Destination $docDestination -Force
    }
    foreach ($ignoredName in @('__pycache__', '.mypy_cache', '.pytest_cache', '.ruff_cache', 'target', 'node_modules', 'dist')) {
        Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree') -Recurse -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object Name -eq $ignoredName | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
    }
    Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree/tools') -Filter 'test-*.ps1' -File -Force -ErrorAction SilentlyContinue | Remove-Item -Force
    $sourceTextExtensions = @('.py', '.ts', '.tsx', '.js', '.jsx', '.java', '.vue', '.toml', '.ini', '.html', '.css', '.md', '.txt', '.json', '.yml', '.yaml', '.ps1', '.sh', '.conf', '.template', '.sql', '.xml', '.properties')
    foreach ($sourceFile in @(Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree') -Recurse -File)) {
        if ($sourceFile.Extension -in $sourceTextExtensions -or $sourceFile.Name -like 'Dockerfile*' -or [string]::IsNullOrWhiteSpace($sourceFile.Extension)) {
            try {
                $sourceText = [IO.File]::ReadAllText($sourceFile.FullName)
                [IO.File]::WriteAllText($sourceFile.FullName, $sourceText.Replace("`r`n", "`n"), $utf8)
            } catch { }
        }
    }
    $sourceTreeFiles = @(Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree') -Recurse -File)
    if ($sourceTreeFiles.Count -lt 220) { throw "real source tree regression fixture is too small: $($sourceTreeFiles.Count)" }
    foreach ($requiredSourceFile in @('source-tree/backend/tests/test_local_auth.py', 'source-tree/gateway/tests/test_worker.py', 'source-tree/frontend/src/components/AdminUsers.test.ts')) {
        if (-not (Test-Path -LiteralPath (Join-Path $sourceTreeDir $requiredSourceFile) -PathType Leaf)) { throw "real source tree fixture omitted required test file: $requiredSourceFile" }
    }
    # A multiline resolver reference must not be mistaken for a hardcoded
    # secret merely because the bare-scan capture stops at its first comma.
    $multilineResolverFixture = Join-Path $sourceTreeDir 'source-tree/gateway/tests/test_multiline_resolver_reference.java'
    [IO.File]::WriteAllText($multilineResolverFixture, ('SECRET = setting(SAFE_PROPERTY,' + [Environment]::NewLine + '    "SAFE_ENV")' + [Environment]::NewLine), $utf8)
    Rebuild-TestZip -Directory $sourceTreeDir -ZipPath $sourceTreeZip
    $sourceTreeResult = Invoke-Validator -ZipPath $sourceTreeZip
    if ($sourceTreeResult.ExitCode -ne 0 -or $sourceTreeResult.Output -notmatch 'RESULT: PASS') { throw "real FE-009A source tree sensitive scan regression failed`n$($sourceTreeResult.Output)" }

    $manifestDir = Join-Path $root 'bad-manifest'
    $manifestZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-bad-manifest.zip'
    New-Item -ItemType Directory -Force -Path $manifestDir | Out-Null
    New-TestPackage -Directory $manifestDir -ZipPath $manifestZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$true -IncludeSensitiveContent:$false
    Assert-ValidatorFail (Invoke-Validator $manifestZip) 'MANIFEST-SHA256 validation failed' 'bad MANIFEST-SHA256'

    $crlfManifestDir = Join-Path $root 'crlf-manifest'
    $crlfManifestZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-crlf-manifest.zip'
    New-Item -ItemType Directory -Force -Path $crlfManifestDir | Out-Null
    New-TestPackage -Directory $crlfManifestDir -ZipPath $crlfManifestZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    $crlfManifestPath = Join-Path $crlfManifestDir 'MANIFEST-SHA256.txt'
    $crlfManifestText = [IO.File]::ReadAllText($crlfManifestPath, $utf8).Replace("`n", "`r`n")
    [IO.File]::WriteAllBytes($crlfManifestPath, $utf8.GetBytes($crlfManifestText))
    if (Test-Path -LiteralPath $crlfManifestZip) { Remove-Item -LiteralPath $crlfManifestZip -Force }
    New-TestZip -Directory $crlfManifestDir -ZipPath $crlfManifestZip
    Assert-ValidatorFail (Invoke-Validator $crlfManifestZip) 'CRLF MANIFEST-SHA256' 'CRLF root Manifest'

    $sensitiveDir = Join-Path $root 'sensitive'
    $sensitiveZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-sensitive.zip'
    New-Item -ItemType Directory -Force -Path $sensitiveDir | Out-Null
    New-TestPackage -Directory $sensitiveDir -ZipPath $sensitiveZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$true
    Assert-ValidatorFail (Invoke-Validator $sensitiveZip) 'contains sensitive file or content' 'sensitive content'

    foreach ($case in @(
        @{ Name = 'json'; File = 'config.json'; Text = '{"token":"hardcoded-token-123456"}' },
        @{ Name = 'dockerfile'; File = 'Dockerfile'; Text = 'SECRET="hardcoded-token-123456"' },
        @{ Name = 'py'; File = 'settings.py'; Text = 'TOKEN = "hardcoded-token-123456"' },
        @{ Name = 'ts'; File = 'client.ts'; Text = 'const API_KEY = "hardcoded-token-123456";' },
        @{ Name = 'java'; File = 'Extension.java'; Text = 'String SECRET = "hardcoded-token-123456";' },
        @{ Name = 'vue'; File = 'Workspace.vue'; Text = 'const PASSWORD = "hardcoded-token-123456";' }
    )) {
        $caseDir = Join-Path $root ('sensitive-' + $case.Name)
        $caseZip = Join-Path $root ('FE-009-remote-ops-v0.7.0-r3-' + $case.Name + '.zip')
        New-Item -ItemType Directory -Force -Path $caseDir | Out-Null
        New-TestPackage -Directory $caseDir -ZipPath $caseZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
        [IO.File]::WriteAllText((Join-Path $caseDir $case.File), ($case.Text + "`n"), $utf8)
        Rebuild-TestZip -Directory $caseDir -ZipPath $caseZip
        Assert-ValidatorFail (Invoke-Validator $caseZip) 'contains sensitive file or content' "$($case.Name) sensitive content"
    }

    foreach ($case in @(
        @{ Name = 'prod-fake'; File = 'config.json'; Text = '{"token":"prod-fake-live-secret-987654"}' },
        @{ Name = 'contest-credential'; File = 'config.json'; Text = '{"password":"contestWinnerCredential2026"}' },
        @{ Name = 'none-production'; File = 'config.json'; Text = '{"token":"noneProductionToken987654"}' },
        @{ Name = 'jwt-unquoted'; File = '.env.example'; Text = 'ACCESS_TOKEN=eyJhbGciOiJIUzI1NiJ9.payload.signature' },
        @{ Name = 'env-dotted-identifier'; File = '.env'; Text = 'TOKEN=abcdefghijklmnop.qrstuvwxyzabcdef' },
        @{ Name = 'json-dotted-identifier'; File = 'config.json'; Text = '{"token":"abcdefghijklmnop.qrstuvwxyzabcdef"}' },
        @{ Name = 'quoted-code-dotted-identifier'; File = 'settings.py'; Text = 'TOKEN = "abcdefghijklmnop.qrstuvwxyzabcdef"' },
        @{ Name = 'quoted-open-paren'; File = 'settings.py'; Text = 'TOKEN = "abcdefghijklmnop("' },
        @{ Name = 'quoted-setting-prefix'; File = 'settings.py'; Text = 'TOKEN = "setting(abcdefghijklmnop"' },
        @{ Name = 'bare-setting-resolver-in-env'; File = '.env.example'; Text = 'SECRET=setting(abcdefghijklmnop_PROPERTY' },
        @{ Name = 'bare-setting-resolver-in-python'; File = 'settings.py'; Text = 'SECRET = setting(abcdefghijklmnop_PROPERTY' },
        @{ Name = 'password-bang'; File = 'Dockerfile'; Text = 'MYSQL_PASSWORD=ProdSecret123456789!' },
        @{ Name = 'test-production-quoted'; File = 'config.json'; Text = '{"secret":"test-production-live-secret-987654"}' },
        @{ Name = 'env-unquoted'; File = '.env.example'; Text = 'MYSQL_PASSWORD=ProdSecret123456789' },
        @{ Name = 'yaml-unquoted'; File = 'settings.yml'; Text = 'password: ProdSecret123456789' }
    )) {
        $caseDir = Join-Path $root ('bypass-' + $case.Name)
        $caseZip = Join-Path $root ('FE-009-remote-ops-v0.7.0-r3-bypass-' + $case.Name + '.zip')
        New-Item -ItemType Directory -Force -Path $caseDir | Out-Null
        New-TestPackage -Directory $caseDir -ZipPath $caseZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
        [IO.File]::WriteAllText((Join-Path $caseDir $case.File), ($case.Text + "`n"), $utf8)
        Rebuild-TestZip -Directory $caseDir -ZipPath $caseZip
        Assert-ValidatorFail (Invoke-Validator $caseZip) 'contains sensitive file or content' "validator bypass fixture $($case.Name)"
    }

    $jarDir = Join-Path $root 'bad-jar'
    $jarZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-bad-jar.zip'
    New-Item -ItemType Directory -Force -Path $jarDir | Out-Null
    New-TestPackage -Directory $jarDir -ZipPath $jarZip -SourceCommit $sourceCommit -JarSourceCommit ('0' * 40) -CorruptManifest:$false -IncludeSensitiveContent:$false
    Assert-ValidatorFail (Invoke-Validator $jarZip) 'JAR source commit binding is invalid' 'bad JAR source commit'

    $decodeDir = Join-Path $root 'decode-failure'
    $decodeZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r3-decode-failure.zip'
    New-Item -ItemType Directory -Force -Path $decodeDir | Out-Null
    New-TestPackage -Directory $decodeDir -ZipPath $decodeZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    [IO.File]::WriteAllBytes((Join-Path $decodeDir 'broken.py'), [byte[]](0xFF, 0xFE, 0x00, 0x01))
    Rebuild-TestZip -Directory $decodeDir -ZipPath $decodeZip
    Assert-ValidatorFail (Invoke-Validator $decodeZip) 'SENSITIVE_SCAN_DECODE_FAILED' 'non-UTF8 text'

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-009C validator r3 positive, root Manifest UTF-8 LF positive/negative, exact docs, wrong-version/duplicate/legacy-entry negatives, sensitive source extensions including multiline resolver references, UTF-8 decode and provenance gates'
}
finally {
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
