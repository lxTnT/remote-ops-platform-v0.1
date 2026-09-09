[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $repo 'tools/build-fe009-production-jar.ps1'
$validator = Join-Path $repo 'tools/validate-fe009-production-jar.ps1'
$production = Join-Path $repo 'gateway/guacamole-extension/production'
$builderText = [IO.File]::ReadAllText($builder)
$validatorText = [IO.File]::ReadAllText($validator)
if ($builderText -notmatch '--network none' -or $builderText -notmatch 'mvn -o -B') {
    throw 'production JAR builder must disable container networking and force Maven offline mode'
}
if ($builderText -notmatch [regex]::Escape('maven:remote-ops-offline-b595d844') -or
    $builderText -notmatch [regex]::Escape('sha256:9f6afe3614000e4d676585f3e64d26235788709a34d1189e086a5c5abcf8da09') -or
    $builderText -notmatch 'Offline-imported Docker Maven image ID could not be verified') {
    throw 'production JAR builder lacks the fixed offline-imported Maven image identity contract'
}
if ($validatorText -notmatch 'DirectorySeparatorChar' -or
    $validatorText -match [regex]::Escape("`$targetRoot + '\*'")) {
    throw 'production JAR validator must use a cross-platform target path boundary'
}
$ps51 = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
$trackedPath = Join-Path $production 'pom.xml'
$untrackedPath = Join-Path $production '.fe009-build-contract-test.java'

function Invoke-BuilderFailure {
    $old = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try { $output = & $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder 2>&1 | Out-String }
    finally { $ErrorActionPreference = $old }
    if ($LASTEXITCODE -eq 0) { throw 'production JAR builder accepted a dirty worktree' }
    return $output
}

$trackedBytes = [IO.File]::ReadAllBytes($trackedPath)
try {
    [IO.File]::WriteAllBytes($trackedPath, $trackedBytes + [byte[]](13, 10))
    $trackedOutput = Invoke-BuilderFailure
    if ($trackedOutput -notmatch 'Frozen worktree must be clean') { throw 'tracked production-source negative gate was not reported' }
}
finally {
    [IO.File]::WriteAllBytes($trackedPath, $trackedBytes)
}

try {
    [IO.File]::WriteAllText($untrackedPath, 'class DirtyBuildContract {}', [Text.Encoding]::ASCII)
    $untrackedOutput = Invoke-BuilderFailure
    if ($untrackedOutput -notmatch 'Frozen worktree must be clean') { throw 'untracked production-source negative gate was not reported' }
}
finally {
    if (Test-Path -LiteralPath $untrackedPath) { Remove-Item -LiteralPath $untrackedPath -Force }
}

function New-JarFixture([string]$Path, [string]$SourceCommit, [string[]]$ExtraEntries, [string[]]$OmitEntries) {
    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::Open($Path, [IO.Compression.ZipArchiveMode]::Create)
    try {
        $entries = @(
            'META-INF/MANIFEST.MF',
            'guac-manifest.json',
            'org/apache/guacamole/remoteops/ProductionAuthenticationProvider.class',
            'org/apache/guacamole/remoteops/ProductionTunnelEventListener.class',
            'org/apache/guacamole/remoteops/LeaseTransferStatusMonitor.class',
            'org/apache/guacamole/remoteops/LeaseTransferRegistry.class',
            'org/apache/guacamole/remoteops/LeaseTransferPathResolver.class',
            'org/apache/guacamole/remoteops/LeaseTransferProtocol.class',
            'org/apache/guacamole/remoteops/LeaseTransferInterpreter.class'
        ) + @($ExtraEntries)
        foreach ($entryName in $entries) {
            if (@($OmitEntries) -contains $entryName) { continue }
            $entry = $archive.CreateEntry($entryName)
            $stream = $entry.Open()
            try {
                if ($entryName -eq 'META-INF/MANIFEST.MF') {
                    $bytes = [Text.Encoding]::ASCII.GetBytes("Manifest-Version: 1.0`r`nRemoteOps-Source-Commit: $SourceCommit`r`n`r`n")
                }
                elseif ($entryName -eq 'guac-manifest.json') {
                    $bytes = [Text.Encoding]::UTF8.GetBytes('{"authProviders":["org.apache.guacamole.remoteops.ProductionAuthenticationProvider"],"listeners":["org.apache.guacamole.remoteops.ProductionTunnelEventListener"]}')
                }
                else {
                    $bytes = [byte[]](0)
                }
                $stream.Write($bytes, 0, $bytes.Length)
            }
            finally { $stream.Dispose() }
        }
    }
    finally { $archive.Dispose() }
}

$fixtureRoot = Join-Path ([IO.Path]::GetTempPath()) ('remoteops-fe009-validator-' + [guid]::NewGuid().ToString('N'))
$fixtureTarget = Join-Path $fixtureRoot 'target'
$fixtureReports = Join-Path $fixtureTarget 'surefire-reports'
$fixtureJar = Join-Path $fixtureTarget 'fixture.jar'
$fixtureSource = '0123456789abcdef0123456789abcdef01234567'
New-Item -ItemType Directory -Path $fixtureReports -Force | Out-Null
[IO.File]::WriteAllText(
    (Join-Path $fixtureReports 'TEST-fixture.xml'),
    '<testsuite tests="125" failures="0" errors="0" skipped="0" />',
    [Text.Encoding]::UTF8
)
try {
    New-JarFixture -Path $fixtureJar -SourceCommit $fixtureSource -ExtraEntries @() -OmitEntries @()
    function Invoke-ValidatorFixture([string]$ExpectedSource) {
        $old = $ErrorActionPreference
        $ErrorActionPreference = 'Continue'
        try {
            $output = & $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $validator `
                -JarPath $fixtureJar -SourceCommit $ExpectedSource -ProductionRoot $fixtureRoot 2>&1 | Out-String
            $exitCode = $LASTEXITCODE
        }
        finally { $ErrorActionPreference = $old }
        return [pscustomobject]@{ ExitCode = $exitCode; Output = $output }
    }

    $validResult = Invoke-ValidatorFixture $fixtureSource
    if ($validResult.ExitCode -ne 0 -or $validResult.Output -notmatch 'RESULT: PASS') {
        throw 'production JAR validator rejected the valid fixture'
    }

    function Invoke-ValidatorFixtureFailure([string]$Expected, [string]$Source, [string[]]$Extra) {
        Remove-Item -LiteralPath $fixtureJar -Force -ErrorAction SilentlyContinue
        New-JarFixture -Path $fixtureJar -SourceCommit $Source -ExtraEntries $Extra -OmitEntries @()
        $result = Invoke-ValidatorFixture $fixtureSource
        $outputCompact = ([string]$result.Output) -replace '\s', ''
        $expectedCompact = ([string]$Expected) -replace '\s', ''
        if ($result.ExitCode -eq 0 -or $outputCompact -notmatch [regex]::Escape($expectedCompact)) {
            throw "production JAR validator missed negative fixture: $Expected"
        }
    }

    Invoke-ValidatorFixtureFailure 'Manifest RemoteOps-Source-Commit does not match frozen HEAD' `
        'fedcba9876543210fedcba9876543210fedcba98' @()
    Remove-Item -LiteralPath $fixtureJar -Force
    New-JarFixture -Path $fixtureJar -SourceCommit $fixtureSource -ExtraEntries @() `
        -OmitEntries @('org/apache/guacamole/remoteops/LeaseTransferProtocol.class')
    $missingResult = Invoke-ValidatorFixture $fixtureSource
    if ($missingResult.ExitCode -eq 0 -or $missingResult.Output -notmatch 'required production class is missing') {
        throw 'production JAR validator missed missing-class negative fixture'
    }
    Invoke-ValidatorFixtureFailure 'POC-only entry is present' `
        $fixtureSource @('org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.class')
    Write-Output 'CHECK: production JAR validator accepts valid content and rejects wrong source/POC content'
}
finally {
    if (Test-Path -LiteralPath $fixtureRoot) {
        Remove-Item -LiteralPath $fixtureRoot -Recurse -Force
    }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: production JAR builder rejects tracked and untracked dirty worktrees'
