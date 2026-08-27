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

function Fail([string]$Message) { throw $Message }

function Get-EntryBytes([IO.Compression.ZipArchiveEntry]$Entry) {
    $stream = $Entry.Open()
    $memory = New-Object IO.MemoryStream
    try { $stream.CopyTo($memory); return $memory.ToArray() }
    finally { $stream.Dispose(); $memory.Dispose() }
}

function Decode-Utf8([byte[]]$Bytes, [string]$Label, [bool]$StrictLines) {
    if ($Bytes.Length -ge 3 -and $Bytes[0] -eq 0xEF -and $Bytes[1] -eq 0xBB -and $Bytes[2] -eq 0xBF) {
        Fail "UTF-8 BOM is forbidden: $Label"
    }
    if ($StrictLines -and ($Bytes -contains [byte]13)) { Fail "CRLF/CR is forbidden: $Label" }
    if ($StrictLines -and $Bytes.Length -gt 0 -and $Bytes[$Bytes.Length - 1] -ne 10) {
        Fail "final LF is missing: $Label"
    }
    try {
        return (New-Object Text.UTF8Encoding($false, $true)).GetString($Bytes)
    }
    catch { Fail "file is not strict UTF-8: $Label" }
}

function Get-EntryText([IO.Compression.ZipArchiveEntry]$Entry, [bool]$StrictLines = $true) {
    return Decode-Utf8 (Get-EntryBytes $Entry) $Entry.FullName $StrictLines
}

function Get-Entry([IO.Compression.ZipArchive]$Archive, [string]$Name) {
    $entry = $Archive.GetEntry($Name)
    if ($null -eq $entry) { Fail "required package entry is missing: $Name" }
    return $entry
}

function Compare-OrdinalLists([string[]]$Actual, [string[]]$Expected) {
    if ($Actual.Count -ne $Expected.Count) { return $false }
    for ($i = 0; $i -lt $Actual.Count; $i++) {
        if ($Actual[$i] -cne $Expected[$i]) { return $false }
    }
    return $true
}

function Get-OrdinalKey([string]$Value) {
    return (($Value.ToCharArray() | ForEach-Object { '{0:X4}' -f [int][char]$_ }) -join '')
}

function Sort-OrdinalNames([string[]]$Names) {
    return @($Names | ForEach-Object {
        [pscustomobject]@{ Name = $_; SortKey = Get-OrdinalKey $_ }
    } | Sort-Object -Property SortKey | ForEach-Object { $_.Name })
}

try {
    $archive = [IO.Compression.ZipFile]::OpenRead($package)
    try {
        $entries = @($archive.Entries)
        if ($entries.Count -eq 0) { Fail 'POC package is empty' }
        $names = New-Object System.Collections.Generic.List[string]
        foreach ($entry in $entries) {
            $name = $entry.FullName.Replace('\', '/')
            if ($name -ne $entry.FullName) { Fail "backslash package entry is forbidden: $name" }
            if ($name.EndsWith('/')) { Fail "directory ZIP entry is forbidden: $name" }
            if ($name.StartsWith('/') -or $name -match '^[A-Za-z]:') { Fail "absolute package entry: $name" }
            if ($name -match '(^|/)\.\.?(/|$)' -or $name.IndexOf([char]0) -ge 0) {
                Fail "path traversal/NUL package entry: $name"
            }
            if ($name -match '(^|/)(\.env|evidence)(/|$)' -or $name -match '\.zip$') {
                Fail "forbidden POC package entry: $name"
            }
            if ($name -match '(?i)deploy/p2-003/(extensions|runtime)|remote-ops-guacamole\.jar|guac-mysql-data') {
                Fail "formal P2-003 material entry: $name"
            }
            if ($names.Contains($name)) { Fail "duplicate ZIP entry: $name" }
            $names.Add($name)
            $expectedTime = [DateTime]::Parse('1980-01-01T00:00:00')
            if ($entry.LastWriteTime.DateTime.Ticks -ne $expectedTime.Ticks) {
                Fail "ZIP entry timestamp is not fixed: $name"
            }
            if ($entry.ExternalAttributes -ne 0) { Fail "ZIP entry metadata is not fixed: $name" }
            if ($name -notlike '*.jar') {
                [void](Get-EntryText $entry $true)
            }
        }
        $sorted = Sort-OrdinalNames $names.ToArray()
        if (-not (Compare-OrdinalLists $names.ToArray() $sorted)) {
            Fail 'ZIP entry order is not deterministic ordinal order'
        }

        $required = @(
            '.env.example', 'README.md', 'EXACT-EVENT-BOUNDARY.md', 'COMPANY-POC-RUNBOOK.md',
            'docker-compose.yml', 'companion/Dockerfile', 'scripts/common.sh', 'scripts/prepare.sh',
            'scripts/preflight.sh', 'scripts/deploy.sh', 'scripts/status.sh', 'scripts/rollback.sh',
            'scripts/cleanup.sh', 'scripts/validate.sh', 'scripts/collect-evidence.sh',
            'scripts/guacamole-entrypoint.sh', 'validator/fe012_04_validator.py',
            'templates/POC-12-FIELDS.template.md', 'tools/validate-poc-package.ps1',
            'tools/build-poc-package.ps1', 'runtime/extension/remote-ops-fe012-04-poc.jar',
            'runtime/catalog/connection-catalog.properties', 'runtime/secrets/mysql_password',
            'runtime/secrets/mysql_root_password', 'runtime/secrets/poc_redeem_secret',
            'runtime/ca/README.txt', 'runtime/audit/.keep', 'runtime/transfer/.keep',
            'SOURCE-COMMIT.txt', 'POC-STATUS.txt', 'MANIFEST-SHA256.txt',
            'source/gateway/app/poc/companion.py',
            'source/gateway/tests/test_fe012_04_companion.py'
        )
        foreach ($name in $required) { [void](Get-Entry $archive $name) }

        foreach ($entry in $entries) {
            $destination = Join-Path $stage ($entry.FullName -replace '/', '\')
            $parent = Split-Path -Parent $destination
            if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
            $input = $entry.Open()
            try {
                $output = [IO.File]::Open($destination, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
                try { $input.CopyTo($output) } finally { $output.Dispose() }
            }
            finally { $input.Dispose() }
        }
    }
    finally { $archive.Dispose() }

    $manifestPath = Join-Path $stage 'MANIFEST-SHA256.txt'
    $sourcePath = Join-Path $stage 'SOURCE-COMMIT.txt'
    $manifestText = Decode-Utf8 ([IO.File]::ReadAllBytes($manifestPath)) 'MANIFEST-SHA256.txt' $true
    $sourceCommit = (Decode-Utf8 ([IO.File]::ReadAllBytes($sourcePath)) 'SOURCE-COMMIT.txt' $true).Trim()
    if ($sourceCommit -notmatch '^[0-9a-fA-F]{40}$') { Fail 'SOURCE-COMMIT.txt is not a full SHA' }
    $status = Decode-Utf8 ([IO.File]::ReadAllBytes((Join-Path $stage 'POC-STATUS.txt'))) 'POC-STATUS.txt' $true
    if ($status -notmatch 'NON-DELIVERY' -or $status -notmatch [regex]::Escape("SOURCE-COMMIT=$sourceCommit")) {
        Fail 'POC-STATUS.txt is not bound to SOURCE-COMMIT.txt'
    }

    $listed = @{}
    foreach ($line in $manifestText -split "`n") {
        if ([string]::IsNullOrEmpty($line)) { continue }
        if ($line -notmatch '^([0-9a-fA-F]{64})  (.+)$') { Fail "invalid Manifest line: $line" }
        $relative = $Matches[2].Replace('\', '/')
        if ($relative -eq 'MANIFEST-SHA256.txt' -or $listed.ContainsKey($relative)) {
            Fail "invalid or duplicate Manifest path: $relative"
        }
        $path = Join-Path $stage ($relative -replace '/', '\')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Fail "Manifest entry is missing: $relative" }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
        if ($actual -ne $Matches[1].ToLowerInvariant()) { Fail "Manifest SHA mismatch: $relative" }
        $listed[$relative] = $true
    }
    $actualFiles = @(Get-ChildItem -LiteralPath $stage -Recurse -File | ForEach-Object {
        $_.FullName.Substring($stage.Length + 1).Replace('\', '/')
    } | Where-Object { $_ -ne 'MANIFEST-SHA256.txt' } | Sort-Object -CaseSensitive)
    $listedFiles = @($listed.Keys | Sort-Object -CaseSensitive)
    if (-not (Compare-OrdinalLists $actualFiles $listedFiles)) {
        Fail 'Manifest file set does not match package file set'
    }

    $jarPath = Join-Path $stage 'runtime/extension/remote-ops-fe012-04-poc.jar'
    $jar = [IO.Compression.ZipFile]::OpenRead($jarPath)
    try {
        $jarNames = @($jar.Entries | ForEach-Object { $_.FullName })
        foreach ($name in @(
            'META-INF/MANIFEST.MF', 'guac-manifest.json',
            'org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.class',
            'org/apache/guacamole/remoteops/poc/Fe01204JsonCodec.class',
            'org/apache/guacamole/remoteops/poc/Fe01204TransferSocket.class',
            'org/apache/guacamole/remoteops/poc/Fe01204TransferDirectoryGuard.class'
        )) {
            if ($jarNames -notcontains $name) { Fail "POC JAR entry is missing: $name" }
        }
        $jarManifest = Get-Entry $jar 'META-INF/MANIFEST.MF'
        $jarManifestText = Get-EntryText $jarManifest $false
        if ($jarManifestText -notmatch "(?m)^RemoteOps-Source-Commit:\s*$([regex]::Escape($sourceCommit))\s*$") {
            Fail 'POC JAR source commit does not match SOURCE-COMMIT.txt'
        }
        $guacManifestText = Get-EntryText (Get-Entry $jar 'guac-manifest.json') $false
        if ($guacManifestText -notmatch [regex]::Escape('org.apache.guacamole.remoteops.poc.Fe01204AuthenticationProvider')) {
            Fail 'POC root guac-manifest does not register the POC provider'
        }
    }
    finally { $jar.Dispose() }

    foreach ($secret in @('mysql_password', 'mysql_root_password', 'poc_redeem_secret')) {
        $value = (Get-Content -Raw -LiteralPath (Join-Path $stage "runtime/secrets/$secret")).Trim()
        if ($value -notlike 'POC-FIXTURE-*' -or $value -match 'BEGIN .*PRIVATE KEY') {
            Fail "runtime secret is not a fictional fixture: $secret"
        }
    }
    $compose = Get-Content -Raw -LiteralPath (Join-Path $stage 'docker-compose.yml')
    if ($compose -notmatch 'REMOTE_OPS_FE01204_POC_REDEEM_ENDPOINT:\s*https://') {
        Fail 'bundled Compose redeem endpoint is not HTTPS'
    }
    if ($compose -match 'deploy/p2-003/(extensions|runtime)|remote-ops-guacamole\.jar|guac-mysql-data') {
        Fail 'bundled Compose references formal P2-003 material'
    }
    Write-Output 'RESULT: PASS'
    Write-Output 'REASON: fixed ZIP metadata/order, strict UTF-8/LF text, Manifest, runtime isolation and POC JAR entries verified'
}
finally {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
