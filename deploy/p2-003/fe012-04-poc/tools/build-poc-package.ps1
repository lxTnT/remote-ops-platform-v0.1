[CmdletBinding()]
param(
    [string]$OutputDirectory = '',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$pocRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
$repoRoot = (Resolve-Path -LiteralPath (Join-Path $pocRoot '..\..\..')).Path
$productionRoot = Join-Path $repoRoot 'gateway\guacamole-extension\production'
$jarName = 'remote-ops-fe012-04-poc.jar'
$zipName = 'FE-012-04-POC-NON-DELIVERY-v0.2.0.zip'
$lf = [string][char]10

if ([string]::IsNullOrWhiteSpace($OutputDirectory)) {
    $OutputDirectory = Join-Path $repoRoot 'artifacts\fe012-04-poc'
}
$OutputDirectory = [IO.Path]::GetFullPath($OutputDirectory)
$zipPath = Join-Path $OutputDirectory $zipName
$shaPath = "$zipPath.sha256"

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

function Invoke-Maven([bool]$PocProfile, [string]$SourceCommit) {
    $mvn = Get-Command mvn.exe -ErrorAction SilentlyContinue
    $goals = @()
    if ($PocProfile) { $goals += '-Pfe012-04-poc' }
    $goals += "-Dremoteops.sourceCommit=$SourceCommit"
    $goals += '-DskipTests=false'
    $goals += 'clean'
    $goals += 'package'
    if ($null -ne $mvn) {
        Push-Location $productionRoot
        try {
            & mvn @goals
            if ($LASTEXITCODE -ne 0) { Fail 'Maven build failed' }
        }
        finally { Pop-Location }
        return
    }
    $docker = Get-Command docker.exe -ErrorAction SilentlyContinue
    if ($null -eq $docker) { Fail 'Maven and Docker are unavailable for the POC build' }
    $mount = '{0}:/workspace' -f $productionRoot
    $mavenCache = 'fe012-04-poc-m2-cache:/root/.m2'
    $dockerArgs = @('run', '--rm', '-v', $mavenCache, '-v', $mount, '-w', '/workspace', 'maven:3.9-eclipse-temurin-8', 'mvn')
    $dockerArgs += $goals
    & docker @dockerArgs
    if ($LASTEXITCODE -ne 0) { Fail 'Docker Maven build failed' }
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem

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

function Get-ZipEntryNames([string]$ZipPath) {
    $archive = [IO.Compression.ZipFile]::OpenRead($ZipPath)
    try { return @($archive.Entries | ForEach-Object { $_.FullName }) }
    finally { $archive.Dispose() }
}

function Assert-PocJar([string]$JarPath, [string]$SourceCommit) {
    $names = Get-ZipEntryNames $JarPath
    foreach ($required in @(
        'META-INF/MANIFEST.MF',
        'guac-manifest.json',
        'org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.class',
        'org/apache/guacamole/remoteops/poc/Fe01204JsonCodec.class',
        'org/apache/guacamole/remoteops/poc/Fe01204TransferSocket.class',
        'org/apache/guacamole/remoteops/poc/Fe01204TransferDirectoryGuard.class'
    )) {
        if ($names -notcontains $required) { Fail "POC JAR entry is missing: $required" }
    }
    $manifest = Get-ZipEntryText $JarPath 'META-INF/MANIFEST.MF'
    if ($manifest -notmatch "(?m)^RemoteOps-Source-Commit:\s*$SourceCommit\s*$") {
        Fail 'POC JAR source commit does not match the package source'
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
        Fail 'default JAR source commit does not match the package source'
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
$stage = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-poc-package-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $buildScratch | Out-Null
New-Item -ItemType Directory -Path $stage | Out-Null

try {
    Invoke-Maven $true $sourceCommit
    $pocJar = Join-Path $productionRoot 'target\remote-ops-guacamole-extension-0.1.0.jar'
    if (-not (Test-Path -LiteralPath $pocJar -PathType Leaf)) { Fail 'POC Maven JAR is missing' }
    Assert-PocJar $pocJar $sourceCommit
    $pocJarScratch = Join-Path $buildScratch $jarName
    Copy-BinaryEntry $pocJar $pocJarScratch

    Invoke-Maven $false $sourceCommit
    $defaultJar = Join-Path $productionRoot 'target\remote-ops-guacamole-extension-0.1.0.jar'
    if (-not (Test-Path -LiteralPath $defaultJar -PathType Leaf)) { Fail 'default Maven JAR is missing' }
    Assert-DefaultJar $defaultJar $sourceCommit

    $packageFiles = @(
        '.env.example', 'README.md', 'EXACT-EVENT-BOUNDARY.md', 'COMPANY-POC-RUNBOOK.md',
        'docker-compose.yml', 'companion/Dockerfile', 'scripts/common.sh', 'scripts/prepare.sh',
        'scripts/preflight.sh', 'scripts/deploy.sh', 'scripts/status.sh', 'scripts/rollback.sh',
        'scripts/cleanup.sh', 'scripts/validate.sh', 'scripts/collect-evidence.sh',
        'scripts/guacamole-entrypoint.sh', 'validator/fe012_04_validator.py',
        'templates/POC-12-FIELDS.template.md', 'tools/validate-poc-package.ps1',
        'tools/build-poc-package.ps1'
    )
    foreach ($relative in $packageFiles) {
        Copy-TextEntry (Join-Path $pocRoot ($relative -replace '/', '\')) (Join-Path $stage ($relative -replace '/', '\'))
    }
    foreach ($relative in @(
        'gateway/app/poc/__init__.py',
        'gateway/app/poc/fe012_04_file_transfer.py',
        'gateway/app/poc/companion.py',
        'gateway/tests/test_fe012_04_file_transfer_poc.py',
        'gateway/tests/test_fe012_04_companion.py'
    )) {
        Copy-TextEntry (Join-Path $repoRoot ($relative -replace '/', '\')) (Join-Path $stage ('source/' + $relative -replace '/', '\'))
    }
    Copy-TextEntry (Join-Path $productionRoot 'pom.xml') (Join-Path $stage 'source/gateway/guacamole-extension/production/pom.xml')
    foreach ($folder in @('src\main\java\org\apache\guacamole\remoteops\poc', 'src\test\java\org\apache\guacamole\remoteops\poc')) {
        foreach ($file in @(Get-ChildItem -LiteralPath (Join-Path $productionRoot $folder) -File | Sort-Object FullName)) {
            $relative = 'source/gateway/guacamole-extension/production/' + $file.FullName.Substring($productionRoot.Length + 1).Replace('\', '/')
            Copy-TextEntry $file.FullName (Join-Path $stage ($relative -replace '/', '\'))
        }
    }
    foreach ($relative in @(
        'src/main/java/org/apache/guacamole/remoteops/ConnectionCatalog.java',
        'src/main/java/org/apache/guacamole/remoteops/CookieClaims.java',
        'src/main/resources/guac-manifest-fe012-04-poc.json'
    )) {
        Copy-TextEntry (Join-Path $productionRoot ($relative -replace '/', '\')) (Join-Path $stage (('source/gateway/guacamole-extension/production/' + $relative) -replace '/', '\'))
    }

    Copy-BinaryEntry $pocJarScratch (Join-Path $stage ('runtime/extension/' + $jarName -replace '/', '\'))
    foreach ($directory in @('runtime/catalog', 'runtime/secrets', 'runtime/ca', 'runtime/audit', 'runtime/transfer')) {
        New-Item -ItemType Directory -Path (Join-Path $stage ($directory -replace '/', '\')) -Force | Out-Null
    }
    Write-TextFile (Join-Path $stage 'runtime/catalog/connection-catalog.properties') ('connection.poc-connection.protocol=rdp' + $lf + 'connection.poc-connection.parameter.hostname=synthetic.invalid' + $lf + 'connection.poc-connection.parameter.username=synthetic-poc-user' + $lf)
    Write-TextFile (Join-Path $stage 'runtime/secrets/mysql_password') 'POC-FIXTURE-MYSQL-PASSWORD'
    Write-TextFile (Join-Path $stage 'runtime/secrets/mysql_root_password') 'POC-FIXTURE-MYSQL-ROOT-PASSWORD'
    Write-TextFile (Join-Path $stage 'runtime/secrets/poc_redeem_secret') 'POC-FIXTURE-REDEEM-SECRET'
    Write-TextFile (Join-Path $stage 'runtime/ca/README.txt') 'prepare.sh creates a temporary companion CA inside this runtime root.'
    Write-TextFile (Join-Path $stage 'runtime/audit/.keep') 'POC audit output is created by prepare.sh.'
    Write-TextFile (Join-Path $stage 'runtime/transfer/.keep') 'Opaque lease directories are pre-created by prepare.sh or companion redeem.'
    Write-TextFile (Join-Path $stage 'SOURCE-COMMIT.txt') $sourceCommit
    Write-TextFile (Join-Path $stage 'POC-STATUS.txt') "POC ONLY / NON-DELIVERY / SOURCE-COMMIT=$sourceCommit"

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
    if (Test-Path -LiteralPath $zipPath) { Remove-Item -LiteralPath $zipPath -Force }
    $archive = [IO.Compression.ZipFile]::Open($zipPath, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $fixedTime = [DateTimeOffset]::Parse('1980-01-01T00:00:00Z')
        $allItems = Sort-OrdinalItems @($stageItems + [pscustomobject]@{ File = Get-Item (Join-Path $stage 'MANIFEST-SHA256.txt'); Relative = 'MANIFEST-SHA256.txt' })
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
    $zipHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $zipPath).Hash.ToLowerInvariant()
    Write-TextFile $shaPath "$zipHash  $zipName"
    & (Join-Path $PSScriptRoot 'validate-poc-package.ps1') -PackagePath $zipPath
    Write-Output "PACKAGE=$zipPath"
    Write-Output "ZIP_SHA256=$zipHash"
    Write-Output "SOURCE_COMMIT=$sourceCommit"
}
finally {
    if (Test-Path -LiteralPath $buildScratch) { Remove-Item -LiteralPath $buildScratch -Recurse -Force }
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
