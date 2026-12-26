[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ZipPath,
    [string]$SourcePackagePath,
    [string]$SourceManifestPath
)

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'P2ImageProvenance.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2PackageEnv.psm1') -Force
Import-Module (Join-Path $PSScriptRoot 'P2ArtifactIdentity.psm1') -Force
Add-Type -AssemblyName System.IO.Compression
Add-Type -AssemblyName System.IO.Compression.FileSystem
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$zip = (Resolve-Path -LiteralPath $ZipPath).Path
$isFe009Package = $false
$isFe011Package = $false
$isFe012Package = $false
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('delivery-package-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null

function Get-PackageFiles {
    param([string]$Root)
    return @(Get-ChildItem -LiteralPath $Root -Recurse -File | ForEach-Object {
        [pscustomobject]@{
            File = $_
            Relative = $_.FullName.Substring($Root.Length + 1).Replace('\', '/')
        }
    })
}

function Assert-PackageManifestSha {
    param([object[]]$PackageFiles)
    $manifestFiles = @($PackageFiles | Where-Object { $_.Relative -eq 'MANIFEST-SHA256.txt' })
    if ($manifestFiles.Count -ne 1) { throw 'Delivery ZIP MANIFEST-SHA256 validation failed' }
    $declared = @{}
    $manifestUtf8 = New-Object Text.UTF8Encoding($false, $true)
    try { $manifestLines = [IO.File]::ReadAllLines($manifestFiles[0].File.FullName, $manifestUtf8) }
    catch { throw 'Delivery ZIP MANIFEST-SHA256 validation failed' }
    foreach ($line in @($manifestLines)) {
        if ($line -notmatch '^([0-9a-fA-F]{64})  ([^/][^\\]*)$') {
            throw 'Delivery ZIP MANIFEST-SHA256 validation failed'
        }
        $relative = $Matches[2]
        if ($relative -match '(^|/)\.\.(/|$)' -or $relative -match '\\' -or $declared.ContainsKey($relative)) {
            throw 'Delivery ZIP MANIFEST-SHA256 validation failed'
        }
        $declared[$relative] = $Matches[1].ToLowerInvariant()
    }
    $actualFiles = @($PackageFiles | Where-Object { $_.Relative -ne 'MANIFEST-SHA256.txt' })
    if ($declared.Count -ne $actualFiles.Count) { throw 'Delivery ZIP MANIFEST-SHA256 validation failed' }
    foreach ($item in $actualFiles) {
        if (-not $declared.ContainsKey($item.Relative)) { throw 'Delivery ZIP MANIFEST-SHA256 validation failed' }
        $actualHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $item.File.FullName).Hash.ToLowerInvariant()
        if ($actualHash -ne $declared[$item.Relative]) { throw 'Delivery ZIP MANIFEST-SHA256 validation failed' }
    }
}

function Assert-Utf8LfManifest {
    param([object]$ManifestFile)
    $bytes = [IO.File]::ReadAllBytes($ManifestFile.File.FullName)
    if ($bytes.Length -ge 3 -and $bytes[0] -eq 0xef -and $bytes[1] -eq 0xbb -and $bytes[2] -eq 0xbf) {
        throw 'Delivery ZIP MANIFEST-SHA256 must be UTF-8 without BOM'
    }
    for ($index = 1; $index -lt $bytes.Length; $index++) {
        if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
            throw 'Delivery ZIP contains CRLF MANIFEST-SHA256.txt'
        }
    }
    $strictUtf8 = New-Object Text.UTF8Encoding($false, $true)
    try { $null = $strictUtf8.GetString($bytes) }
    catch { throw 'Delivery ZIP MANIFEST-SHA256 must be valid UTF-8' }
}

function Assert-NoSensitivePackageContent {
    param([object[]]$PackageFiles)
    $sensitiveFilePattern = '(^|/)(\.env$|.*\.(pem|key|p12|pfx|jks|crt|cer)$|.*(secret|credential|private-key|id_rsa).*)'
    if (@($PackageFiles | Where-Object { $_.Relative -match $sensitiveFilePattern }).Count -gt 0) {
        throw 'Delivery ZIP contains sensitive file or content'
    }
    $textExtensions = @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template', '.json', '.properties', '.xml', '.md', '.txt', '.sql', '.py', '.ts', '.tsx', '.js', '.jsx', '.java', '.vue', '.toml', '.ini', '.html', '.css')
    $secretKeyPattern = 'ACCESS_TOKEN|REFRESH_TOKEN|API_KEY|PRIVATE_KEY|PROXMOX_API_TOKEN|MYSQL_ROOT_PASSWORD|MYSQL_PASSWORD|TOKEN|SECRET|PASSWORD'
    $quotedSecretPattern = '(?im)(?:^|[\s"''])(' + $secretKeyPattern + ')(?:"|\s)*[:=]\s*(["''])([A-Za-z0-9._~+/=-]{16,})\2'
    $bareSecretPattern = '(?im)(?:^|[\s"''])(' + $secretKeyPattern + ')(?:"|\s)*[:=]\s*([A-Za-z0-9_~+/=-]{16,})(?=$|[\s#;,])'
    $placeholderPattern = '(?i)^(test|example|placeholder|redacted|change[-_ ]?me|dummy|fake|synthetic|ignored|should[-_ ]?not[-_ ]?return|none|admin[-_ ]?password|operator[-_ ]?password|authorization[-_ ]?code[-_ ]?secret|gateway[-_ ]?secret|control[-_ ]?secret|event[-_ ]?secret|extension[-_ ]?secret|secret[-_ ]?redacted|secret[-_ ]?mapping|password[-_ ]?policy)$'
    $quotedSecretPattern = '(?im)(?:^|[\s"''])(ACCESS_TOKEN|REFRESH_TOKEN|API_KEY|PRIVATE_KEY|PROXMOX_API_TOKEN|MYSQL_ROOT_PASSWORD|MYSQL_PASSWORD|TOKEN|SECRET|PASSWORD)(?:"|\s)*[:=]\s*(["''])([^"''\r\n]{16,})\2'
    $bareSecretPattern = '(?im)(?:^|[\s"''])(ACCESS_TOKEN|REFRESH_TOKEN|API_KEY|PRIVATE_KEY|PROXMOX_API_TOKEN|MYSQL_ROOT_PASSWORD|MYSQL_PASSWORD|TOKEN|SECRET|PASSWORD)(?:"|\s)*[:=]\s*([^\r\n\s#;,"'']{16,})(?=$|[\s#;,])'
    $controlledTestPathPattern = '(^|/)(source-tree/)?(backend|gateway)/tests/|(^|/)(source-tree/)?frontend/.+\.(test|spec)\.|(^|/)(source-tree/)?tools/test-'
    $controlledTestPlaceholderPattern = '(?i)^(should-not-return|gateway-secret-test-01|control-secret-test-02|event-secret-test-03|extension-secret-test-04|admin-password|operator-password|Admin-Password-123!|Operator-Password-123!|Wrong-Password-123!|New-Admin-Password-456!|Strong-Password-123!|authorization-code-secret|synthetic-secret|synthetic-secret-mapping|secret-redacted|base-redacted|not-a-real-secret|do-not-expose-other|do-not-expose|sqlite://ignored|S3cret:=\\\\value!)$'
    $codeReferenceExtensions = @('.py', '.ts', '.tsx', '.js', '.jsx', '.java', '.vue')
    foreach ($item in $PackageFiles) {
        $isTextCandidate = $item.File.Extension -in $textExtensions -or $item.File.Name -like '*.env.example' -or $item.File.Name -like 'Dockerfile*' -or [string]::IsNullOrWhiteSpace($item.File.Extension)
        $bytes = [IO.File]::ReadAllBytes($item.File.FullName)
        $binary = $false
        $probeLength = [Math]::Min($bytes.Length, 4096)
        for ($index = 0; $index -lt $probeLength; $index++) {
            if ($bytes[$index] -eq 0) { $binary = $true; break }
        }
        if (-not $isTextCandidate -and $binary) { continue }
        try {
            $strictUtf8 = New-Object Text.UTF8Encoding($false, $true)
            $text = $strictUtf8.GetString($bytes)
        } catch {
            if ($isTextCandidate) { throw 'SENSITIVE_SCAN_DECODE_FAILED' }
            continue
        }
        if ($text -match '-----BEGIN [A-Z ]*PRIVATE KEY-----') {
            throw 'Delivery ZIP contains sensitive file or content'
        }
        $secretMatches = @([regex]::Matches($text, $quotedSecretPattern)) + @([regex]::Matches($text, $bareSecretPattern))
        foreach ($match in $secretMatches) {
            $value = if ($match.Groups.Count -gt 3 -and $match.Groups[3].Success) { $match.Groups[3].Value } else { $match.Groups[2].Value }
            $isQuotedValue = $match.Groups.Count -gt 3 -and $match.Groups[3].Success
            # The production Java settings resolver is the only approved
            # multiline call form. Its bare-scan capture stops before the
            # first comma/semicolon; allow only an unquoted *_PROPERTY/*_ENV
            # identifier in a Java source file and never a quoted/literal
            # value. Restricting this to Java prevents a configuration file
            # (or another source language) from disguising a literal as a
            # resolver call.
            $isVariableReference = $value -match '^\$\{[A-Za-z_][A-Za-z0-9_]*\}$' -or
                (-not $isQuotedValue -and $item.File.Extension -eq '.java' -and $value -match '^setting\([A-Za-z_][A-Za-z0-9_.]*(?:_PROPERTY|_ENV)(?:,|\))?$')
            $dotCount = @($value.ToCharArray() | Where-Object { $_ -eq '.' }).Count
            $isCodeReference = -not $isQuotedValue -and $item.File.Extension -in $codeReferenceExtensions -and $dotCount -eq 1 -and $value -match '^[A-Za-z_][A-Za-z0-9_]*\.[A-Za-z_][A-Za-z0-9_]*$'
            if (-not $isVariableReference -and -not $isCodeReference -and $value -notmatch $placeholderPattern -and -not ($item.Relative -match $controlledTestPathPattern -and $value -match $controlledTestPlaceholderPattern)) {
                throw 'Delivery ZIP contains sensitive file or content'
            }
        }
    }
}

function Assert-ExtensionJarSourceCommit {
    param([string]$JarPath, [string]$SourceCommit)
    $archive = $null
    try {
        $archive = [IO.Compression.ZipFile]::OpenRead($JarPath)
        $manifestEntry = @($archive.Entries | Where-Object { $_.FullName -ieq 'META-INF/MANIFEST.MF' })
        if ($manifestEntry.Count -ne 1) { throw 'Guacamole extension JAR source commit binding is invalid' }
        $reader = New-Object IO.StreamReader($manifestEntry[0].Open(), [Text.Encoding]::UTF8)
        try { $manifestText = $reader.ReadToEnd() } finally { $reader.Dispose() }
        $matches = [regex]::Matches($manifestText, '(?im)^RemoteOps-Source-Commit:\s*([0-9a-f]{40})\s*$')
        if ($matches.Count -ne 1 -or $matches[0].Groups[1].Value -ne $SourceCommit) {
            throw 'Guacamole extension JAR source commit binding is invalid'
        }
    }
    catch [System.IO.InvalidDataException] {
        throw 'Guacamole extension JAR source commit binding is invalid'
    }
    finally {
        if ($null -ne $archive) { $archive.Dispose() }
    }
}

function Get-ExactJsonProperty {
    param([object]$Document, [string]$Name)
    $properties = @($Document.PSObject.Properties | Where-Object { $_.Name -ceq $Name })
    if ($properties.Count -ne 1) { return $null }
    return $properties[0].Value
}

function Assert-ApprovedRollbackSnapshot {
    param([string]$Path)
    try { $document = Get-Content -Raw -LiteralPath $Path | ConvertFrom-Json }
    catch { throw 'FE-012 approved rollback snapshot must be valid JSON' }
    $requiredProperties = @(
        'schema', 'result', 'approved_by', 'approved_at_utc',
        'file_name', 'source_commit', 'package_sha256', 'manifest_sha256'
    )
    $actualProperties = @($document.PSObject.Properties | ForEach-Object { $_.Name })
    if (@(Compare-Object $requiredProperties $actualProperties -CaseSensitive).Count -ne 0) {
        throw 'FE-012 approved rollback snapshot properties are invalid'
    }
    $approvedAtUtc = [string](Get-ExactJsonProperty $document 'approved_at_utc')
    $parsedApprovalTime = [DateTimeOffset]::MinValue
    $validApprovalTime = $approvedAtUtc -match '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,7})?Z$' -and
        [DateTimeOffset]::TryParse(
            $approvedAtUtc,
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]::AssumeUniversal -bor [Globalization.DateTimeStyles]::AdjustToUniversal,
            [ref]$parsedApprovalTime
        )
    $valid =
        [String]::Equals([string](Get-ExactJsonProperty $document 'schema'), 'fe012-approved-rollback-v1', [StringComparison]::Ordinal) -and
        [String]::Equals([string](Get-ExactJsonProperty $document 'result'), 'PASS', [StringComparison]::Ordinal) -and
        [String]::Equals([string](Get-ExactJsonProperty $document 'approved_by'), 'PROJECT_MANAGER', [StringComparison]::Ordinal) -and
        $validApprovalTime -and
        [String]::Equals([string](Get-ExactJsonProperty $document 'file_name'), 'FE-012-remote-ops-v0.9.0-r5.zip', [StringComparison]::Ordinal) -and
        [string](Get-ExactJsonProperty $document 'source_commit') -cmatch '^[0-9a-f]{40}$' -and
        [string](Get-ExactJsonProperty $document 'package_sha256') -cmatch '^[0-9a-f]{64}$' -and
        [string](Get-ExactJsonProperty $document 'manifest_sha256') -cmatch '^[0-9a-f]{64}$'
    if (-not $valid) { throw 'FE-012 approved rollback snapshot identity or approval fields are invalid' }
    return $document
}

function Assert-FlatV2Package {
    param(
        [object[]]$PackageFiles,
        [string]$Root,
        [string]$Repository
    )
    $versionFile = @($PackageFiles | Where-Object { $_.Relative -eq 'VERSION.json' })
    if ($versionFile.Count -ne 1) { throw 'flat-v2 package must contain exactly one VERSION.json' }
    try { $version = Get-Content -Raw -LiteralPath $versionFile[0].File.FullName | ConvertFrom-Json }
    catch { throw 'flat-v2 VERSION.json is invalid' }
    if ($version.schema_version -ne 2 -or $version.layout -cne 'flat-v2' -or
        [string]$version.product_version -notmatch '^v[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$' -or
        [string]$version.source_commit -notmatch '^[0-9a-f]{40}$' -or
        [string]$version.source_manifest_digest -notmatch '^[0-9a-f]{64}$' -or
        [string]$version.source_tree_digest -notmatch '^[0-9a-f]{64}$' -or
        [string]$version.source_archive_digest -notmatch '^[0-9a-f]{64}$') {
        throw 'flat-v2 VERSION.json contract is invalid'
    }
    $sourceFiles = @($PackageFiles | Where-Object { $_.Relative -eq 'SOURCE-COMMIT.txt' })
    if ($sourceFiles.Count -ne 1 -or (Get-Content -Raw -LiteralPath $sourceFiles[0].File.FullName).Trim() -cne [string]$version.source_commit) {
        throw 'flat-v2 SOURCE-COMMIT binding is invalid'
    }
    if ($null -eq $version.required_db_schemas -or @($version.required_db_schemas).Count -lt 1) {
        throw 'flat-v2 VERSION.json is missing derived DB schema contract'
    }
    $expectedMaterials = @(
        'scripts/remoteops',
        'scripts/runtime-layout.py',
        'scripts/layout_common.sh',
        'scripts/app-entrypoint.sh',
        'scripts/gateway-entrypoint.sh',
        'scripts/guacamole-entrypoint.sh',
        'scripts/runtime-env.sh',
        'scripts/ubuntu-preflight.sh',
        'scripts/ubuntu-deploy.sh',
        'scripts/ubuntu-validate.sh',
        'scripts/fe012-21-contract-preflight.sh',
        'scripts/p2-003e-precheck.sh',
        'scripts/p2-003e-record-readiness.sh',
        'scripts/proxmox-refresh-control.sh',
        'scripts/proxmox-refresh-env.py',
        'scripts/verify-guacamole-catalog-binding.sh',
        'scripts/validate-extension-jar.sh',
        'scripts/bind-extension-jar.sh',
        'scripts/rollback.sh',
        'scripts/validate-image-provenance.sh',
        'scripts/validate-network-policy.py',
        'scripts/validate-browser-origin.py',
        'scripts/validate-nginx-browser.py',
        'scripts/validate-egress-evidence.sh',
        'scripts/runtime_release/__init__.py',
        'scripts/runtime_release/core.py',
        'scripts/runtime_release/layout.py',
        'scripts/runtime_release/material.py',
        'scripts/runtime_release/config.py',
        'scripts/runtime_release/config_continuation.py',
        'scripts/runtime_release/c2_shared.py',
        'scripts/runtime_release/c2_config.py',
        'scripts/runtime_release/c2_producer.py',
        'scripts/runtime_release/schema_native.py',
        'scripts/runtime_release/schema_transition.py',
        'scripts/runtime_release/source_material.py',
        'scripts/runtime_release/registration_source.py',
        'scripts/runtime_release/catalog_inventory.py',
        'scripts/runtime_release/locks.py',
        'scripts/runtime_release/owner.py',
        'scripts/runtime_release/operations.py',
        'scripts/runtime_release/application.py',
        'scripts/runtime_release/legacy.py',
        'scripts/runtime_release/cli.py',
        'templates/docker-compose.yml',
        'templates/.env.example',
        'Dockerfile.app',
        'Dockerfile.gateway',
        'nginx/README.md',
        'nginx/remote-ops-p2-003-http.conf.template',
        'nginx/remote-ops-p2-003.conf.template'
    ) | Sort-Object
    # Preserve the exact received 0025 freezes. New feature materials use a
    # separately enumerated closure; neither branch trusts the supplied list.
    $hasStaticProfile = @($version.PSObject.Properties.Name) -ccontains 'static_materials_profile'
    $backendSchemas = @($version.required_db_schemas | Where-Object { $_.service -ceq 'backend' })
    $legacy25 = ([string]$version.source_commit -cin @(
        '717538c9295cf525e7b9d0d679accbbc199860a7',
        '0d7fa3399c70799ebfd35daea284826e55264d05'
    )) -and (-not $hasStaticProfile) -and $backendSchemas.Count -eq 1 -and @($backendSchemas[0].heads).Count -eq 1 -and
        [string]$backendSchemas[0].heads[0] -ceq '20261016_0025'
    if (-not $legacy25) {
        $expectedMaterials = @($expectedMaterials + @(
            'scripts/resource-onboarding-install.sh',
            'scripts/p2-003e-generate-catalog.py',
            'scripts/runtime_release/onboarding.py',
            'scripts/runtime_release/onboarding_service.py',
            'scripts/runtime_release/onboarding_contract.py',
            'scripts/runtime_release/schema_versions.py',
            'systemd/remote-ops-resource-onboarding.service'
        ) | Sort-Object)
    }
    if ($hasStaticProfile) {
        if ($version.static_materials_profile -isnot [string] -or
            $version.static_materials_profile -cnotin @('flat-v2-deploy-confirm-v1','flat-v2-artifacts-v2','flat-v2-off-worker-v1','flat-v2-vm-power-v1','flat-v2-asset-store-v1','flat-v2-https-v1','flat-v2-sealed-v1')) {
            throw 'flat-v2 VERSION static material profile is invalid'
        }
        $expectedMaterials = @($expectedMaterials + 'scripts/runtime_release/deploy_confirmation.py' | Sort-Object)
        if ($version.static_materials_profile -cin @('flat-v2-artifacts-v2','flat-v2-off-worker-v1','flat-v2-vm-power-v1','flat-v2-asset-store-v1','flat-v2-https-v1','flat-v2-sealed-v1')) {
            $expectedMaterials = @($expectedMaterials + @('scripts/runtime_release/artifact_proof.py','artifact-revocations.json') | Sort-Object)
        }
        if ($version.static_materials_profile -cin @('flat-v2-https-v1','flat-v2-sealed-v1')) {
            $expectedMaterials = @($expectedMaterials + @('scripts/runtime_release/https_store.py','scripts/runtime_release/https_ingress.py','scripts/runtime_release/https_service.py','systemd/remote-ops-https.service') | Sort-Object)
        }
        if ($version.static_materials_profile -cin @('flat-v2-asset-store-v1','flat-v2-https-v1','flat-v2-sealed-v1')) {
            $expectedMaterials = @($expectedMaterials + 'scripts/runtime_release/asset_store.py' | Sort-Object)
        }
        if ($version.static_materials_profile -cin @('flat-v2-vm-power-v1','flat-v2-asset-store-v1','flat-v2-https-v1','flat-v2-sealed-v1')) {
            $expectedMaterials = @($expectedMaterials + @('scripts/vm-power-service.py','templates/vm-power-compose.yml','systemd/remote-ops-vm-power@.service') | Sort-Object)
        }
        if ($version.static_materials_profile -cin @('flat-v2-off-worker-v1','flat-v2-vm-power-v1','flat-v2-asset-store-v1','flat-v2-https-v1','flat-v2-sealed-v1')) {
            $expectedMaterials = @($expectedMaterials + 'scripts/runtime_release/off_worker.py' | Sort-Object)
        }
    }
    $actualMaterials = @($version.static_materials | ForEach-Object { [string]$_ } | Sort-Object)
    $actualRoles = @($version.static_material_roles | ForEach-Object { [string]$_ } | Sort-Object)
    if (($actualMaterials -join "`n") -cne ($expectedMaterials -join "`n") -or
        ($actualRoles -join "`n") -cne ($expectedMaterials -join "`n")) {
        throw 'flat-v2 VERSION static material closure is invalid'
    }
    foreach ($required in @('RELEASE-NOTES.md', 'templates/.env.example', 'offline-images/PACKAGE-PROVENANCE.txt') + $expectedMaterials) {
        if (@($PackageFiles | Where-Object { $_.Relative -ceq $required }).Count -ne 1) {
            throw "flat-v2 package is missing $required"
        }
    }
    $provenance = @($PackageFiles | Where-Object { $_.Relative -ceq 'offline-images/PACKAGE-PROVENANCE.txt' })
    $expectedProvenance = "source_commit=$([string]$version.source_commit)`n"
    if ($provenance.Count -ne 1 -or [Text.Encoding]::UTF8.GetString([IO.File]::ReadAllBytes($provenance[0].File.FullName)) -cne $expectedProvenance) {
        throw 'flat-v2 package provenance is invalid'
    }
    $manifestFiles = @($PackageFiles | Where-Object { $_.Relative -eq 'offline-images/MANIFEST.json' })
    if ($manifestFiles.Count -ne 1) { throw 'flat-v2 image Manifest is missing' }
    $imageManifest = Get-Content -Raw -LiteralPath $manifestFiles[0].File.FullName | ConvertFrom-Json
    Assert-P2ImageManifest -Entries @($imageManifest) -SourceCommit ([string]$version.source_commit) `
        -ArchiveRoot $manifestFiles[0].File.DirectoryName -GitRepository $Repository
    $jar = @($PackageFiles | Where-Object { $_.Relative -eq 'extensions/remote-ops-guacamole.jar' })
    $sidecar = @($PackageFiles | Where-Object { $_.Relative -eq 'extensions/remote-ops-guacamole.jar.sha256' })
    if ($jar.Count -ne 1 -or $sidecar.Count -ne 1) { throw 'flat-v2 extension JAR material is incomplete' }
    $declared = ((Get-Content -Raw -LiteralPath $sidecar[0].File.FullName).Trim() -split '\s+')[0].ToLowerInvariant()
    $actual = (Get-FileHash -Algorithm SHA256 -LiteralPath $jar[0].File.FullName).Hash.ToLowerInvariant()
    if ($declared -ne $actual) { throw 'flat-v2 extension JAR checksum mismatch' }
    $jarSource = [string]$version.source_commit
    $hasArtifactProof = @($version.PSObject.Properties.Name) -ccontains 'artifact_manifest'
    if ($hasArtifactProof) {
        $artifactHelper = Join-Path $Repository 'tools/runtime_release/artifact_proof.py'
        if (-not (Test-Path -LiteralPath $artifactHelper -PathType Leaf)) { throw 'trusted artifact proof helper missing' }
        $python = (Get-Command python3,python -ErrorAction SilentlyContinue | Select-Object -First 1).Source
        if (-not $python) { throw 'artifact proof Python unavailable' }
        $origin = @(& $python -I -B $artifactHelper --root $Root --role guacamole-extension-jar 2>&1)
        if ($LASTEXITCODE -ne 0 -or $origin.Count -ne 1 -or [string]$origin[0] -cnotmatch '^[0-9a-f]{40}$') { throw 'artifact proof rejected' }
        $jarSource = [string]$origin[0]
    }
    Assert-ExtensionJarSourceCommit -JarPath $jar[0].File.FullName -SourceCommit $jarSource
    # Same complete flat material set as the host reader. A manifested extra
    # file is not permission to extend the static/runtime dependency closure.
    $expectedFiles = @($expectedMaterials + @(
        'VERSION.json', 'RELEASE-NOTES.md', 'SOURCE-COMMIT.txt', 'MANIFEST-SHA256.txt',
        'offline-images/MANIFEST.json', 'offline-images/MANIFEST.sha256',
        'offline-images/ARCHIVES.sha256', 'offline-images/SOURCE-COMMIT.txt',
        'offline-images/PACKAGE-PROVENANCE.txt', 'extensions/remote-ops-guacamole.jar',
        'extensions/remote-ops-guacamole.jar.sha256'
    ) + @($imageManifest | ForEach-Object { 'offline-images/' + [string]$_.archive }))
    if ($hasArtifactProof) { $expectedFiles += 'ARTIFACT-MANIFEST-V2.json' }
    if (@($PackageFiles | Where-Object { $_.Relative -ceq 'extensions/remote-ops-guacamole.jar.validation.json' }).Count -eq 1) {
        $expectedFiles += 'extensions/remote-ops-guacamole.jar.validation.json'
    }
    $actualFiles = @($PackageFiles | ForEach-Object { [string]$_.Relative } | Sort-Object)
    if (($actualFiles -join "`n") -cne (@($expectedFiles | Sort-Object) -join "`n")) {
        throw 'flat-v2 package static file set is invalid'
    }
}

try {
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp
    $textFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf', '.ps1', '.template') -or $_.Name -like '*.env.example' -or $_.Name -like 'Dockerfile*'
    })
    $rootManifest = Join-Path $tmp 'MANIFEST-SHA256.txt'
    $rootManifestFile = Get-Item -LiteralPath $rootManifest -ErrorAction SilentlyContinue
    if ($null -eq $rootManifestFile) { throw 'Delivery ZIP MANIFEST-SHA256 validation failed' }
    Assert-Utf8LfManifest ([pscustomobject]@{ File = $rootManifestFile })
    $crlfFiles = @()
    foreach ($textFile in $textFiles) {
        $bytes = [System.IO.File]::ReadAllBytes($textFile.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                $crlfFiles += $textFile.FullName
                break
            }
        }
    }
    if ($crlfFiles.Count -gt 0) {
        throw "Delivery ZIP contains CRLF deployment text files: $($crlfFiles -join ', ')"
    }
    $nestedZips = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '*.zip')
    if ($nestedZips.Count -gt 0) {
        throw "Delivery ZIP contains nested ZIP files: $($nestedZips.FullName -join ', ')"
    }

    $packageFiles = Get-PackageFiles -Root $tmp
    Assert-PackageManifestSha -PackageFiles $packageFiles
    Assert-NoSensitivePackageContent -PackageFiles $packageFiles

    $flatV2Version = @($packageFiles | Where-Object { $_.Relative -eq 'VERSION.json' })
    if ($flatV2Version.Count -eq 1) {
        Assert-FlatV2Package -PackageFiles $packageFiles -Root $tmp -Repository $repoRoot
        Write-Output 'RESULT: PASS'
        Write-Output 'LAYOUT=flat-v2'
        Write-Output 'MATERIAL_STATUS=MATERIAL_READY'
        Write-Output 'CRLF_DEPLOYMENT_TEXT_FILE_COUNT=0'
        Write-Output 'NESTED_ZIP_COUNT=0'
        return
    }

    $readmeFiles = @($packageFiles | Where-Object { $_.Relative -eq 'P2-003-DELIVERY-README.md' })
    if ($readmeFiles.Count -ne 1) { throw 'Delivery ZIP must contain exactly one delivery README' }
    $readme = $readmeFiles[0]
    $readmeText = Get-Content -Raw -LiteralPath $readme.File.FullName
    $fe009PathSignal = @($packageFiles | Where-Object {
        $_.Relative -match '^docs/(tasks|development|reports)/FE-009A-' -or
        $_.Relative -match '^docs/(tasks|development|reports)/FE-009B-' -or
        $_.Relative -match '^docs/(tasks|development|reports)/FE-009C-' -or
        $_.Relative -match '^docs/(tasks|development|reports)/FE-009-' -or
        $_.Relative -match '^docs/adr/ADR-00(58|60|61|62|64)-'
    }).Count -gt 0
    $fe009Marker = $readmeText -match '(?im)^ReleaseFamily:\s*FE-009\s*$'
    $fe012PathSignal = @($packageFiles | Where-Object {
        $_.Relative -match '^docs/(tasks|development|reports)/FE-012-' -or
        $_.Relative -match '^docs/adr/ADR-00(66|67)-'
    }).Count -gt 0
    $fe012Marker = $readmeText -match '(?im)^ReleaseFamily:\s*FE-012\s*$'
    if ($fe009PathSignal -and -not $fe009Marker -and -not $fe012Marker) { throw 'FE-009 package metadata is missing' }
    $isFe009Package = $fe009Marker
    if ($isFe009Package -and $readmeText -notmatch '(?im)^Package-Version:\s*0\.7\.0-r3\s*$') {
        throw 'FE-009 package version must be 0.7.0-r3'
    }
    $fe011PathSignal = @($packageFiles | Where-Object {
        $_.Relative -match '^docs/(tasks|development|reports)/FE-011-' -or
        $_.Relative -match '^docs/adr/ADR-0065-'
    }).Count -gt 0
    $fe011Marker = $readmeText -match '(?im)^ReleaseFamily:\s*FE-011\s*$'
    if ($fe011PathSignal -and -not $fe011Marker -and -not $fe012Marker) { throw 'FE-011 package metadata is missing' }
    $isFe011Package = $fe011Marker
    if ($isFe011Package -and $readmeText -notmatch '(?im)^Package-Version:\s*0\.8\.0-r2\s*$') {
        throw 'FE-011 package version must be 0.8.0-r2'
    }
    if ($fe012PathSignal -and -not $fe012Marker) { throw 'FE-012 package metadata is missing' }
    $isFe012Package = $fe012Marker
    $fe012ReleaseRole = ''
    $fe012Version = ''
    if ($isFe012Package) {
        $versionMatches = [regex]::Matches($readmeText, '(?im)^Package-Version:\s*([^\s]+)\s*$')
        $roleMatches = [regex]::Matches($readmeText, '(?im)^Release-Role:\s*([^\s]+)\s*$')
        if ($versionMatches.Count -ne 1 -or $roleMatches.Count -ne 1) {
            throw 'FE-012 package must contain exactly one Package-Version and Release-Role'
        }
        $fe012Version = $versionMatches[0].Groups[1].Value
        $fe012ReleaseRole = $roleMatches[0].Groups[1].Value
        $validFe012Contract =
            ($fe012ReleaseRole -ceq 'ROLLBACK_BASELINE' -and $fe012Version -ceq '0.9.0-r5') -or
            ($fe012ReleaseRole -ceq 'CONTROLLED_RELEASE' -and $fe012Version -ceq '0.9.0-r6')
        if (-not $validFe012Contract) {
            throw 'FE-012 package Release-Role and Package-Version are invalid or mismatched'
        }
        $expectedFe012FileName = if ($fe012ReleaseRole -ceq 'ROLLBACK_BASELINE') {
            'FE-012-remote-ops-v0.9.0-r5.zip'
        }
        else {
            'FE-012-remote-ops-v0.9.0-r6.zip'
        }
        if (-not [String]::Equals([IO.Path]::GetFileName($zip), $expectedFe012FileName, [StringComparison]::Ordinal)) {
            throw "FE-012 package file name must be $expectedFe012FileName"
        }
    }

    $forbiddenProjectDocs = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | Where-Object {
        $_.FullName.Substring($tmp.Length + 1).Replace('\', '/') -like 'docs/project/*'
    })
    if ($forbiddenProjectDocs.Count -gt 0) {
        throw "Delivery ZIP contains forbidden docs/project files: $($forbiddenProjectDocs.Name -join ', ')"
    }

    if ($isFe009Package) {
        $forbiddenFe009 = @($packageFiles | Where-Object {
            $_.Relative -match '^evidence/' -or
            $_.Relative -match '^docs/(project|knowledge-base)/' -or
            $_.Relative -match '^docs/(tasks|development|reports)/FE-00[4-8]' -or
            $_.Relative -match '^docs/(tasks|development)/P2-003' -or
            $_.Relative -match '^docs/(tasks|development|reports)/FE-010' -or
            $_.Relative -match '^docs/adr/ADR-0059-' -or
            $_.Relative -match '^docs/development/FE-009-'
        })
        if ($forbiddenFe009.Count -gt 0) {
            throw "FE-009 package contains excluded historical/FE-010 entries: $($forbiddenFe009.Relative -join ', ')"
        }

        $requiredFe009 = @(
            'docs/tasks/FE-009A-*.md',
            'docs/tasks/FE-009B-*.md',
            'docs/tasks/FE-009C-*.md',
            'docs/adr/ADR-0061-*.md',
            'docs/adr/ADR-0062-*.md',
            'docs/adr/ADR-0064-*.md',
            'docs/reports/FE-009A-*.md',
            'docs/reports/FE-009B-*.md',
            'docs/reports/FE-009C-*.md',
            'docs/development/FE-009A-*.md',
            'docs/development/FE-009B-*.md',
            'docs/tasks/FE-009-*.md',
            'docs/reports/FE-009-*.md',
            'docs/adr/ADR-0058-*.md',
            'docs/adr/ADR-0060-*.md',
            'P2-003-DELIVERY-README.md'
        )
        foreach ($pattern in $requiredFe009) {
            $matches = @($packageFiles | Where-Object {
                $candidate = $_.Relative
                $candidate -like $pattern
            })
            if ($matches.Count -ne 1) {
                throw "FE-009 package must contain exactly one $pattern (found $($matches.Count))"
            }
        }
        if ($readmeText -notmatch 'FE-009C-.{1,96}\.md first; it is the only FE-009C company entry' -or
            $readmeText -notmatch 'FE-009 controlled pilot' -or
            $readmeText -notmatch 'FE-010.*not included') {
            throw 'FE-009 package README must identify the FE-009C manual as the only entry and exclude FE-010'
        }
        $currentDocs = @(
            'docs/tasks/FE-009C-*.md',
            'docs/adr/ADR-0061-*.md',
            'docs/adr/ADR-0062-*.md',
            'docs/adr/ADR-0064-*.md',
            'docs/reports/FE-009C-*.md',
            'docs/development/FE-009C-*.md'
        )
        foreach ($pattern in $currentDocs) {
            $matches = @($packageFiles | Where-Object { $_.Relative -like $pattern })
            $expectedCount = if ($pattern -eq 'docs/development/FE-009C-*.md') { 3 } else { 1 }
            if ($matches.Count -ne $expectedCount) {
                throw "FE-009 package current FE-009C document must be unique: $pattern (found $($matches.Count))"
            }
        }
        $currentManuals = @($packageFiles | Where-Object {
            $_.Relative -like 'docs/development/FE-009C-*.md' -and
            (Get-Content -Raw -LiteralPath $_.File.FullName) -match 'FE009C_COMPANY_ENTRY=YES'
        })
        if ($currentManuals.Count -ne 1) {
            throw 'FE-009 package must contain exactly one FE-009C company entry manual'
        }
        if (@($packageFiles | Where-Object { $_.Relative -like 'docs/development/FE-009-*.md' }).Count -ne 0) {
            throw 'old FE-009 company runbook must not be packaged as a current execution entry'
        }
    }

    if ($isFe011Package) {
        foreach ($required in @(
            'docs/tasks/FE-011-R2-*.md',
            'docs/tasks/FE-011-*.md',
            'docs/adr/ADR-0065-*.md',
            'docs/development/FE-011-*.md'
        )) {
            $matches = @($packageFiles | Where-Object { $_.Relative -like $required })
            if ($matches.Count -lt 1) { throw "FE-011 package is missing $required" }
        }
        $fe011Guides = @($packageFiles | Where-Object {
            $_.Relative -like 'docs/development/FE-011-*.md' -and
            (Get-Content -Raw -LiteralPath $_.File.FullName) -match 'FE009C_DEDICATED_REFRESH'
        })
        if ($fe011Guides.Count -ne 1) {
            throw 'FE-011 package must contain exactly one cumulative FE-009C company guide'
        }
        $guideText = Get-Content -Raw -LiteralPath $fe011Guides[0].File.FullName
        foreach ($marker in @('LOGIN_LAYOUT_MATRIX', 'FE009C_POOL_REFRESH_CAP', 'ROLLBACK_TARGET')) {
            if ($guideText -notmatch [regex]::Escape($marker)) {
                throw "FE-011 cumulative company guide is missing $marker"
            }
        }
    }

    if ($isFe012Package) {
        $forbiddenFe012 = @($packageFiles | Where-Object {
            $_.Relative -match '^deploy/p2-003/fe012-04-poc(?:/|$)' -or
            $_.Relative -match '^gateway/app/poc(?:/|$)' -or
            $_.Relative -match '^gateway/tests/.*poc' -or
            $_.Relative -match '^gateway/guacamole-extension/poc(?:/|$)' -or
            $_.Relative -match '^gateway/guacamole-extension/production/.*/poc(?:/|$)' -or
            $_.Relative -match '^gateway/guacamole-extension/production/.*/.*poc.*$' -or
            $_.Relative -match '^deploy/p2-003/offline-images/.*poc.*' -or
            $_.Relative -match '^extensions/.*poc.*\.(jar|sha256)$'
        })
        if ($forbiddenFe012.Count -gt 0) {
            throw "FE-012 package contains excluded POC entries: $($forbiddenFe012.Relative -join ', ')"
        }

        $fe012TaskFiles = @($packageFiles | Where-Object { $_.Relative -like 'docs/tasks/FE-012-*.md' })
        if ($fe012TaskFiles.Count -lt 1) { throw 'FE-012 package must contain at least one FE-012 task document' }
        $deliveryExtractors = @($packageFiles | Where-Object {
            $_.Relative -ceq 'deploy/p2-003/scripts/extract-delivery-package.py'
        })
        if ($deliveryExtractors.Count -ne 1) {
            throw 'FE-012 package must contain exactly one safe UTF-8 delivery extractor'
        }
        foreach ($required in @(
            'docs/tasks/FE-012-05-*.md',
            'docs/tasks/FE-012-10-v0.9.0-r2*.md',
            'docs/tasks/FE-012-11-v0.9.0-r3*.md',
            'docs/tasks/FE-012-12-v0.9.0-r3*.md',
            'docs/adr/ADR-0066-*.md',
            'docs/adr/ADR-0067-*.md',
            'docs/reports/FE-012-*.md'
        )) {
            $matches = @($packageFiles | Where-Object { $_.Relative -like $required })
            if ($required -eq 'docs/reports/FE-012-*.md') {
                if ($matches.Count -lt 1) { throw "FE-012 package must contain at least one $required" }
                continue
            }
            if ($matches.Count -ne 1) { throw "FE-012 package must contain exactly one $required (found $($matches.Count))" }
        }
        $entryMarker = if ($fe012ReleaseRole -ceq 'ROLLBACK_BASELINE') {
            'FE012_ROLLBACK_ENTRY=YES'
        }
        else {
            'FE012_COMPANY_ENTRY=YES'
        }
        $fe012Guides = @($packageFiles | Where-Object {
            $_.Relative -like 'docs/development/FE-012-*.md' -and
            (Get-Content -Raw -LiteralPath $_.File.FullName) -match ('(?m)^' + [regex]::Escape($entryMarker) + '\r?$')
        })
        if ($fe012Guides.Count -ne 1) {
            throw "FE-012 package must contain exactly one $entryMarker entry"
        }
        $oppositeEntryMarker = if ($fe012ReleaseRole -ceq 'ROLLBACK_BASELINE') {
            'FE012_COMPANY_ENTRY=YES'
        }
        else {
            'FE012_ROLLBACK_ENTRY=YES'
        }
        $oppositeGuides = @($packageFiles | Where-Object {
            $_.Relative -like 'docs/development/FE-012-*.md' -and
            (Get-Content -Raw -LiteralPath $_.File.FullName) -match ('(?m)^' + [regex]::Escape($oppositeEntryMarker) + '\r?$')
        })
        if ($oppositeGuides.Count -ne 0) {
            throw "FE-012 package must not contain the opposite $oppositeEntryMarker entry"
        }
        $fe012GuideText = Get-Content -Raw -LiteralPath $fe012Guides[0].File.FullName
        if ($fe012GuideText -notmatch ('(?m)^RELEASE_ROLE=' + [regex]::Escape($fe012ReleaseRole) + '\r?$')) {
            throw 'FE-012 entry manual RELEASE_ROLE does not match the package'
        }
        if ($fe012ReleaseRole -ceq 'ROLLBACK_BASELINE') {
            if ($fe012GuideText -notmatch '(?m)^ROLLBACK_TARGET=BLOCKED\r?$') {
                throw 'FE-012 rollback-baseline manual must freeze ROLLBACK_TARGET=BLOCKED'
            }
            if ($readmeText -notmatch '(?im)^Formal-Trial-Candidate:\s*NO\s*$' -or
                $readmeText -notmatch 'only an approved rollback-baseline candidate' -or
                @($packageFiles | Where-Object { $_.Relative -eq 'release/APPROVED-ROLLBACK.json' }).Count -ne 0) {
                throw 'FE-012 rollback-baseline package must not claim formal trial status or contain approval evidence'
            }
        }
        else {
            foreach ($marker in @(
                'TRANSFER_ID_UNIQUE',
                'TRANSFER_AUDIT_PAIRING',
                'TRANSFER_STATUS_RECOVERY',
                'TRANSFER_DENIAL_ATTRIBUTION',
                'OLD_MONITOR_ISOLATION',
                'EXPIRY_WORKER_PVE_EGRESS',
                'EXPIRY_REFRESH_BUDGET',
                'EXPIRY_DEDICATED_REUSE',
                'EXPIRY_POOL_REUSE',
                'PVE_ERROR_FAIL_CLOSED',
                'TSCLIENT_DRIVE_NAME',
                'RDPDR_FILESYSTEM_OPEN',
                'TSCLIENT_READ',
                'TSCLIENT_WRITE',
                'UPLOAD_ONLY_RDPDR',
                'BOTH_RDPDR'
            )) {
                $fieldPattern = '(?m)^' + [regex]::Escape($marker) + '=PASS\|FAIL\|PENDING\r?$'
                if ($fe012GuideText -notmatch $fieldPattern) {
                    throw "FE-012 cumulative company guide has missing or invalid $marker field"
                }
            }
            $rollbackSnapshots = @($packageFiles | Where-Object { $_.Relative -eq 'release/APPROVED-ROLLBACK.json' })
            if ($rollbackSnapshots.Count -ne 1) {
                throw 'FE-012 controlled release must contain exactly one approved rollback snapshot'
            }
            $rollbackSnapshot = Assert-ApprovedRollbackSnapshot -Path $rollbackSnapshots[0].File.FullName
            $rollbackGuideFields = [ordered]@{
                ROLLBACK_TARGET_PACKAGE = [string](Get-ExactJsonProperty $rollbackSnapshot 'file_name')
                ROLLBACK_TARGET_SOURCE_COMMIT = [string](Get-ExactJsonProperty $rollbackSnapshot 'source_commit')
                ROLLBACK_TARGET_PACKAGE_SHA256 = [string](Get-ExactJsonProperty $rollbackSnapshot 'package_sha256')
                ROLLBACK_TARGET_MANIFEST_SHA256 = [string](Get-ExactJsonProperty $rollbackSnapshot 'manifest_sha256')
            }
            foreach ($field in $rollbackGuideFields.GetEnumerator()) {
                $pattern = '(?m)^' + [regex]::Escape([string]$field.Key) + '=' + [regex]::Escape([string]$field.Value) + '\r?$'
                if ($fe012GuideText -notmatch $pattern) {
                    throw "FE-012 controlled-release manual does not match approved rollback $($field.Key)"
                }
            }
            if ($readmeText -notmatch '(?im)^Formal-Trial-Candidate:\s*YES\s*$') {
                throw 'FE-012 controlled release README must identify formal trial status'
            }
        }
        if ($readmeText -notmatch ('Execution entry: read (?:docs/development/)?FE-012-.*\.md first; it is the only FE-012 ' + [regex]::Escape($fe012ReleaseRole) + ' entry') -or
            $readmeText -notmatch 'FE-012-04 POC is not included') {
            throw 'FE-012 package README must identify its role entry and exclude FE-012-04 POC'
        }

        # FE-012 is the cumulative trial release.  Keep the earlier validated
        # FE-009C and FE-011 documents in the package, while their markers are
        # represented by the single FE-012 README family marker above.
        foreach ($required in @(
            'docs/tasks/FE-009A-*.md',
            'docs/tasks/FE-009B-*.md',
            'docs/tasks/FE-009C-*.md',
            'docs/adr/ADR-0061-*.md',
            'docs/adr/ADR-0062-*.md',
            'docs/adr/ADR-0064-*.md',
            'docs/development/FE-009C-*.md',
            'docs/tasks/FE-011-*.md',
            'docs/adr/ADR-0065-*.md',
            'docs/development/FE-011-*.md'
        )) {
            $matches = @($packageFiles | Where-Object { $_.Relative -like $required })
            if ($matches.Count -lt 1) { throw "FE-012 cumulative package is missing $required" }
        }
    }

    $sourceFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'SOURCE-COMMIT.txt')
    if ($sourceFiles.Count -lt 1) { throw 'Delivery ZIP must contain SOURCE-COMMIT.txt' }
    $sourceCommits = @($sourceFiles | ForEach-Object { (Get-Content -Raw -LiteralPath $_.FullName).Trim() })
    if (@($sourceCommits | Where-Object { $_ -notmatch '^[0-9a-fA-F]{40}$' }).Count -gt 0) {
        throw 'Every SOURCE-COMMIT.txt must contain a full Git SHA'
    }
    $sourceCommit = [string]$sourceCommits[0]
    if (@($sourceCommits | Where-Object { $_ -ne $sourceCommit }).Count -gt 0) {
        throw 'SOURCE-COMMIT.txt values are inconsistent'
    }

    $manifestV2Files = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'MANIFEST-v2.json')
    if ($manifestV2Files.Count -gt 1) { throw 'Delivery ZIP must contain at most one Manifest v2' }
    $manifestV2Result = 'LEGACY_SKIPPED'
    if ($manifestV2Files.Count -eq 1) {
        $v2Result = Assert-P2ArtifactManifestV2 -ManifestPath $manifestV2Files[0].FullName -Repository $repoRoot -ReleaseCommit $sourceCommit -PackageRoot $tmp -SourcePackagePath $SourcePackagePath -SourceManifestPath $SourceManifestPath
        $manifestV2Result = [string]$v2Result.result
    }

    $manifestFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter 'MANIFEST.json')
    if ($manifestFiles.Count -ne 1) { throw 'Delivery ZIP must contain exactly one image MANIFEST.json' }
    $imageManifest = Get-Content -Raw -LiteralPath $manifestFiles[0].FullName | ConvertFrom-Json
    Assert-P2ImageManifest -Entries @($imageManifest) -SourceCommit $sourceCommit `
        -ArchiveRoot $manifestFiles[0].DirectoryName -GitRepository $repoRoot
    $envFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '.env.example')
    if ($envFiles.Count -ne 1) { throw 'Delivery ZIP must contain exactly one .env.example' }
    Assert-P2PackageEnvImageManifest -EnvPath $envFiles[0].FullName -Entries @($imageManifest)

    $jarFiles = @($packageFiles | Where-Object { $_.Relative -eq 'extensions/remote-ops-guacamole.jar' })
    $jarHashFiles = @($packageFiles | Where-Object { $_.Relative -eq 'extensions/remote-ops-guacamole.jar.sha256' })
    $unexpectedJarFiles = @($packageFiles | Where-Object {
        $_.File.Name -in @('remote-ops-guacamole.jar', 'remote-ops-guacamole.jar.sha256') -and
        $_.Relative -notin @('extensions/remote-ops-guacamole.jar', 'extensions/remote-ops-guacamole.jar.sha256')
    })
    if ($jarFiles.Count -ne 1 -or $jarHashFiles.Count -ne 1) {
        throw 'Delivery ZIP must contain the extension JAR and its SHA-256 file under extensions/'
    }
    if ($unexpectedJarFiles.Count -gt 0) {
        throw 'Delivery ZIP contains an extension JAR outside the current package extensions directory'
    }
    $declaredJarHash = ((Get-Content -Raw -LiteralPath $jarHashFiles[0].File.FullName).Trim() -split '\s+')[0].ToLowerInvariant()
    $actualJarHash = (Get-FileHash -Algorithm SHA256 -LiteralPath $jarFiles[0].File.FullName).Hash.ToLowerInvariant()
    if ($declaredJarHash -ne $actualJarHash) { throw 'Guacamole extension JAR checksum mismatch' }
    Assert-ExtensionJarSourceCommit -JarPath $jarFiles[0].File.FullName -SourceCommit $sourceCommit

    Write-Output "RESULT: PASS"
    Write-Output "DEPLOYMENT_TEXT_FILE_COUNT=$($textFiles.Count)"
    Write-Output 'MANIFEST_LF=PASS'
    Write-Output 'CRLF_DEPLOYMENT_TEXT_FILE_COUNT=0'
    Write-Output 'NESTED_ZIP_COUNT=0'
    Write-Output 'SOURCE_COMMIT_BINDING=PASS'
    Write-Output "MANIFEST_V2=$manifestV2Result"
    Write-Output "SOURCE_COMMIT_FILE_COUNT=$($sourceFiles.Count)"
    Write-Output 'EXTENSION_JAR_SHA256=PASS'
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force
}
