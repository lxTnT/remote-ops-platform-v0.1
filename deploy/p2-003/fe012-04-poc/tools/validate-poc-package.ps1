[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$PackagePath
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'validate-pending-contract.ps1')
$package = (Resolve-Path -LiteralPath $PackagePath).Path
if ([IO.Path]::GetExtension($package) -ne '.zip') { throw 'POC package must be a ZIP' }
if ([IO.Path]::GetFileName($package) -notmatch 'POC-NON-DELIVERY-v0\.5\.5-rc3') {
    throw 'POC package must be the v0.5.5-rc3 POC-NON-DELIVERY package'
}

Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$stage = Join-Path ([IO.Path]::GetTempPath()) ('fe012-04-poc-validate-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $stage | Out-Null

function Fail([string]$Message) { throw $Message }

function Invoke-NativeChecked {
    param(
        [Parameter(Mandatory = $true)]
        [string]$FilePath,
        [Parameter(Mandatory = $true)]
        [string[]]$Arguments
    )

    # PowerShell 5.1 promotes native stderr to a NativeCommandError when the
    # error policy is Stop.  The bundled Python unittest writes its progress
    # dots to stderr even on success, so merge both native streams in this
    # function's local scope, replay their text, and enforce the native exit
    # code explicitly.  The caller's error policy is restored before return.
    $previousErrorActionPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = 'Continue'
        $nativeOutput = @(& $FilePath @Arguments 2>&1)
        $nativeExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousErrorActionPreference
    }
    foreach ($item in $nativeOutput) {
        $message = $null
        if ($item -is [System.Management.Automation.ErrorRecord]) {
            $message = $item.Exception.Message
            if ([string]::IsNullOrEmpty($message) -and $null -ne $item.ErrorDetails) {
                $message = $item.ErrorDetails.Message
            }
        }
        elseif ($item -is [System.Exception]) {
            $message = $item.Message
        }
        else {
            $message = [string]$item
        }
        # An empty ErrorRecord can stringify to its wrapper type name
        # (System.Management.Automation.RemoteException) in PowerShell 5.1.
        # Do not replay that implementation detail as validator output.
        if (-not [string]::IsNullOrEmpty($message)) {
            Write-Output ([string]$message)
        }
    }
    if ($nativeExitCode -ne 0) {
        Fail "native command failed: $FilePath (exit code $nativeExitCode)"
    }
}

function Get-EntryBytes([IO.Compression.ZipArchiveEntry]$Entry) {
    $stream = $Entry.Open()
    $memory = New-Object IO.MemoryStream
    try { $stream.CopyTo($memory); return $memory.ToArray() }
    finally { $stream.Dispose(); $memory.Dispose() }
}

function Decode-Utf8([byte[]]$Bytes, [string]$Label, [bool]$StrictLines = $true) {
    if ($Bytes.Length -ge 3 -and $Bytes[0] -eq 0xEF -and $Bytes[1] -eq 0xBB -and $Bytes[2] -eq 0xBF) {
        Fail "UTF-8 BOM is forbidden: $Label"
    }
    if ($StrictLines -and ($Bytes -contains [byte]13)) { Fail "CRLF/CR is forbidden: $Label" }
    if ($StrictLines -and ($Bytes.Length -eq 0 -or $Bytes[$Bytes.Length - 1] -ne 10)) {
        Fail "final LF is missing: $Label"
    }
    try { return (New-Object Text.UTF8Encoding($false, $true)).GetString($Bytes) }
    catch { Fail "file is not strict UTF-8: $Label" }
}

function Get-EntryText([IO.Compression.ZipArchiveEntry]$Entry) {
    return Decode-Utf8 (Get-EntryBytes $Entry) $Entry.FullName $true
}

function Get-Entry([IO.Compression.ZipArchive]$Archive, [string]$Name) {
    $entry = $Archive.GetEntry($Name)
    if ($null -eq $entry) { Fail "required package entry is missing: $Name" }
    return $entry
}

function Get-ZipText([IO.Compression.ZipArchive]$Archive, [string]$Name) {
    $entry = Get-Entry $Archive $Name
    $stream = $entry.Open()
    $reader = New-Object IO.StreamReader($stream, (New-Object Text.UTF8Encoding($false, $true)))
    try { return $reader.ReadToEnd() }
    finally { $reader.Dispose(); $stream.Dispose() }
}

function Get-OrdinalKey([string]$Value) {
    return (($Value.ToCharArray() | ForEach-Object { '{0:X4}' -f [int][char]$_ }) -join '')
}

function Sort-OrdinalNames([string[]]$Names) {
    return @($Names | ForEach-Object {
        [pscustomobject]@{ Name = $_; SortKey = Get-OrdinalKey $_ }
    } | Sort-Object -Property SortKey | ForEach-Object { $_.Name })
}

function Assert-Manifest([string]$StagePath) {
    $manifestPath = Join-Path $StagePath 'MANIFEST-SHA256.txt'
    $text = Decode-Utf8 ([IO.File]::ReadAllBytes($manifestPath)) 'MANIFEST-SHA256.txt' $true
    $listed = @{}
    foreach ($line in $text -split "`n") {
        if ([string]::IsNullOrEmpty($line)) { continue }
        if ($line -notmatch '^([0-9a-fA-F]{64})  ([^\s].+)$') { Fail "invalid Manifest line: $line" }
        $relative = $Matches[2].Replace('\', '/')
        if ($relative -eq 'MANIFEST-SHA256.txt' -or $listed.ContainsKey($relative)) {
            Fail "duplicate/self Manifest path: $relative"
        }
        $path = Join-Path $StagePath ($relative -replace '/', '\')
        if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { Fail "Manifest entry missing: $relative" }
        $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $path).Hash.ToLowerInvariant()
        if ($actual -ne $Matches[1].ToLowerInvariant()) { Fail "Manifest SHA mismatch: $relative" }
        $listed[$relative] = $true
    }
    $actualFiles = @(Get-ChildItem -LiteralPath $StagePath -Recurse -File | ForEach-Object {
        $_.FullName.Substring($StagePath.Length + 1).Replace('\', '/')
    } | Where-Object { $_ -ne 'MANIFEST-SHA256.txt' })
    $sortedActual = @($actualFiles | Sort-Object -CaseSensitive)
    $sortedListed = @($listed.Keys | Sort-Object -CaseSensitive)
    if ($sortedActual.Count -ne $sortedListed.Count) {
        Fail 'Manifest file set does not match package file count'
    }
    for ($index = 0; $index -lt $sortedActual.Count; $index++) {
        if ($sortedActual[$index] -cne $sortedListed[$index]) {
            Fail 'Manifest file set does not match package file set'
        }
    }
}

try {
    $archive = [IO.Compression.ZipFile]::OpenRead($package)
    try {
        $entries = @($archive.Entries)
        if ($entries.Count -eq 0) { Fail 'POC package is empty' }
        $names = New-Object System.Collections.Generic.List[string]
        foreach ($entry in $entries) {
            $name = $entry.FullName.Replace('\', '/')
            if ($name -ne $entry.FullName) { Fail "backslash package entry: $name" }
            if ($name.EndsWith('/')) { Fail "directory ZIP entry: $name" }
            if ($name.StartsWith('/') -or $name -match '^[A-Za-z]:') { Fail "absolute package entry: $name" }
            if ($name -match '(^|/)\.\.?(/|$)' -or $name.IndexOf([char]0) -ge 0) {
                Fail "path traversal/NUL package entry: $name"
            }
            if ($name -match '(?i)(^|/)(\.env|evidence)(/|$)' -or $name -match '(?i)\.zip$') {
                Fail "forbidden POC package entry: $name"
            }
            if ($name -match '(?i)deploy/p2-003/(extensions|runtime)|remote-ops-guacamole\.jar|guac-mysql-data') {
                Fail "formal P2-003 material entry: $name"
            }
            if ($names.Contains($name)) { Fail "duplicate ZIP entry: $name" }
            [void]$names.Add($name)
            # ZIP/DOS timestamps have no timezone. Compare the stored local
            # components so validation is stable across operator timezones.
            if ($entry.LastWriteTime.DateTime -ne [DateTime]::Parse('1980-01-01T00:00:00')) {
                Fail "ZIP entry timestamp is not fixed: $name"
            }
            if ($entry.ExternalAttributes -ne 0) { Fail "ZIP entry metadata is not fixed: $name" }
            if ($name -notlike '*.jar' -and $name -notlike '*.tar') { [void](Get-EntryText $entry) }
        }
        $sortedNames = @(Sort-OrdinalNames $names.ToArray())
        if ($names.Count -ne $sortedNames.Count) {
            Fail 'ZIP entry order count is inconsistent'
        }
        for ($index = 0; $index -lt $names.Count; $index++) {
            if ($names[$index] -cne $sortedNames[$index]) {
                Fail 'ZIP entry order is not deterministic ordinal order'
            }
        }

        foreach ($required in @(
            '.env.example', 'README.md', 'EXACT-EVENT-BOUNDARY.md', 'COMPANY-POC-RUNBOOK.md',
            'COMPANY-AI-EXECUTION-PROMPT.md',
            'docker-compose.yml', 'companion/Dockerfile', 'scripts/common.sh', 'scripts/prepare.sh',
            'scripts/preflight.sh', 'scripts/deploy.sh', 'scripts/status.sh', 'scripts/rollback.sh',
            'scripts/cleanup.sh', 'scripts/cleanup-leases.sh', 'scripts/validate.sh', 'scripts/collect-evidence.sh',
            'scripts/load-images.sh', 'scripts/guacamole-entrypoint.sh', 'scripts/assert-runtime-ingress.sh',
            'scripts/smoke-runtime-assembly.sh', 'scripts/smoke-rest-tree.sh', 'scripts/arm-audit-fault.sh',
            'scripts/tomcat-tls-entrypoint.sh', 'schema/guacamole-auth-jdbc-mysql-1.6.0.sql',
            'validator/fe012_04_validator.py',
            'templates/POC-12-FIELDS.template.md', 'tools/canonicalize_docker_archive.py',
            'tools/verify_local_image.py', 'tools/validate_compose_ports.py',
            'tools/validate_runtime_ingress.py',
            'tools/validate_guacd_mounts.py',
            'tools/validate-package-runtime.ps1',
            'tools/validate-pending-contract.ps1', 'tools/test_assembly_contract.py',
            'tools/test_entrypoint_secret.py', 'tools/test_runtime_ingress.py',
            'tools/test_guacd_mounts.py',
            'tools/validate-poc-package.ps1',
            'tools/build-poc-package.ps1', 'runtime/extension/remote-ops-fe012-04-poc.jar',
            'runtime/catalog/.keep', 'runtime/secrets/.keep', 'runtime/ca/.keep',
            'runtime/audit/.keep', 'runtime/audit-fault/.keep', 'runtime/audit-fault/README.txt',
            'runtime/transfer/.keep', 'runtime/input/.keep',
            'runtime/input/README.txt', 'SOURCE-COMMIT.txt', 'POC-STATUS.txt',
            'MANIFEST-SHA256.txt', 'images/IMAGE-MANIFEST.txt',
            'images/remote-ops-fe012-04-poc-images.tar',
            'source/gateway/app/poc/companion.py', 'source/gateway/tests/test_fe012_04_companion.py',
            'source/gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/ExtensionGateway.java',
            'source/gateway/guacamole-extension/production/src/test/java/org/apache/guacamole/remoteops/ConnectionCatalogTest.java',
            'source/gateway/guacamole-extension/production/src/test/java/org/apache/guacamole/remoteops/poc/Fe01204TransferProtocolRegressionTest.java'
        )) { [void](Get-Entry $archive $required) }

        foreach ($entry in $entries) {
            $destination = Join-Path $stage ($entry.FullName -replace '/', '\')
            $parent = Split-Path -Parent $destination
            if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
            $input = $entry.Open()
            try {
                $output = [IO.File]::Open($destination, [IO.FileMode]::CreateNew,
                    [IO.FileAccess]::Write, [IO.FileShare]::None)
                try { $input.CopyTo($output) } finally { $output.Dispose() }
            }
            finally { $input.Dispose() }
        }
    }
    finally { $archive.Dispose() }

    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $python) { Fail 'Python is required for the bundled FE012-04A validator' }
    Invoke-NativeChecked -FilePath $python.Source -Arguments @(
        '-B',
        (Join-Path $stage 'validator/fe012_04_validator.py'),
        '--compose-file', (Join-Path $stage 'docker-compose.yml'),
        '--report-template', (Join-Path $stage 'templates/POC-12-FIELDS.template.md'),
        '--package-root', $stage
    )
    Invoke-NativeChecked -FilePath $python.Source -Arguments @(
        '-B',
        (Join-Path $stage 'tools/test_assembly_contract.py')
    )
    Invoke-NativeChecked -FilePath $python.Source -Arguments @(
        '-B',
        (Join-Path $stage 'tools/test_entrypoint_secret.py')
    )
    Invoke-NativeChecked -FilePath $python.Source -Arguments @(
        '-B',
        (Join-Path $stage 'tools/test_runtime_ingress.py')
    )
    Invoke-NativeChecked -FilePath $python.Source -Arguments @(
        '-B',
        (Join-Path $stage 'tools/test_guacd_mounts.py')
    )

    $sourceCommit = (Decode-Utf8 ([IO.File]::ReadAllBytes((Join-Path $stage 'SOURCE-COMMIT.txt'))) 'SOURCE-COMMIT.txt' $true).Trim()
    if ($sourceCommit -notmatch '^[0-9a-fA-F]{40}$') { Fail 'SOURCE-COMMIT.txt is not a full SHA' }
    Assert-PendingCompanyContract `
        -StatusPath (Join-Path $stage 'POC-STATUS.txt') `
        -TemplatePath (Join-Path $stage 'templates/POC-12-FIELDS.template.md') `
        -SourceCommit $sourceCommit
    $envText = Get-Content -Raw -LiteralPath (Join-Path $stage '.env.example')
    foreach ($suffix in @('GUACAMOLE', 'GUACD', 'MYSQL', 'COMPANION')) {
        if ($envText -notmatch "(?m)^FE012_04_POC_${suffix}_IMAGE=[^@`r`n]+$") { Fail "${suffix} image name is invalid" }
        if ($envText -notmatch "(?m)^FE012_04_POC_${suffix}_IMAGE_DIGEST=sha256:[0-9a-f]{64}$") { Fail "${suffix} image digest is invalid" }
        $imageName = [regex]::Match($envText, "(?m)^FE012_04_POC_${suffix}_IMAGE=([^`r`n]+)$").Groups[1].Value
        if ($imageName -notmatch ':[A-Za-z0-9._-]+$' -or $imageName -match '(?i):(latest|main|dev)$') {
            Fail "${suffix} image must use a non-floating explicit tag"
        }
    }
    if ($envText -match '(?i)POC-FIXTURE|synthetic\.invalid|CHANGE-ME') { Fail '.env.example contains fixture input' }

    $prepareText = Get-Content -Raw -LiteralPath (Join-Path $stage 'scripts/prepare.sh')
    $securityMarker = "printf 'connection.poc-connection.parameter.security=nla\n'"
    $ignoreCertMarker = "printf 'connection.poc-connection.parameter.ignore-cert=true\n'"
    if ([regex]::Matches($prepareText, [regex]::Escape($securityMarker)).Count -ne 1) {
        Fail 'prepare.sh must emit exactly one locked security=nla catalog line'
    }
    if ([regex]::Matches($prepareText, [regex]::Escape($ignoreCertMarker)).Count -ne 1) {
        Fail 'prepare.sh must emit exactly one locked ignore-cert=true catalog line'
    }
    $portMarker = "printf 'connection.poc-connection.parameter.port=3389\n'"
    if ([regex]::Matches($prepareText, [regex]::Escape($portMarker)).Count -ne 1) {
        Fail 'prepare.sh must emit exactly one locked port=3389 catalog line'
    }
    $preflightText = Get-Content -Raw -LiteralPath (Join-Path $stage 'scripts/preflight.sh')
    foreach ($catalogLine in @(
        'connection.poc-connection.parameter.security=nla',
        'connection.poc-connection.parameter.ignore-cert=true',
        'connection.poc-connection.parameter.port=3389'
    )) {
        if ($preflightText -notmatch [regex]::Escape($catalogLine)) {
            Fail "preflight.sh is missing the locked catalog contract: $catalogLine"
        }
    }

    $runtimeGateText = Get-Content -Raw -LiteralPath (Join-Path $stage 'tools/validate-package-runtime.ps1')
    foreach ($runtimeGateMarker in @(
        'Expand-Archive', 'images\remote-ops-fe012-04-poc-images.tar', 'docker load',
        'docker compose', 'guacd', '--no-deps', 'docker inspect',
        'validate_guacd_mounts.py', 'finally', 'remove-orphans'
    )) {
        if ($runtimeGateText -notlike "*$runtimeGateMarker*") {
            Fail "candidate ZIP runtime gate is missing required marker: $runtimeGateMarker"
        }
    }
    if ($runtimeGateText -match '(?i)\b(?:skip|pending)\b') {
        Fail 'candidate ZIP runtime gate must not permit skipped or pending execution'
    }

    foreach ($path in @('runtime/catalog', 'runtime/secrets', 'runtime/ca', 'runtime/audit', 'runtime/audit-fault', 'runtime/transfer', 'runtime/input')) {
        $directory = Join-Path $stage ($path -replace '/', '\')
        foreach ($file in @(Get-ChildItem -LiteralPath $directory -File)) {
            if ($path -eq 'runtime/ca' -and $file.Name -eq 'README.txt') { continue }
            if ($path -eq 'runtime/audit-fault' -and $file.Name -eq 'README.txt') { continue }
            if ($path -eq 'runtime/input' -and $file.Name -eq 'README.txt') { continue }
            if ($file.Name -ne '.keep') { Fail "runtime placeholder directory contains material: $path/$($file.Name)" }
        }
    }
    $jarPath = Join-Path $stage 'runtime/extension/remote-ops-fe012-04-poc.jar'
    $jar = [IO.Compression.ZipFile]::OpenRead($jarPath)
    try {
        $jarNames = @($jar.Entries | ForEach-Object { $_.FullName })
        foreach ($required in @(
            'META-INF/MANIFEST.MF', 'guac-manifest.json',
            'org/apache/guacamole/remoteops/poc/Fe01204AuthenticationProvider.class',
            'org/apache/guacamole/remoteops/poc/Fe01204CompanionMonitor.class',
            'org/apache/guacamole/remoteops/poc/Fe01204TransferSocket.class',
            'org/apache/guacamole/remoteops/poc/Fe01204TransferDirectoryGuard.class',
            'org/apache/guacamole/remoteops/poc/Fe01204JsonCodec.class',
            'org/apache/guacamole/remoteops/poc/Fe01204TransferDiagnostics.class',
            'org/apache/guacamole/remoteops/poc/Fe01204AuditStartFault.class',
            'org/apache/guacamole/remoteops/poc/Fe01204AuditStartFaultInjector.class'
        )) { if ($jarNames -notcontains $required) { Fail "POC JAR entry missing: $required" } }
        $manifest = Get-ZipText $jar 'META-INF/MANIFEST.MF'
        if ($manifest -notmatch "(?m)^RemoteOps-Source-Commit:\s*$([regex]::Escape($sourceCommit))\s*$") {
            Fail 'POC JAR source commit does not match SOURCE-COMMIT.txt'
        }
        $guac = Get-ZipText $jar 'guac-manifest.json'
        if ($guac -notmatch 'org\.apache\.guacamole\.remoteops\.poc\.Fe01204AuthenticationProvider') {
            Fail 'POC root guac-manifest does not register provider'
        }
    }
    finally { $jar.Dispose() }
    $imageManifestPath = Join-Path $stage 'images/IMAGE-MANIFEST.txt'
    $imageManifest = Decode-Utf8 ([IO.File]::ReadAllBytes($imageManifestPath)) 'images/IMAGE-MANIFEST.txt' $true
    if ($imageManifest -notmatch '(?m)^format=fe012-04-poc-image-manifest-v0\.5\.5-rc3$') {
        Fail 'IMAGE-MANIFEST format is not v0.5.5-rc3'
    }
    if ($imageManifest -notmatch '(?m)^archive-format=canonical-docker-save-v1$') {
        Fail 'runtime image archive format is not canonical-docker-save-v1'
    }
    if ($imageManifest -notmatch '(?m)^runtime-image-count=4$') {
        Fail 'runtime image manifest must contain exactly four images'
    }
    if ($imageManifest -notmatch '(?m)^reproducibility=two-no-cache-companion-builds-and-two-canonical-staging-archives$') {
        Fail 'runtime image reproducibility contract is missing'
    }
    $companionNameMatch = [regex]::Match($imageManifest, '(?m)^companion-image=([^\r\n]+)$')
    if (-not $companionNameMatch.Success -or $companionNameMatch.Groups[1].Value -notmatch '^[A-Za-z0-9./:_-]+$') {
        Fail 'companion image name is missing or invalid'
    }
    $companionDigestMatch = [regex]::Match($imageManifest, '(?m)^companion-image-digest=(sha256:[0-9a-f]{64})$')
    if (-not $companionDigestMatch.Success) { Fail 'companion image digest missing' }
    foreach ($reproKey in @('companion-repro-image-digest-1', 'companion-repro-image-digest-2')) {
        if ($imageManifest -notmatch "(?m)^${reproKey}=sha256:[0-9a-f]{64}$") {
            Fail "${reproKey} is missing"
        }
        $reproValue = [regex]::Match($imageManifest, "(?m)^${reproKey}=(sha256:[0-9a-f]{64})$").Groups[1].Value
        if ($reproValue -cne $companionDigestMatch.Groups[1].Value) { Fail 'companion no-cache image IDs differ' }
    }
    if ($imageManifest -notmatch '(?m)^maven-image=maven:3\.9-eclipse-temurin-8@sha256:[0-9a-f]{64}$') { Fail 'Maven image is not digest pinned' }
    if ($imageManifest -notmatch '(?m)^python-image=python:3\.12-alpine@sha256:[0-9a-f]{64}$') { Fail 'Python image is not digest pinned' }
    foreach ($imageKey in @('guacamole-image', 'guacd-image', 'mysql-image')) {
        if ($imageManifest -notmatch "(?m)^${imageKey}=[A-Za-z0-9./:_-]+@sha256:[0-9a-f]{64}$") {
            Fail "${imageKey} is not digest pinned"
        }
    }
    foreach ($imageKey in @('guacamole-image-id', 'guacd-image-id', 'mysql-image-id', 'companion-image-id')) {
        if ($imageManifest -notmatch "(?m)^${imageKey}=sha256:[0-9a-f]{64}$") {
            Fail "${imageKey} is missing"
        }
    }
    $envCompanionName = [regex]::Match($envText, '(?m)^FE012_04_POC_COMPANION_IMAGE=([^\r\n]+)$')
    $envCompanionDigest = [regex]::Match($envText, '(?m)^FE012_04_POC_COMPANION_IMAGE_DIGEST=(sha256:[0-9a-f]{64})$')
    if (-not $envCompanionName.Success -or $envCompanionName.Groups[1].Value -cne $companionNameMatch.Groups[1].Value) {
        Fail 'companion image name does not match IMAGE-MANIFEST.txt'
    }
    if (-not $envCompanionDigest.Success -or $envCompanionDigest.Groups[1].Value -cne $companionDigestMatch.Groups[1].Value) {
        Fail 'companion image digest does not match IMAGE-MANIFEST.txt'
    }
    if ($names -contains 'images/remote-ops-fe012-04-poc-companion.tar') {
        Fail 'stale companion-only image tar is present'
    }
    $tarDigestMatch = [regex]::Match($imageManifest, '(?m)^runtime-archive-sha256=([0-9a-f]{64})$')
    if (-not $tarDigestMatch.Success) { Fail 'runtime image archive digest missing' }
    if ($imageManifest -notmatch '(?m)^runtime-archive-file=remote-ops-fe012-04-poc-images\.tar$') {
        Fail 'runtime image archive filename is not fixed'
    }
    $tarPath = Join-Path $stage 'images/remote-ops-fe012-04-poc-images.tar'
    $tarHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $tarPath).Hash.ToLowerInvariant()
    if ($tarHash -ne $tarDigestMatch.Groups[1].Value) { Fail 'runtime image archive digest mismatch' }
    if (-not (Get-Command tar.exe -ErrorAction SilentlyContinue)) {
        Fail 'tar.exe is required to inspect the runtime image archive'
    }
    $savedManifestJson = (& tar.exe -xOf $tarPath manifest.json) -join "`n"
    if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($savedManifestJson)) {
        Fail 'runtime image archive manifest cannot be read'
    }
    # Windows PowerShell 5.1 preserves a top-level JSON array when the
    # conversion result is wrapped in @(...), producing a one-element outer
    # array. Keep the direct conversion result so Count reflects image records.
    try { $savedImages = ConvertFrom-Json -InputObject $savedManifestJson }
    catch { Fail 'runtime image archive manifest is invalid JSON' }
    if ($savedImages.Count -ne 4) { Fail 'runtime image archive must contain exactly four image records' }
    $tagToIdKey = [ordered]@{
        'guacamole/guacamole:1.6.0' = 'guacamole-image-id'
        'guacamole/guacd:1.6.0' = 'guacd-image-id'
        'mysql:8.0' = 'mysql-image-id'
        $companionNameMatch.Groups[1].Value = 'companion-image-id'
    }
    foreach ($expectedTag in $tagToIdKey.Keys) {
        $matching = @($savedImages | Where-Object { @($_.RepoTags) -ccontains $expectedTag })
        if ($matching.Count -ne 1) {
            Fail "runtime image archive is missing a distinct tagged image record: $expectedTag"
        }
        if ([string]::IsNullOrWhiteSpace([string]$matching[0].Config)) {
            Fail "runtime image archive config is missing: $expectedTag"
        }
        $configPath = [string]$matching[0].Config
        if ($configPath -match '^blobs/sha256/([0-9a-f]{64})$' -or
            $configPath -match '^([0-9a-f]{64})\.json$') {
            $configId = "sha256:$($Matches[1])"
        }
        else { Fail "runtime image archive config path is invalid: $expectedTag" }
        $idKey = $tagToIdKey[$expectedTag]
        $expectedId = [regex]::Match(
            $imageManifest, "(?m)^$([regex]::Escape($idKey))=(sha256:[0-9a-f]{64})$"
        ).Groups[1].Value
        if ($configId -cne $expectedId) {
            Fail "runtime image archive config digest mismatch: $expectedTag"
        }
    }
    foreach ($imageKey in @('GUACAMOLE', 'GUACD', 'MYSQL')) {
        $name = [regex]::Match($envText, "(?m)^FE012_04_POC_${imageKey}_IMAGE=([^\r\n]+)$").Groups[1].Value
        $digest = [regex]::Match($envText, "(?m)^FE012_04_POC_${imageKey}_IMAGE_DIGEST=(sha256:[0-9a-f]{64})$").Groups[1].Value
        $manifestKey = $imageKey.ToLowerInvariant() + '-image'
        if ($imageManifest -notmatch "(?m)^${manifestKey}=" + [regex]::Escape("${name}@${digest}") + '$') {
            Fail "${manifestKey} does not match .env.example"
        }
    }

    Assert-Manifest $stage

    # Package validation is also the release gate: static ZIP checks are not
    # sufficient unless this exact extracted candidate starts guacd and passes
    # the real Docker inspect/cleanup gate.
    $runtimeGatePath = Join-Path $stage 'tools/validate-package-runtime.ps1'
    $powershell = Get-Command powershell.exe -ErrorAction SilentlyContinue
    if ($null -eq $powershell) { Fail 'Windows PowerShell is required for the candidate runtime gate' }
    Invoke-NativeChecked -FilePath $powershell.Source -Arguments @(
        '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $runtimeGatePath,
        '-PackagePath', $package
    )
    Write-Output 'RESULT: PASS'
    Write-Output 'REASON: v0.5.5-rc3 verifies bidirectional filesystem metadata routing, guacd writable HOME contract, locked NLA catalog parameters, native single-member loopback ingress, strict package metadata/text, deterministic Compose assembly, four tagged-image archives, Manifest and POC JAR'
}
finally {
    if (Test-Path -LiteralPath $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
}
