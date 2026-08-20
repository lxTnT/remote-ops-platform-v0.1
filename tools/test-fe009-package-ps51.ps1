[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$ps51 = Join-Path $env:SystemRoot 'System32/WindowsPowerShell/v1.0/powershell.exe'
if (-not (Test-Path -LiteralPath $ps51 -PathType Leaf)) {
    throw 'Windows PowerShell 5.1 executable is unavailable'
}

$relativeRoot = Join-Path 'artifacts' ('fe009-package-ps51-' + [guid]::NewGuid().ToString('N'))
$root = Join-Path $repo $relativeRoot
$images = Join-Path $root 'images'
$output = Join-Path $root 'output'
$jar = Join-Path $root 'extension.jar'
$imageDirectory = Join-Path $relativeRoot 'images'
$outputDirectory = Join-Path $relativeRoot 'output'
$jarRelative = Join-Path $relativeRoot 'extension.jar'
$tag = 'fe009-ps51'
$version = '0.7.0-r2'
$badJar = Join-Path $root 'extension-bad.jar'
$badJarRelative = Join-Path $relativeRoot 'extension-bad.jar'
$sentinel = Join-Path $output "FE-009-remote-ops-v$version.zip"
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
        try {
            $writer.Write("Manifest-Version: 1.0`r`nRemoteOps-Source-Commit: $SourceCommit`r`n`r`n")
        }
        finally { $writer.Dispose() }
    }
    finally {
        $archive.Dispose()
        $stream.Dispose()
    }
}

function New-ImageEntry {
    param(
        [string]$Image,
        [string]$Archive,
        [string]$Hash,
        [string]$SourceCommit,
        [bool]$Official
    )
    $repoDigest = if ($Official) { "$($Image.Split(':')[0])@sha256:$('d' * 64)" } else { '' }
    [ordered]@{
        image = $Image
        image_id = "sha256:$('a' * 64)"
        platform = 'linux/amd64'
        source_commit = $SourceCommit
        repo_digest = $repoDigest
        build_mode = if ($Official) { 'official' } else { 'online' }
        baseline_image_id = ''
        baseline_original_revision = ''
        baseline_reference = ''
        archive = $Archive
        sha256 = $Hash
    }
}

New-Item -ItemType Directory -Force -Path $images, $output | Out-Null
try {
    $sourceCommit = (git -C $repo rev-parse HEAD).Trim()
    if ($sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'test source commit is not a full SHA' }
    $archiveNames = @(
        "remote-ops_api_$tag-linux-amd64.tar",
        "remote-ops_gateway_$tag-linux-amd64.tar",
        'mysql_8.4-linux-amd64.tar',
        'mysql_8.0-linux-amd64.tar',
        'guacamole_guacamole_1.6.0-linux-amd64.tar',
        'guacamole_guacd_1.6.0-linux-amd64.tar',
        "remote-ops_frontend_$tag-linux-amd64.tar",
        'nginx_1.27-alpine-linux-amd64.tar'
    )
    foreach ($archiveName in $archiveNames) {
        $path = Join-Path $images $archiveName
        [IO.File]::WriteAllBytes($path, [Text.Encoding]::ASCII.GetBytes("fixture:$archiveName`n"))
    }
    $entries = @(
        (New-ImageEntry "remote-ops/api:$tag" $archiveNames[0] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[0])).Hash.ToLowerInvariant()) $sourceCommit $false),
        (New-ImageEntry "remote-ops/gateway:$tag" $archiveNames[1] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[1])).Hash.ToLowerInvariant()) $sourceCommit $false),
        (New-ImageEntry 'mysql:8.4' $archiveNames[2] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[2])).Hash.ToLowerInvariant()) $sourceCommit $true),
        (New-ImageEntry 'mysql:8.0' $archiveNames[3] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[3])).Hash.ToLowerInvariant()) $sourceCommit $true),
        (New-ImageEntry 'guacamole/guacamole:1.6.0' $archiveNames[4] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[4])).Hash.ToLowerInvariant()) $sourceCommit $true),
        (New-ImageEntry 'guacamole/guacd:1.6.0' $archiveNames[5] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[5])).Hash.ToLowerInvariant()) $sourceCommit $true),
        (New-ImageEntry "remote-ops/frontend:$tag" $archiveNames[6] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[6])).Hash.ToLowerInvariant()) $sourceCommit $false),
        (New-ImageEntry 'nginx:1.27-alpine' $archiveNames[7] ((Get-FileHash -Algorithm SHA256 (Join-Path $images $archiveNames[7])).Hash.ToLowerInvariant()) $sourceCommit $true)
    )
    [IO.File]::WriteAllText((Join-Path $images 'MANIFEST.json'), (($entries | ConvertTo-Json -Depth 6) + "`n"), $utf8)
    [IO.File]::WriteAllText((Join-Path $images 'SOURCE-COMMIT.txt'), "$sourceCommit`n", [Text.Encoding]::ASCII)
    New-TestJar -Path $jar -SourceCommit $sourceCommit
    New-TestJar -Path $badJar -SourceCommit ('0' * 40)
    New-Item -ItemType File -Force -Path $sentinel | Out-Null

    $builder = Join-Path $repo 'tools/build-p2-003-package.ps1'
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $wrongVersionResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version '0.7.0-r1' -ReleaseFamily FE-009 -ImageDirectory $imageDirectory -ExtensionJar $jarRelative -ImageTag $tag `
            -FrontendImage "remote-ops/frontend:$tag" -OutputDirectory $outputDirectory 2>&1 | Out-String)
        $wrongVersionExitCode = $LASTEXITCODE
        $arbitraryVersionResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version '9.9.9-r9' -ReleaseFamily FE-009 -ImageDirectory $imageDirectory -ExtensionJar $jarRelative -ImageTag $tag `
            -FrontendImage "remote-ops/frontend:$tag" -OutputDirectory $outputDirectory 2>&1 | Out-String)
        $arbitraryVersionExitCode = $LASTEXITCODE
        $badJarResult = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version $version -ReleaseFamily FE-009 -ImageDirectory $imageDirectory -ExtensionJar $badJarRelative -ImageTag $tag `
            -FrontendImage "remote-ops/frontend:$tag" -OutputDirectory $outputDirectory 2>&1 | Out-String)
        $badJarExitCode = $LASTEXITCODE
        $result = (& $ps51 -NoProfile -NonInteractive -ExecutionPolicy Bypass -File $builder `
            -Version $version -ReleaseFamily FE-009 -ImageDirectory $imageDirectory -ExtensionJar $jarRelative -ImageTag $tag `
            -FrontendImage "remote-ops/frontend:$tag" -OutputDirectory $outputDirectory 2>&1 | Out-String)
        $exitCode = $LASTEXITCODE
    }
    finally { $ErrorActionPreference = $previousPreference }
    if ($wrongVersionExitCode -eq 0 -or -not $wrongVersionResult.Contains('FE-009 package version must be 0.7.0-r2')) {
        throw 'PowerShell 5.1 FE-009 wrong-version regression was not rejected'
    }
    if ($arbitraryVersionExitCode -eq 0 -or -not $arbitraryVersionResult.Contains('FE-009 package version must be 0.7.0-r2')) {
        throw 'PowerShell 5.1 FE-009 arbitrary-version regression was not rejected'
    }
    if ($badJarExitCode -eq 0 -or -not $badJarResult.Contains('Extension JAR source commit binding is invalid')) {
        throw 'PowerShell 5.1 FE-009 arbitrary-JAR regression was not rejected'
    }
    if ($exitCode -eq 0) { throw 'PowerShell 5.1 FE-009 package regression unexpectedly passed' }
    if (-not $result.Contains('final package already exists')) {
        throw "PowerShell 5.1 FE-009 package regression failed before the guarded publish boundary:`n$result"
    }
    if (-not (Test-Path -LiteralPath $sentinel -PathType Leaf)) { throw 'package sentinel was modified' }
    if (@(Get-ChildItem -LiteralPath $output -Filter '*.sha256' -File).Count -ne 0) { throw 'package regression left a sidecar' }
    if (@(Get-ChildItem -LiteralPath $output -Force | Where-Object { $_.Name -like '.p2-003-package-*' }).Count -ne 0) {
        throw 'package regression left a publish transaction directory'
    }
    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: Windows PowerShell 5.1 FE-009 version, JAR binding and guarded publish contracts'
}
finally {
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
}
