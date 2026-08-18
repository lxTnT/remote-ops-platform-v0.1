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
    $rows = @(Get-ChildItem -LiteralPath $Directory -Recurse -File | Where-Object { $_.FullName -ne $manifestPath } | ForEach-Object {
        $relative = $_.FullName.Substring($Directory.Length + 1).Replace('\', '/')
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant()
        "$hash  $relative"
    } | Sort-Object)
    if ($Corrupt) { $rows[0] = ('f' * 64) + $rows[0].Substring(64) }
    [IO.File]::WriteAllLines($manifestPath, $rows, $utf8)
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
    [IO.File]::WriteAllText((Join-Path $Directory 'P2-003-DELIVERY-README.md'), "# FE-009 controlled pilot delivery v0.7.0-r1`nReleaseFamily: FE-009`nPackage-Version: 0.7.0-r1`nRead docs/development/FE-009-runbook.md. FE-010 is not included.`n", $utf8)
    foreach ($path in @('docs/tasks/FE-009-task.md', 'docs/development/FE-009-runbook.md', 'docs/reports/FE-009-report.md', 'docs/adr/ADR-0058-resource.md', 'docs/adr/ADR-0060-expiry.md')) {
        $full = Join-Path $Directory $path
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $full) | Out-Null
        [IO.File]::WriteAllText($full, "FE-009 v0.7.0-r1`n", $utf8)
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
    Write-TestManifestSha -Directory $Directory -Corrupt:$CorruptManifest
    New-TestZip -Directory $Directory -ZipPath $ZipPath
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

New-Item -ItemType Directory -Force -Path $root | Out-Null
try {
    $sourceCommit = (git -C $repo rev-parse HEAD).Trim()
    $positiveDir = Join-Path $root 'positive'
    $positiveZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1.zip'
    New-Item -ItemType Directory -Force -Path $positiveDir | Out-Null
    New-TestPackage -Directory $positiveDir -ZipPath $positiveZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    $positive = Invoke-Validator -ZipPath $positiveZip
    if ($positive.ExitCode -ne 0 -or $positive.Output -notmatch 'RESULT: PASS') { throw 'validator positive fixture did not pass' }

    $renamedZip = Join-Path $root 'renamed-fe009-delivery.zip'
    Copy-Item -LiteralPath $positiveZip -Destination $renamedZip
    $renamed = Invoke-Validator -ZipPath $renamedZip
    if ($renamed.ExitCode -ne 0 -or $renamed.Output -notmatch 'RESULT: PASS') { throw 'renamed FE-009 package did not receive FE-009 validation' }

    $sourceTreeDir = Join-Path $root 'real-source-tree'
    $sourceTreeZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1-real-source-tree.zip'
    New-TestPackage -Directory $sourceTreeDir -ZipPath $sourceTreeZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    foreach ($sourceRoot in @('backend', 'frontend/src', 'gateway', 'tools')) {
        $sourcePath = Join-Path $repo $sourceRoot
        $destination = Join-Path $sourceTreeDir ('source-tree/' + $sourceRoot)
        New-Item -ItemType Directory -Force -Path $destination | Out-Null
        Copy-Item -LiteralPath $sourcePath -Destination (Split-Path -Parent $destination) -Recurse -Force
    }
    foreach ($docPattern in @('docs/tasks/FE-009-*.md', 'docs/development/FE-009-*.md', 'docs/reports/FE-009-*.md', 'docs/adr/ADR-0058-*.md', 'docs/adr/ADR-0060-*.md')) {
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
    foreach ($ignoredName in @('__pycache__', 'target', 'node_modules', 'dist')) {
        Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree') -Recurse -Directory -Force -ErrorAction SilentlyContinue |
            Where-Object Name -eq $ignoredName | ForEach-Object { Remove-Item -LiteralPath $_.FullName -Recurse -Force }
    }
    Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree/tools') -Filter 'test-*.ps1' -File -Force -ErrorAction SilentlyContinue | Remove-Item -Force
    $sourceTextExtensions = @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template', '.json', '.properties', '.xml', '.md', '.txt', '.sql', '.py', '.ts', '.tsx', '.js', '.jsx', '.java', '.vue', '.toml', '.ini', '.html', '.css')
    foreach ($sourceFile in @(Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree') -Recurse -File)) {
        if ($sourceFile.Extension -in $sourceTextExtensions -or $sourceFile.Name -like 'Dockerfile*' -or [string]::IsNullOrWhiteSpace($sourceFile.Extension)) {
            try {
                $sourceText = [IO.File]::ReadAllText($sourceFile.FullName)
                [IO.File]::WriteAllText($sourceFile.FullName, $sourceText.Replace("`r`n", "`n"), $utf8)
            } catch { }
        }
    }
    $sourceTreeFiles = @(Get-ChildItem -LiteralPath (Join-Path $sourceTreeDir 'source-tree') -Recurse -File)
    if ($sourceTreeFiles.Count -lt 226) { throw "real source tree regression fixture is too small: $($sourceTreeFiles.Count)" }
    foreach ($requiredSourceFile in @('source-tree/backend/tests/test_local_auth.py', 'source-tree/gateway/tests/test_worker.py', 'source-tree/frontend/src/components/AdminUsers.test.ts')) {
        if (-not (Test-Path -LiteralPath (Join-Path $sourceTreeDir $requiredSourceFile) -PathType Leaf)) { throw "real source tree fixture omitted required test file: $requiredSourceFile" }
    }
    Remove-Item -LiteralPath $sourceTreeZip -Force
    Write-TestManifestSha -Directory $sourceTreeDir -Corrupt:$false
    New-TestZip -Directory $sourceTreeDir -ZipPath $sourceTreeZip
    $sourceTreeResult = Invoke-Validator -ZipPath $sourceTreeZip
    if ($sourceTreeResult.ExitCode -ne 0 -or $sourceTreeResult.Output -notmatch 'RESULT: PASS') { throw 'real FE-009 source tree sensitive scan regression failed' }

    $manifestDir = Join-Path $root 'bad-manifest'
    $manifestZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1-bad-manifest.zip'
    New-Item -ItemType Directory -Force -Path $manifestDir | Out-Null
    New-TestPackage -Directory $manifestDir -ZipPath $manifestZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$true -IncludeSensitiveContent:$false
    $badManifest = Invoke-Validator -ZipPath $manifestZip
    if ($badManifest.ExitCode -eq 0 -or $badManifest.Output -notmatch 'MANIFEST-SHA256 validation failed') { throw 'validator bad MANIFEST-SHA256 fixture was accepted' }

    $sensitiveDir = Join-Path $root 'sensitive'
    $sensitiveZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1-sensitive.zip'
    New-Item -ItemType Directory -Force -Path $sensitiveDir | Out-Null
    New-TestPackage -Directory $sensitiveDir -ZipPath $sensitiveZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$true
    $sensitive = Invoke-Validator -ZipPath $sensitiveZip
    if ($sensitive.ExitCode -eq 0 -or $sensitive.Output -notmatch 'contains sensitive file or content') { throw 'validator sensitive fixture was accepted' }

    foreach ($case in @(
        @{ Name = 'json'; File = 'config.json'; Text = '{"token":"hardcoded-token-123456"}' },
        @{ Name = 'dockerfile'; File = 'Dockerfile'; Text = 'SECRET="hardcoded-token-123456"' },
        @{ Name = 'py'; File = 'settings.py'; Text = 'TOKEN = "hardcoded-token-123456"' },
        @{ Name = 'ts'; File = 'client.ts'; Text = 'const API_KEY = "hardcoded-token-123456";' },
        @{ Name = 'java'; File = 'Extension.java'; Text = 'String SECRET = "hardcoded-token-123456";' },
        @{ Name = 'vue'; File = 'Workspace.vue'; Text = 'const PASSWORD = "hardcoded-token-123456";' }
    )) {
        $caseDir = Join-Path $root ('sensitive-' + $case.Name)
        $caseZip = Join-Path $root ('FE-009-remote-ops-v0.7.0-r1-' + $case.Name + '.zip')
        New-Item -ItemType Directory -Force -Path $caseDir | Out-Null
        New-TestPackage -Directory $caseDir -ZipPath $caseZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
        [IO.File]::WriteAllText((Join-Path $caseDir $case.File), ($case.Text + "`n"), $utf8)
        Remove-Item -LiteralPath $caseZip -Force
        Write-TestManifestSha -Directory $caseDir -Corrupt:$false
        New-TestZip -Directory $caseDir -ZipPath $caseZip
        $caseResult = Invoke-Validator -ZipPath $caseZip
        if ($caseResult.ExitCode -eq 0 -or $caseResult.Output -notmatch 'contains sensitive file or content') { throw "validator $($case.Name) sensitive fixture was accepted" }
    }

    foreach ($case in @(
        @{ Name = 'prod-fake'; File = 'config.json'; Text = '{"token":"prod-fake-live-secret-987654"}' },
        @{ Name = 'contest-credential'; File = 'config.json'; Text = '{"password":"contestWinnerCredential2026"}' },
        @{ Name = 'none-production'; File = 'config.json'; Text = '{"token":"noneProductionToken987654"}' },
        @{ Name = 'jwt-unquoted'; File = '.env.example'; Text = 'ACCESS_TOKEN=eyJhbGciOiJIUzI1NiJ9.payload.signature' },
        @{ Name = 'env-dotted-identifier'; File = '.env'; Text = 'TOKEN=abcdefghijklmnop.qrstuvwxyzabcdef' },
        @{ Name = 'json-dotted-identifier'; File = 'config.json'; Text = '{"token":"abcdefghijklmnop.qrstuvwxyzabcdef"}' },
        @{ Name = 'quoted-code-dotted-identifier'; File = 'settings.py'; Text = 'TOKEN = "abcdefghijklmnop.qrstuvwxyzabcdef"' },
        @{ Name = 'password-bang'; File = 'Dockerfile'; Text = 'MYSQL_PASSWORD=ProdSecret123456789!' },
        @{ Name = 'test-production-quoted'; File = 'config.json'; Text = '{"secret":"test-production-live-secret-987654"}' },
        @{ Name = 'env-unquoted'; File = '.env.example'; Text = 'MYSQL_PASSWORD=ProdSecret123456789' },
        @{ Name = 'yaml-unquoted'; File = 'settings.yml'; Text = 'password: ProdSecret123456789' }
    )) {
        $caseDir = Join-Path $root ('bypass-' + $case.Name)
        $caseZip = Join-Path $root ('FE-009-remote-ops-v0.7.0-r1-bypass-' + $case.Name + '.zip')
        New-Item -ItemType Directory -Force -Path $caseDir | Out-Null
        New-TestPackage -Directory $caseDir -ZipPath $caseZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
        [IO.File]::WriteAllText((Join-Path $caseDir $case.File), ($case.Text + "`n"), $utf8)
        Remove-Item -LiteralPath $caseZip -Force
        Write-TestManifestSha -Directory $caseDir -Corrupt:$false
        New-TestZip -Directory $caseDir -ZipPath $caseZip
        $caseResult = Invoke-Validator -ZipPath $caseZip
        if ($caseResult.ExitCode -eq 0 -or $caseResult.Output -notmatch 'contains sensitive file or content') { throw "validator bypass fixture $($case.Name) was accepted" }
    }

    $jarDir = Join-Path $root 'bad-jar'
    $jarZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1-bad-jar.zip'
    New-Item -ItemType Directory -Force -Path $jarDir | Out-Null
    New-TestPackage -Directory $jarDir -ZipPath $jarZip -SourceCommit $sourceCommit -JarSourceCommit ('0' * 40) -CorruptManifest:$false -IncludeSensitiveContent:$false
    $badJar = Invoke-Validator -ZipPath $jarZip
    if ($badJar.ExitCode -eq 0 -or $badJar.Output -notmatch 'JAR source commit binding is invalid') { throw 'validator bad JAR fixture was accepted' }

    $decodeDir = Join-Path $root 'decode-failure'
    $decodeZip = Join-Path $root 'FE-009-remote-ops-v0.7.0-r1-decode-failure.zip'
    New-Item -ItemType Directory -Force -Path $decodeDir | Out-Null
    New-TestPackage -Directory $decodeDir -ZipPath $decodeZip -SourceCommit $sourceCommit -JarSourceCommit $sourceCommit -CorruptManifest:$false -IncludeSensitiveContent:$false
    [IO.File]::WriteAllBytes((Join-Path $decodeDir 'broken.py'), [byte[]](0xFF, 0xFE, 0x00, 0x01))
    Remove-Item -LiteralPath $decodeZip -Force
    Write-TestManifestSha -Directory $decodeDir -Corrupt:$false
    New-TestZip -Directory $decodeDir -ZipPath $decodeZip
    $decode = Invoke-Validator -ZipPath $decodeZip
    if ($decode.ExitCode -eq 0 -or $decode.Output -notmatch 'SENSITIVE_SCAN_DECODE_FAILED') { throw 'validator non-UTF8 text fixture was accepted' }

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-009 validator positive, rename, sensitive source extensions, UTF-8 decode and provenance negative gates'
}
finally {
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
