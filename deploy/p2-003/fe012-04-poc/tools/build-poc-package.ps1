[CmdletBinding()]
param(
    [string]$OutputDirectory = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$pocRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $pocRoot '..\..\..')).Path
$productionRelative = 'gateway\guacamole-extension\production'
$jarName = 'remote-ops-fe012-04-poc.jar'
# Earlier candidates are retained only as historical context; this builder
# emits the FE-012-04H v0.5.5-rc3 non-delivery candidate below.
$zipName = 'FE-012-04-POC-NON-DELIVERY-v0.5.5-rc3.zip'
$mavenDigest = 'sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4'
$pythonDigest = 'sha256:d09d15e60962ca365d1cd544a48773bac9d33f2fb1b00f2aa0deec78ade7dc31'
$mavenImage = "maven@$mavenDigest"
$pythonImage = "python@$pythonDigest"
$mavenImageRecord = "maven:3.9-eclipse-temurin-8@$mavenDigest"
$pythonImageRecord = "python:3.12-alpine@$pythonDigest"
$guacamoleImage = 'guacamole/guacamole:1.6.0@sha256:f344085e618bb05e22b964b0208dbd06d3468275bac70206f93805245e067b40'
$guacdImage = 'guacamole/guacd:1.6.0@sha256:8974eaa9ba32f713daf311e7cc8cd7e4cdfba1edea39eed75524e78ef4b08f4f'
$mysqlImage = 'mysql:8.0@sha256:7dcddc01f13bab2f15cde676d44d01f61fc9f99fe7785e86196dfc07d358ae2b'
$guacamoleExportTag = 'guacamole/guacamole:1.6.0'
$guacdExportTag = 'guacamole/guacd:1.6.0'
$mysqlExportTag = 'mysql:8.0'
$companionImageName = 'remote-ops-fe012-04-poc-companion:v0.5.5-rc3'
$lf = [string][char]10

if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $repoRoot 'artifacts\fe012-04-poc'
}
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$zipPath = Join-Path $OutputDirectory $zipName
$shaPath = "$zipPath.sha256"
$candidateToken = [guid]::NewGuid().ToString('N')
$candidateZipName = $zipName -replace '\.zip$', ".candidate-$candidateToken.zip"
$candidateZipPath = Join-Path $OutputDirectory $candidateZipName
$candidateShaPath = "$candidateZipPath.sha256"
$formalZipCreated = $false
$formalShaCreated = $false
$buildSucceeded = $false

function Fail([string]$Message) {
    throw $Message
}

function Assert-CleanTree {
    $status = @(& git -C $repoRoot status --porcelain --untracked-files=all)
    if ($LASTEXITCODE -ne 0) { Fail 'cannot inspect Git worktree' }
    if ($status.Count -ne 0) { Fail 'POC builder requires a clean Git worktree before building' }
}

function Get-SourceCommit {
    $commit = (& git -C $repoRoot rev-parse --verify 'HEAD^{commit}').Trim()
    if ($LASTEXITCODE -ne 0 -or $commit -notmatch '^[0-9a-fA-F]{40}$') {
        Fail 'cannot resolve a full source commit'
    }
    return $commit.ToLowerInvariant()
}

function New-FixedSourceArchive([string]$SourceCommit, [string]$ArchivePath) {
    $paths = @(
        'deploy/p2-003/fe012-04-poc',
        'gateway/app/poc',
        'gateway/tests/test_fe012_04_file_transfer_poc.py',
        'gateway/tests/test_fe012_04_companion.py',
        'gateway/guacamole-extension/production/pom.xml',
        'gateway/guacamole-extension/production/src/main',
        'gateway/guacamole-extension/production/src/test'
    )
    $gitArgs = @('archive', '--format=zip', "--output=$ArchivePath", $SourceCommit, '--') + $paths
    & git -C $repoRoot @gitArgs
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $ArchivePath -PathType Leaf)) {
        Fail 'could not create the fixed-commit source archive'
    }
}

function Invoke-Maven([string]$ProductionRoot, [bool]$PocProfile, [string]$SourceCommit) {
    & docker image inspect $mavenImage *> $null
    if ($LASTEXITCODE -ne 0) { Fail "fixed Maven image is unavailable: $mavenImage" }
    $mount = 'type=bind,source={0},target=/workspace' -f $ProductionRoot
    $dockerArgs = @(
        'run', '--rm', '--platform', 'linux/amd64',
        '--mount', $mount,
        '--mount', 'type=volume,source=fe012-04-poc-m2-cache,target=/root/.m2',
        '--workdir', '/workspace', $mavenImage, 'mvn', '-B'
    )
    if ($PocProfile) { $dockerArgs += '-Pfe012-04-poc' }
    $dockerArgs += "-Dremoteops.sourceCommit=$SourceCommit"
    $dockerArgs += '-DskipTests=false', 'clean', 'test', 'package'
    & docker @dockerArgs
    if ($LASTEXITCODE -ne 0) {
        if ($PocProfile) { Fail 'Docker Maven POC profile build failed' }
        Fail 'Docker Maven default build failed'
    }
}

function Assert-CompleteMavenTests([string]$ProductionRoot, [string]$ProfileLabel) {
    $reportRoot = Join-Path $ProductionRoot 'target\surefire-reports'
    $reports = @(Get-ChildItem -LiteralPath $reportRoot -Filter '*.txt' -File -ErrorAction SilentlyContinue)
    if ($reports.Count -eq 0) { Fail "${ProfileLabel} Maven Surefire reports are missing" }
    $total = 0
    foreach ($report in $reports) {
        $text = [IO.File]::ReadAllText($report.FullName)
        $match = [regex]::Match($text, 'Tests run: (\d+), Failures: (\d+), Errors: (\d+), Skipped: (\d+)')
        if ($match.Success) { $total += [int]$match.Groups[1].Value }
    }
    if ($total -lt 52) {
        Fail "${ProfileLabel} Maven test count $total is below complete-suite minimum 52"
    }
    foreach ($className in @(
        'ConnectionCatalogTest', 'CookieClaimsTest', 'JsonCodecTest',
        'Fe01204FileTransferPocTest', 'Fe01204JsonCodecTest',
        'Fe01204RuntimeSettingsTest', 'Fe01204TransferProtocolRegressionTest',
        'ProductionTunnelEventListenerTest', 'SessionRevocationMonitorTest',
        'SessionStatusSchedulerTest'
    )) {
        if (@($reports | Where-Object { $_.BaseName -like "*$className" }).Count -eq 0) {
            Fail "${ProfileLabel} Maven test class is missing from Surefire reports: $className"
        }
    }
    Write-Output "MAVEN_TESTS_${ProfileLabel.ToUpperInvariant()}=$total"
}

function Get-ImageId([string]$Image) {
    $id = (& docker image inspect '--format={{.Id}}' $Image).Trim()
    if ($LASTEXITCODE -ne 0 -or $id -notmatch '^sha256:[0-9a-fA-F]{64}$') {
        Fail "cannot resolve a content-addressed image ID: $Image"
    }
    return $id.ToLowerInvariant()
}

function Get-DockerArchiveConfigId([string]$ArchivePath, [string]$ExpectedTag) {
    if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) {
        Fail 'tar.exe is required to inspect the Docker archive'
    }
    $manifestJson = (& tar.exe -xOf $ArchivePath manifest.json) -join "`n"
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($manifestJson)) {
        Fail "Docker archive manifest cannot be read: $ArchivePath"
    }
    try { $records = ConvertFrom-Json -InputObject $manifestJson }
    catch { Fail "Docker archive manifest is invalid JSON: $ArchivePath" }
    $matching = @($records | Where-Object { @($_.RepoTags) -ccontains $ExpectedTag })
    if ($matching.Count -ne 1) { Fail "Docker archive tag is not unique: $ExpectedTag" }
    $configPath = [string]$matching[0].Config
    if ($configPath -match '^blobs/sha256/([0-9a-f]{64})$' -or
        $configPath -match '^([0-9a-f]{64})\.json$') {
        return "sha256:$($Matches[1])"
    }
    Fail "Docker archive config path is not content-addressed: $ExpectedTag"
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

function Get-ZipEntryNames([string]$ZipPath) {
    $archive = [IO.Compression.ZipFile]::OpenRead($ZipPath)
    try { return @($archive.Entries | ForEach-Object { $_.FullName }) }
    finally { $archive.Dispose() }
}

function Get-ZipEntryText([string]$ZipPath, [string]$EntryName) {
    $archive = [IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        $entry = $archive.GetEntry($EntryName)
        if ($null -eq $entry) { Fail "JAR entry is missing: $EntryName" }
        $stream = $entry.Open()
        try {
            $reader = New-Object IO.StreamReader($stream, (New-Object Text.UTF8Encoding($false, $true)))
            try { return $reader.ReadToEnd() }
            finally { $reader.Dispose() }
        }
        finally { $stream.Dispose() }
    }
    finally { $archive.Dispose() }
}

function Assert-PocJar([string]$JarPath, [string]$SourceCommit) {
    $names = Get-ZipEntryNames $JarPath
    foreach ($required in @(
        'META-INF/MANIFEST.MF',
        'guac-manifest.json',
        'org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.class',
        'org/apache/guacamole/remoteops/poc/Fe01204CompanionMonitor.class',
        'org/apache/guacamole/remoteops/poc/Fe01204JsonCodec.class',
        'org/apache/guacamole/remoteops/poc/Fe01204TransferDiagnostics.class',
        'org/apache/guacamole/remoteops/poc/Fe01204AuditStartFault.class',
        'org/apache/guacamole/remoteops/poc/Fe01204AuditStartFaultInjector.class',
        'org/apache/guacamole/remoteops/poc/Fe01204TransferSocket.class',
        'org/apache/guacamole/remoteops/poc/Fe01204TransferDirectoryGuard.class'
    )) {
        if ($names -notcontains $required) { Fail "POC JAR entry is missing: $required" }
    }
    $manifest = Get-ZipEntryText $JarPath 'META-INF/MANIFEST.MF'
    if ($manifest -notmatch "(?m)^RemoteOps-Source-Commit:\s*$SourceCommit\s*$") {
        Fail 'POC JAR source commit does not match the fixed source archive'
    }
    $guacManifest = Get-ZipEntryText $JarPath 'guac-manifest.json'
    if ($guacManifest -notmatch 'org\.apache\.guacamole\.remoteops\.poc\.Fe01204AuthenticationProvider') {
        Fail 'POC root guac-manifest does not register the POC provider'
    }
}

function Assert-DefaultJar([string]$JarPath, [string]$SourceCommit) {
    $names = Get-ZipEntryNames $JarPath
    if (@($names | Where-Object { $_ -like 'org/apache/guacamole/remoteops/poc/*' }).Count -ne 0) {
        Fail 'default production JAR contains FE012-04 POC classes'
    }
    if ($names -contains 'guac-manifest-fe012-04-poc.json') {
        Fail 'default production JAR contains the POC manifest resource'
    }
    if ($names -notcontains 'guac-manifest.json') { Fail 'default JAR root guac-manifest is missing' }
    $manifest = Get-ZipEntryText $JarPath 'META-INF/MANIFEST.MF'
    if ($manifest -notmatch "(?m)^RemoteOps-Source-Commit:\s*$SourceCommit\s*$") {
        Fail 'default JAR source commit does not match the fixed source archive'
    }
    $guacManifest = Get-ZipEntryText $JarPath 'guac-manifest.json'
    if ($guacManifest -match 'org\.apache\.guacamole\.remoteops\.poc') {
        Fail 'default root guac-manifest registers a POC provider'
    }
}

function Write-TextFile([string]$Path, [string]$Text) {
    $crlf = [string][char]13 + [string][char]10
    $Text = $Text.Replace($crlf, $lf).Replace([string][char]13, $lf)
    if ($Text.Length -eq 0 -or $Text[$Text.Length - 1] -ne [char]10) { $Text += $lf }
    $encoding = New-Object Text.UTF8Encoding($false)
    [IO.File]::WriteAllText($Path, $Text, $encoding)
}

function Copy-TextEntry([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { Fail "missing POC source: $Source" }
    New-Item -ItemType Directory -Path (Split-Path -Parent $Destination) -Force | Out-Null
    $encoding = New-Object Text.UTF8Encoding($false, $true)
    Write-TextFile $Destination ($encoding.GetString([IO.File]::ReadAllBytes($Source)))
}

function Copy-BinaryEntry([string]$Source, [string]$Destination) {
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) { Fail "missing POC binary: $Source" }
    New-Item -ItemType Directory -Path (Split-Path -Parent $Destination) -Force | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination -Force
}

function Get-OrdinalKey([string]$Value) {
    return (($Value.ToCharArray() | ForEach-Object { '{0:X4}' -f [int][char]$_ }) -join '')
}

function Sort-OrdinalItems([object[]]$Items) {
    $decorated = @(
        foreach ($item in $Items) {
            [pscustomobject]@{ Item = $item; SortKey = Get-OrdinalKey ([string]$item.Relative) }
        }
    )
    return @($decorated | Sort-Object -Property SortKey | ForEach-Object { $_.Item })
}

Assert-CleanTree
$sourceCommit = Get-SourceCommit
$buildScratch = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-poc-build-' + [guid]::NewGuid().ToString('N'))
$sourceArchive = Join-Path $buildScratch 'source.zip'
$sourceRoot = Join-Path $buildScratch 'source'
$stage = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-poc-package-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $buildScratch | Out-Null
New-Item -ItemType Directory -Path $stage | Out-Null

try {
    New-FixedSourceArchive $sourceCommit $sourceArchive
    Expand-Archive -LiteralPath $sourceArchive -DestinationPath $sourceRoot
    $productionRoot = Join-Path $sourceRoot $productionRelative
    $pocSourceRoot = Join-Path $sourceRoot 'deploy\p2-003\fe012-04-poc'

    Invoke-Maven $productionRoot $true $sourceCommit
    Assert-CompleteMavenTests $productionRoot 'poc'
    $pocJar = Join-Path $productionRoot 'target\remote-ops-guacamole-extension-0.1.0.jar'
    if (-not (Test-Path -LiteralPath $pocJar -PathType Leaf)) { Fail 'POC Maven JAR is missing' }
    Assert-PocJar $pocJar $sourceCommit
    $pocJarScratch = Join-Path $buildScratch $jarName
    Copy-BinaryEntry $pocJar $pocJarScratch

    Invoke-Maven $productionRoot $false $sourceCommit
    Assert-CompleteMavenTests $productionRoot 'default'
    $defaultJar = Join-Path $productionRoot 'target\remote-ops-guacamole-extension-0.1.0.jar'
    if (-not (Test-Path -LiteralPath $defaultJar -PathType Leaf)) { Fail 'default Maven JAR is missing' }
    Assert-DefaultJar $defaultJar $sourceCommit

    $packageFiles = @(
        '.env.example', 'README.md', 'EXACT-EVENT-BOUNDARY.md', 'COMPANY-POC-RUNBOOK.md',
        'COMPANY-AI-EXECUTION-PROMPT.md',
        'docker-compose.yml', 'companion/Dockerfile', 'schema/guacamole-auth-jdbc-mysql-1.6.0.sql',
        'scripts/common.sh', 'scripts/prepare.sh', 'scripts/arm-audit-fault.sh',
        'scripts/preflight.sh', 'scripts/deploy.sh', 'scripts/status.sh', 'scripts/rollback.sh',
        'scripts/cleanup.sh', 'scripts/cleanup-leases.sh', 'scripts/validate.sh',
        'scripts/assert-runtime-ingress.sh', 'scripts/smoke-runtime-assembly.sh', 'scripts/smoke-rest-tree.sh',
        'scripts/collect-evidence.sh', 'scripts/load-images.sh', 'scripts/guacamole-entrypoint.sh',
        'scripts/tomcat-tls-entrypoint.sh',
        'validator/fe012_04_validator.py', 'templates/POC-12-FIELDS.template.md',
        'tools/canonicalize_docker_archive.py', 'tools/verify_local_image.py',
        'tools/validate_compose_ports.py', 'tools/validate_runtime_ingress.py',
        'tools/validate_guacd_mounts.py', 'tools/validate-package-runtime.ps1',
        'tools/validate-pending-contract.ps1',
        'tools/validate-poc-package.ps1', 'tools/test_assembly_contract.py',
        'tools/test_entrypoint_secret.py', 'tools/test_runtime_ingress.py',
        'tools/test_guacd_mounts.py',
        'tools/build-poc-package.ps1'
    )
    foreach ($relative in $packageFiles) {
        Copy-TextEntry (Join-Path $pocSourceRoot ($relative -replace '/', '\')) `
            (Join-Path $stage ($relative -replace '/', '\'))
    }
    foreach ($relative in @(
        'gateway/app/poc/__init__.py',
        'gateway/app/poc/fe012_04_file_transfer.py',
        'gateway/app/poc/companion.py',
        'gateway/tests/test_fe012_04_file_transfer_poc.py',
        'gateway/tests/test_fe012_04_companion.py'
    )) {
        Copy-TextEntry (Join-Path $sourceRoot ($relative -replace '/', '\')) `
            (Join-Path $stage ('source/' + $relative -replace '/', '\'))
    }
    Copy-TextEntry (Join-Path $productionRoot 'pom.xml') `
        (Join-Path $stage 'source/gateway/guacamole-extension/production/pom.xml')
    foreach ($folder in @('src\main', 'src\test')) {
        foreach ($file in @(Get-ChildItem -LiteralPath (Join-Path $productionRoot $folder) -Recurse -File | Sort-Object FullName)) {
            $relative = 'source/gateway/guacamole-extension/production/' +
                $file.FullName.Substring($productionRoot.Length + 1).Replace('\', '/')
            Copy-TextEntry $file.FullName (Join-Path $stage ($relative -replace '/', '\'))
        }
    }

    Copy-BinaryEntry $pocJarScratch (Join-Path $stage ('runtime/extension/' + $jarName -replace '/', '\'))
    foreach ($directory in @('runtime/catalog', 'runtime/secrets', 'runtime/ca', 'runtime/audit', 'runtime/audit-fault', 'runtime/transfer', 'runtime/input')) {
        New-Item -ItemType Directory -Path (Join-Path $stage ($directory -replace '/', '\')) -Force | Out-Null
        Write-TextFile (Join-Path $stage ($directory + '/.keep' -replace '/', '\')) 'POC runtime material is created only after extraction.'
    }
    Write-TextFile (Join-Path $stage 'runtime/ca/README.txt') 'prepare.sh creates a temporary companion CA inside this extracted runtime root.'
    Write-TextFile (Join-Path $stage 'runtime/audit-fault/README.txt') 'arm-audit-fault.sh atomically creates a restricted ASCII generation marker for one POC-only audit START failure.'
    Write-TextFile (Join-Path $stage 'runtime/input/README.txt') 'Operator supplies controlled RDP host, username and password here before prepare.sh.'
    Write-TextFile (Join-Path $stage 'SOURCE-COMMIT.txt') $sourceCommit
    Write-TextFile (Join-Path $stage 'POC-STATUS.txt') "POC ONLY / NON-DELIVERY / SOURCE-COMMIT=$sourceCommit / COMPANY=PENDING"

    foreach ($fixedImage in @($mavenImage, $pythonImage, $guacamoleImage, $guacdImage, $mysqlImage)) {
        & docker image inspect $fixedImage *> $null
        if ($LASTEXITCODE -ne 0) { Fail "fixed image is unavailable: $fixedImage" }
        $platform = (& docker image inspect --format='{{.Os}}/{{.Architecture}}' $fixedImage).Trim()
        if ($LASTEXITCODE -ne 0 -or $platform -ne 'linux/amd64') {
            Fail "fixed image is not linux/amd64: $fixedImage"
        }
    }
    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        Fail 'Python is required to canonicalize the Docker archive'
    }
    # Build the exact source context twice without cache. BuildKit's ordinary
    # daemon output can preserve a nondeterministic COPY-layer timestamp even
    # when the image config Created field honors SOURCE_DATE_EPOCH. Exporting
    # with rewrite-timestamp=true fixes both the config and layer tar metadata.
    $companionRawOne = Join-Path $buildScratch 'companion-build-1.raw.tar'
    $companionRawTwo = Join-Path $buildScratch 'companion-build-2.raw.tar'
    $companionCanonicalOne = Join-Path $buildScratch 'companion-build-1.canonical.tar'
    $companionCanonicalTwo = Join-Path $buildScratch 'companion-build-2.canonical.tar'
    foreach ($buildOutput in @($companionRawOne, $companionRawTwo)) {
        $dockerBuild = @(
            'buildx', 'build', '--platform', 'linux/amd64', '--pull=false', '--no-cache',
            '--provenance=false', '--sbom=false',
            '--build-arg', 'SOURCE_DATE_EPOCH=315532800',
            '--build-arg', "PYTHON_BASE_IMAGE=$pythonImage",
            '--tag', $companionImageName,
            '--output', "type=docker,dest=$buildOutput,rewrite-timestamp=true",
            '--file', (Join-Path $stage 'companion\Dockerfile'), $stage
        )
        & docker @dockerBuild
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $buildOutput -PathType Leaf)) {
            Fail "fixed Python companion image build failed: $buildOutput"
        }
    }
    foreach ($pair in @(
        @($companionRawOne, $companionCanonicalOne),
        @($companionRawTwo, $companionCanonicalTwo)
    )) {
        & python (Join-Path $stage 'tools\canonicalize_docker_archive.py') $pair[0] $pair[1]
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $pair[1] -PathType Leaf)) {
            Fail "could not canonicalize companion build archive: $($pair[1])"
        }
    }
    $companionArchiveHashOne = (Get-FileHash -Algorithm SHA256 -LiteralPath $companionCanonicalOne).Hash.ToLowerInvariant()
    $companionArchiveHashTwo = (Get-FileHash -Algorithm SHA256 -LiteralPath $companionCanonicalTwo).Hash.ToLowerInvariant()
    if ($companionArchiveHashOne -cne $companionArchiveHashTwo) {
        Fail "no-cache companion build archives differ: $companionArchiveHashOne / $companionArchiveHashTwo"
    }
    & docker load --input $companionCanonicalOne *> $null
    if ($LASTEXITCODE -ne 0) { Fail 'first deterministic companion image load failed' }
    $companionImageIdOne = Get-ImageId $companionImageName
    & docker load --input $companionCanonicalTwo *> $null
    if ($LASTEXITCODE -ne 0) { Fail 'second deterministic companion image load failed' }
    $companionImageIdTwo = Get-ImageId $companionImageName
    if ($companionImageIdOne -cne $companionImageIdTwo) {
        Fail "no-cache companion image IDs differ: $companionImageIdOne / $companionImageIdTwo"
    }
    $companionImageId = $companionImageIdTwo
    $companionDigest = $companionImageId.Substring(7)
    $envPath = Join-Path $stage '.env.example'
    $envText = [IO.File]::ReadAllText($envPath, (New-Object Text.UTF8Encoding($false, $true)) )
    $envText = [regex]::Replace($envText,
        '(?m)^FE012_04_POC_COMPANION_IMAGE_DIGEST=sha256:[0-9a-f]{64}$',
        "FE012_04_POC_COMPANION_IMAGE_DIGEST=$companionImageId")
    Write-TextFile $envPath $envText

    $imageDirectory = Join-Path $stage 'images'
    New-Item -ItemType Directory -Path $imageDirectory -Force | Out-Null
    $rawImageTarOne = Join-Path $buildScratch 'runtime-images-1.raw.tar'
    $rawImageTarTwo = Join-Path $buildScratch 'runtime-images-2.raw.tar'
    $canonicalImageTarOne = Join-Path $buildScratch 'runtime-images-1.canonical.tar'
    $canonicalImageTarTwo = Join-Path $buildScratch 'runtime-images-2.canonical.tar'

    # docker save of repository@digest references can emit records with null
    # RepoTags. Such an archive contains the layers but cannot restore the
    # names used by Compose on a clean offline host. Bind each fixed digest to
    # its intended runtime tag, verify the tag still resolves to the exact
    # fixed image, and export the tags.
    foreach ($image in @(
        @($guacamoleImage, $guacamoleExportTag),
        @($guacdImage, $guacdExportTag),
        @($mysqlImage, $mysqlExportTag)
    )) {
        $expectedId = Get-ImageId $image[0]
        & docker image tag $image[0] $image[1]
        if ($LASTEXITCODE -ne 0) { Fail "could not bind fixed image to export tag: $($image[1])" }
        $taggedId = Get-ImageId $image[1]
        if ($taggedId -cne $expectedId) {
            Fail "export tag does not resolve to the fixed image: $($image[1])"
        }
    }
    if ((Get-ImageId $companionImageName) -cne $companionImageId) {
        Fail 'companion export tag does not resolve to the reproducible image'
    }
    $runtimeImageRefs = @(
        $guacamoleExportTag, $guacdExportTag, $mysqlExportTag,
        $companionImageName
    )
    foreach ($rawTar in @($rawImageTarOne, $rawImageTarTwo)) {
        & docker save --output $rawTar @runtimeImageRefs
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $rawTar -PathType Leaf)) {
            Fail "runtime image export failed: $rawTar"
        }
    }
    foreach ($pair in @(
        @($rawImageTarOne, $canonicalImageTarOne),
        @($rawImageTarTwo, $canonicalImageTarTwo)
    )) {
        & python (Join-Path $stage 'tools\canonicalize_docker_archive.py') $pair[0] $pair[1]
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $pair[1] -PathType Leaf)) {
            Fail "could not canonicalize runtime image archive: $($pair[1])"
        }
    }
    $canonicalHashOne = (Get-FileHash -Algorithm SHA256 -LiteralPath $canonicalImageTarOne).Hash.ToLowerInvariant()
    $canonicalHashTwo = (Get-FileHash -Algorithm SHA256 -LiteralPath $canonicalImageTarTwo).Hash.ToLowerInvariant()
    if ($canonicalHashOne -cne $canonicalHashTwo) {
        Fail "canonical runtime image archives differ: $canonicalHashOne / $canonicalHashTwo"
    }
    $guacamoleConfigId = Get-DockerArchiveConfigId $canonicalImageTarTwo $guacamoleExportTag
    $guacdConfigId = Get-DockerArchiveConfigId $canonicalImageTarTwo $guacdExportTag
    $mysqlConfigId = Get-DockerArchiveConfigId $canonicalImageTarTwo $mysqlExportTag
    $companionConfigId = Get-DockerArchiveConfigId $canonicalImageTarTwo $companionImageName
    $imageTar = Join-Path $imageDirectory 'remote-ops-fe012-04-poc-images.tar'
    Copy-BinaryEntry $canonicalImageTarTwo $imageTar
    $imageTarHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $imageTar).Hash.ToLowerInvariant()
    $imageManifest = @(
        'format=fe012-04-poc-image-manifest-v0.5.5-rc3',
        'archive-format=canonical-docker-save-v1',
        'runtime-image-count=4',
        'reproducibility=two-no-cache-companion-builds-and-two-canonical-staging-archives',
        "companion-repro-image-digest-1=$companionImageIdOne",
        "companion-repro-image-digest-2=$companionImageIdTwo",
        "companion-image=$companionImageName",
        "companion-image-digest=$companionImageId",
        "companion-image-id=$companionConfigId",
        "guacamole-image=$guacamoleImage",
        "guacamole-image-id=$guacamoleConfigId",
        "guacd-image=$guacdImage",
        "guacd-image-id=$guacdConfigId",
        "mysql-image=$mysqlImage",
        "mysql-image-id=$mysqlConfigId",
        "runtime-archive-file=remote-ops-fe012-04-poc-images.tar",
        "runtime-archive-sha256=$imageTarHash",
        "maven-image=$mavenImageRecord",
        "python-image=$pythonImageRecord"
    ) -join $lf
    Write-TextFile (Join-Path $imageDirectory 'IMAGE-MANIFEST.txt') ($imageManifest + $lf)

    $stageItems = Sort-OrdinalItems @(Get-ChildItem -LiteralPath $stage -Recurse -File | ForEach-Object {
        [pscustomobject]@{ File = $_; Relative = $_.FullName.Substring($stage.Length + 1).Replace('\', '/') }
    })
    $manifestLines = New-Object System.Collections.Generic.List[string]
    foreach ($item in $stageItems) {
        $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $item.File.FullName).Hash.ToLowerInvariant()
        $manifestLines.Add("$hash  $($item.Relative)")
    }
    Write-TextFile (Join-Path $stage 'MANIFEST-SHA256.txt') (($manifestLines -join $lf) + $lf)

    New-Item -ItemType Directory -Path $OutputDirectory -Force | Out-Null
    if ((Test-Path -LiteralPath $zipPath) -and -not $Force) { Fail "output exists: $zipPath" }
    if ((Test-Path -LiteralPath $shaPath) -and -not $Force) { Fail "output exists: $shaPath" }
    $archive = [IO.Compression.ZipFile]::Open($candidateZipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $fixedTime = [DateTimeOffset]::Parse('1980-01-01T00:00:00Z')
        $allItems = Sort-OrdinalItems @(
            $stageItems + [pscustomobject]@{
                File = Get-Item (Join-Path $stage 'MANIFEST-SHA256.txt')
                Relative = 'MANIFEST-SHA256.txt'
            }
        )
        foreach ($item in $allItems) {
            $entry = $archive.CreateEntry($item.Relative, [IO.Compression.CompressionLevel]::NoCompression)
            $entry.LastWriteTime = $fixedTime
            $entry.ExternalAttributes = 0
            $input = [IO.File]::OpenRead($item.File.FullName)
            $output = $entry.Open()
            try { $input.CopyTo($output) }
            finally { $output.Dispose(); $input.Dispose() }
        }
    }
    finally { $archive.Dispose() }
    $zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $candidateZipPath).Hash.ToLowerInvariant()
    Write-TextFile $candidateShaPath "$zipHash  $zipName"

    & powershell.exe -NoProfile -ExecutionPolicy Bypass -File `
        (Join-Path $sourceRoot 'deploy\p2-003\fe012-04-poc\tools\validate-poc-package.ps1') `
        -PackagePath $candidateZipPath
    if ($LASTEXITCODE -ne 0) { Fail 'actual ZIP validator rejected the generated POC package' }

    $finalCommit = Get-SourceCommit
    if ($finalCommit -ne $sourceCommit) { Fail 'HEAD changed during the fixed-commit package build' }
    Assert-CleanTree

    # Only after every package and source gate succeeds is the candidate
    # promoted to the formal package names. A failed runtime gate therefore
    # cannot leave a formal ZIP or SHA-256 sidecar behind.
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    if (Test-Path -LiteralPath $shaPath) { Remove-Item -LiteralPath $shaPath -Force }
    Move-Item -LiteralPath $candidateZipPath -Destination $zipPath
    $formalZipCreated = $true
    Move-Item -LiteralPath $candidateShaPath -Destination $shaPath
    $formalShaCreated = $true
    $zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
    $buildSucceeded = $true
    Write-Output "PACKAGE=$zipPath"
    Write-Output "ZIP_SHA256=$zipHash"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
    Write-Output "COMPANION_IMAGE_DIGEST=$companionImageId"
}
finally {
    if (-not $buildSucceeded) {
        if ($formalZipCreated -and (Test-Path -LiteralPath $zipPath)) {
            Remove-Item -LiteralPath $zipPath -Force
        }
        if ($formalShaCreated -and (Test-Path -LiteralPath $shaPath)) {
            Remove-Item -LiteralPath $shaPath -Force
        }
    }
    if (Test-Path -LiteralPath $candidateZipPath) {
        Remove-Item -LiteralPath $candidateZipPath -Force
    }
    if (Test-Path -LiteralPath $candidateShaPath) {
        Remove-Item -LiteralPath $candidateShaPath -Force
    }
    if (Test-Path -LiteralPath $buildScratch) { Remove-Item -LiteralPath $buildScratch -Recurse -Force }
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
