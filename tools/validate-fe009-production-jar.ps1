[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$JarPath,

    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[0-9a-f]{40}$')]
    [string]$SourceCommit,

    [Parameter(Mandatory = $true)]
    [string]$ProductionRoot
)

$ErrorActionPreference = 'Stop'
$minimumSurefireTests = 125

function Fail([string]$Message) {
    throw "PRODUCTION_JAR_INVALID: $Message"
}

if (-not (Test-Path -LiteralPath $JarPath -PathType Leaf)) {
    Fail 'JAR does not exist'
}
$resolvedProductionRoot = (Resolve-Path -LiteralPath $ProductionRoot).Path
$resolvedJarPath = (Resolve-Path -LiteralPath $JarPath).Path
$targetRoot = (Resolve-Path -LiteralPath (Join-Path $resolvedProductionRoot 'target')).Path
$targetPrefix = $targetRoot.TrimEnd(
    [IO.Path]::DirectorySeparatorChar,
    [IO.Path]::AltDirectorySeparatorChar
) + [IO.Path]::DirectorySeparatorChar
$pathComparison = if ($env:OS -eq 'Windows_NT') {
    [StringComparison]::OrdinalIgnoreCase
}
else {
    [StringComparison]::Ordinal
}
if (-not $resolvedJarPath.StartsWith($targetPrefix, $pathComparison)) {
    Fail 'JAR must be produced below the current production target directory'
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$archive = $null
try {
    $archive = [IO.Compression.ZipFile]::OpenRead($resolvedJarPath)
    $names = @($archive.Entries | ForEach-Object { $_.FullName })

    $manifestEntries = @($archive.Entries | Where-Object { $_.FullName -ieq 'META-INF/MANIFEST.MF' })
    if ($manifestEntries.Count -ne 1) {
        Fail 'JAR must contain exactly one META-INF/MANIFEST.MF'
    }
    $manifestBytes = New-Object Collections.Generic.List[byte]
    $manifestStream = $manifestEntries[0].Open()
    try {
        $buffer = New-Object byte[] 4096
        do {
            $read = $manifestStream.Read($buffer, 0, $buffer.Length)
            for ($index = 0; $index -lt $read; $index++) {
                $manifestBytes.Add($buffer[$index])
            }
        } while ($read -gt 0)
    }
    finally {
        $manifestStream.Dispose()
    }
    try {
        $strictUtf8 = New-Object Text.UTF8Encoding($false, $true)
        $manifest = $strictUtf8.GetString($manifestBytes.ToArray())
    }
    catch {
        Fail 'Manifest is not strict UTF-8'
    }
    $sourceMatches = [regex]::Matches(
        $manifest,
        '(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$'
    )
    if ($sourceMatches.Count -ne 1 -or $sourceMatches[0].Groups[1].Value -cne $SourceCommit) {
        Fail 'Manifest RemoteOps-Source-Commit does not match frozen HEAD'
    }

    $manifestJsonEntries = @($archive.Entries | Where-Object { $_.FullName -ieq 'guac-manifest.json' })
    if ($manifestJsonEntries.Count -ne 1) {
        Fail 'production guac-manifest.json is missing or duplicated'
    }
    $manifestReader = New-Object IO.StreamReader(
        $manifestJsonEntries[0].Open(),
        (New-Object Text.UTF8Encoding($false, $true))
    )
    try { $guacManifest = $manifestReader.ReadToEnd() }
    finally { $manifestReader.Dispose() }
    foreach ($requiredText in @(
            'org.apache.guacamole.remoteops.ProductionAuthenticationProvider',
            'org.apache.guacamole.remoteops.ProductionTunnelEventListener'
        )) {
        if ($guacManifest.IndexOf($requiredText, [StringComparison]::Ordinal) -lt 0) {
            Fail "production manifest is missing $requiredText"
        }
    }
    if ($guacManifest -match '(?i)remoteops\.poc|fe012-04-poc|synthetic|companion') {
        Fail 'production manifest contains POC-only content'
    }

    $requiredClasses = @(
        'org/apache/guacamole/remoteops/ProductionAuthenticationProvider.class',
        'org/apache/guacamole/remoteops/ProductionTunnelEventListener.class',
        'org/apache/guacamole/remoteops/LeaseTransferStatusMonitor.class',
        'org/apache/guacamole/remoteops/LeaseTransferRegistry.class',
        'org/apache/guacamole/remoteops/LeaseTransferPathResolver.class',
        'org/apache/guacamole/remoteops/LeaseTransferProtocol.class',
        'org/apache/guacamole/remoteops/LeaseTransferInterpreter.class'
    )
    foreach ($requiredClass in $requiredClasses) {
        if (@($names | Where-Object { $_ -ceq $requiredClass }).Count -ne 1) {
            Fail "required production class is missing: $requiredClass"
        }
    }

    $forbiddenPatterns = @(
        '^org/apache/guacamole/remoteops/poc/',
        '(?i)Fe01204AuditStartFault',
        '(?i)Companion',
        '(?i)SyntheticLease',
        '(?i)GenerationMarker',
        '(?i)guac-manifest-fe012-04-poc\.json',
        '(?i)remoteops-fe012-04-poc'
    )
    foreach ($entryName in $names) {
        foreach ($pattern in $forbiddenPatterns) {
            if ($entryName -match $pattern) {
                Fail "POC-only entry is present: $entryName"
            }
        }
    }

    $surefireFiles = @(Get-ChildItem -LiteralPath (Join-Path $targetRoot 'surefire-reports') -Filter '*.xml' -File)
    if ($surefireFiles.Count -eq 0) {
        Fail 'Surefire reports are missing from the current clean build'
    }
    $testCount = 0
    $failureCount = 0
    $errorCount = 0
    $skippedCount = 0
    foreach ($report in $surefireFiles) {
        try {
            [xml]$reportXml = [IO.File]::ReadAllText($report.FullName)
            $suite = $reportXml.testsuite
            if ($null -eq $suite) { continue }
            $testCount += [int]$suite.tests
            $failureCount += [int]$suite.failures
            $errorCount += [int]$suite.errors
            $skippedCount += [int]$suite.skipped
        }
        catch {
            Fail "Surefire report is malformed: $($report.Name)"
        }
    }
    if ($testCount -lt $minimumSurefireTests -or $failureCount -ne 0 -or $errorCount -ne 0) {
        Fail "Surefire gate failed: tests=$testCount minimum=$minimumSurefireTests failures=$failureCount errors=$errorCount"
    }

    $jarSha256 = (Get-FileHash -LiteralPath $resolvedJarPath -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Output 'RESULT: PASS'
    Write-Output "SOURCE_COMMIT=$SourceCommit"
    Write-Output "JAR=$resolvedJarPath"
    Write-Output "JAR_SHA256=$jarSha256"
    Write-Output "SUREFIRE_TESTS=$testCount"
    Write-Output "SUREFIRE_SKIPPED=$skippedCount"
}
finally {
    if ($null -ne $archive) { $archive.Dispose() }
}
