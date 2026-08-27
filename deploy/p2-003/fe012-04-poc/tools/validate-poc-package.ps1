[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$PackagePath
)

$ErrorActionPreference = 'Stop'
$package = (Resolve-Path -LiteralPath $PackagePath).Path
if ([IO.Path]::GetExtension($package) -ne '.zip') { throw 'POC package must be a ZIP' }
if ([IO.Path]::GetFileName($package) -notmatch 'POC-NON-DELIVERY') {
    throw 'POC package name must contain POC-NON-DELIVERY'
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$stage = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-poc-validate-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null

try {
    $archive = [IO.Compression.ZipFile]::OpenRead($package)
    try {
        $entries = @($archive.Entries | Where-Object { $_.FullName -and -not $_.FullName.EndsWith('/') })
        if (-not $entries) { throw 'POC package is empty' }
        foreach ($entry in $entries) {
            $normalized = $entry.FullName.Replace('\', '/')
            if ($normalized -match '(^|/)(\.env|runtime|evidence)(/|$)' -or
                $normalized -match '\.zip$') {
                throw "forbidden POC package entry: $normalized"
            }
            if ($normalized.Contains('..')) { throw "path traversal entry: $normalized" }
            $destination = Join-Path $stage ($normalized -replace '/', '\')
            $parent = Split-Path -Parent $destination
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
            $input = $entry.Open()
            try {
                $output = [IO.File]::Open($destination, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
                try { $input.CopyTo($output) } finally { $output.Dispose() }
            } finally { $input.Dispose() }
        }
    } finally { $archive.Dispose() }

    $manifestPath = Join-Path $stage 'MANIFEST-SHA256.txt'
    $sourcePath = Join-Path $stage 'SOURCE-COMMIT.txt'
    if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { throw 'MANIFEST-SHA256.txt is missing' }
    if (-not (Test-Path -LiteralPath $sourcePath -PathType Leaf)) { throw 'SOURCE-COMMIT.txt is missing' }
    $sourceCommit = (Get-Content -Raw -LiteralPath $sourcePath).Trim()
    if ($sourceCommit -notmatch '^[0-9a-fA-F]{40}$') { throw 'SOURCE-COMMIT.txt is not a full SHA' }

    $listed = @{}
    foreach ($line in Get-Content -LiteralPath $manifestPath) {
        if ([string]::IsNullOrWhiteSpace($line)) { continue }
        if ($line -notmatch '^([0-9a-fA-F]{64})  (.+)$') { throw "invalid Manifest line: $line" }
        $relative = $Matches[2].Replace('\', '/')
        if ($relative -eq 'MANIFEST-SHA256.txt' -or $listed.ContainsKey($relative)) {
            throw "invalid or duplicate Manifest path: $relative"
        }
        $path = Join-Path $stage ($relative -replace '/', '\')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Manifest entry is missing: $relative" }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
        if ($actual -ne $Matches[1].ToLowerInvariant()) { throw "Manifest SHA mismatch: $relative" }
        $listed[$relative] = $true
    }

    $actualFiles = @(Get-ChildItem -LiteralPath $stage -Recurse -File | ForEach-Object {
        $_.FullName.Substring($stage.Length + 1).Replace('\', '/')
    } | Where-Object { $_ -ne 'MANIFEST-SHA256.txt' } | Sort-Object)
    $listedFiles = @($listed.Keys | Sort-Object)
    if (($actualFiles -join "`n") -ne ($listedFiles -join "`n")) {
        throw 'Manifest file set does not match package file set'
    }

    $lfExtensions = @('.sh', '.yaml', '.yml', '.conf', '.env')
    foreach ($file in Get-ChildItem -LiteralPath $stage -Recurse -File) {
        if ($lfExtensions -contains $file.Extension.ToLowerInvariant() -or $file.Name -eq '.env.example') {
            $bytes = [IO.File]::ReadAllBytes($file.FullName)
            for ($i = 1; $i -lt $bytes.Length; $i++) {
                if ($bytes[$i] -eq 10 -and $bytes[$i - 1] -eq 13) {
                    throw "CRLF is forbidden in POC deployment text: $($file.Name)"
                }
            }
        }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $stage 'COMPANY-POC-RUNBOOK.md') -PathType Leaf)) {
        throw 'company runbook is missing'
    }
    if (-not (Test-Path -LiteralPath (Join-Path $stage 'templates/POC-12-FIELDS.template.md') -PathType Leaf)) {
        throw '12-field template is missing'
    }
    Write-Output 'RESULT: PASS'
    Write-Output 'REASON: POC ZIP entries, LF deployment text, Manifest and source binding verified'
}
finally {
    if (Test-Path -LiteralPath $stage) {
        Remove-Item -LiteralPath $stage -Recurse -Force
    }
}
