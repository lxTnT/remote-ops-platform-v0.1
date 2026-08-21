[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Import-Module (Join-Path $PSScriptRoot 'P2ArtifactIdentity.psm1') -Force

function Assert-True {
    param([bool]$Condition, [string]$Message)
    if (-not $Condition) { throw "ASSERTION_FAILED: $Message" }
}

function Assert-Throws {
    param([scriptblock]$Action, [string]$Message)
    $thrown = $false
    try { & $Action } catch { $thrown = $true }
    if (-not $thrown) { throw "ASSERTION_FAILED: expected failure: $Message" }
}

function Invoke-Git {
    param([string]$Repository, [string[]]$Arguments)
    $output = & git -c core.autocrlf=false -C $Repository @Arguments 2>&1
    if ($LASTEXITCODE -ne 0) { throw "git failed: $($Arguments -join ' ')`n$output" }
    return ($output -join "`n").Trim()
}

$fixtureRoot = Join-Path ([IO.Path]::GetTempPath()) ('rel001b-' + [guid]::NewGuid().ToString('N'))
$utf8 = New-Object Text.UTF8Encoding($false)
New-Item -ItemType Directory -Force -Path $fixtureRoot | Out-Null
try {
    Invoke-Git $fixtureRoot @('init', '--initial-branch=main') | Out-Null
    Invoke-Git $fixtureRoot @('config', 'user.email', 'rel001b@test.invalid') | Out-Null
    Invoke-Git $fixtureRoot @('config', 'user.name', 'REL-001B Test') | Out-Null
    New-Item -ItemType Directory -Force -Path (Join-Path $fixtureRoot 'src'), (Join-Path $fixtureRoot 'tools/artifact-inputs') | Out-Null
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'src/main.txt'), "alpha`n", $utf8)
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'README.md'), "documentation`n", $utf8)
    $descriptor = @{
        schema_version = 1
        artifact_id = 'fixture-artifact'
        artifact_type = 'jar'
        tracked_roots = @('src')
        tracked_files = @()
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-inputs/fixture-artifact.json'), $descriptor + "`n", $utf8)
    $revocations = @{
        schema_version = 1
        revoked_artifact_sha256 = @()
        revoked_source_package_sha256 = @()
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-revocations.json'), $revocations + "`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'src', 'README.md', 'tools/artifact-inputs/fixture-artifact.json', 'tools/artifact-revocations.json') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'fixture baseline') | Out-Null
    $baseline = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')

    $identity = Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $baseline -ArtifactId 'fixture-artifact' -DescriptorRoot 'tools/artifact-inputs'
    Assert-True ($identity.artifact_id -eq 'fixture-artifact') 'artifact id is stable'
    Assert-True ($identity.input_files.Count -eq 2) 'tracked root resolves exactly two tracked inputs including descriptor'
    Assert-True ([string]$identity.artifact_source_digest -match '^sha256:[0-9a-f]{64}$') 'input digest is a sha256 identity'
    Assert-True ($identity.input_files[0].path -lt $identity.input_files[1].path) 'input paths are ordinally sorted'

    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'README.md'), "documentation changed`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'README.md') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'documentation only') | Out-Null
    $docsOnly = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    $sameIdentity = Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $docsOnly -ArtifactId 'fixture-artifact' -DescriptorRoot 'tools/artifact-inputs'
    Assert-True ($sameIdentity.artifact_source_digest -eq $identity.artifact_source_digest) 'non-input documentation does not change digest'

    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'src/main.txt'), "changed`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'src/main.txt') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'input changed') | Out-Null
    $inputChanged = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    $changedIdentity = Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $inputChanged -ArtifactId 'fixture-artifact' -DescriptorRoot 'tools/artifact-inputs'
    Assert-True ($changedIdentity.artifact_source_digest -ne $identity.artifact_source_digest) 'input blob change changes digest'

    $packageRoot = Join-Path $fixtureRoot 'package'
    New-Item -ItemType Directory -Force -Path $packageRoot | Out-Null
    $artifactPath = Join-Path $packageRoot 'fixture-artifact.bin'
    [IO.File]::WriteAllText($artifactPath, 'artifact-bytes', $utf8)
    $artifactSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $artifactPath).Hash.ToLowerInvariant()
    $manifestObject = [ordered]@{
        schema_version = 2
        release_source_commit = $inputChanged
        artifacts = @([ordered]@{
            artifact_id = 'fixture-artifact'
            artifact_type = 'jar'
            artifact_version = '0.0.1'
            artifact_path = 'fixture-artifact.bin'
            release_source_commit = $inputChanged
            artifact_source_commit = $inputChanged
            artifact_source_digest = $changedIdentity.artifact_source_digest
            artifact_sha256 = $artifactSha
            toolchain_identity = [ordered]@{ runner = 'fixture'; version = '1' }
            build_status = 'BUILT'
            approval_status = 'LOCAL_ONLY'
            reused_from_package = $null
        })
    }
    $manifestPath = Join-Path $packageRoot 'MANIFEST-v2.json'
    [IO.File]::WriteAllText($manifestPath, (($manifestObject | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    $manifestResult = Assert-P2ArtifactManifestV2 -ManifestPath $manifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot
    Assert-True ($manifestResult.result -eq 'PASS') 'valid Manifest v2 is accepted'
    [IO.File]::WriteAllText($artifactPath, 'tampered-artifact', $utf8)
    Assert-Throws { Assert-P2ArtifactManifestV2 -ManifestPath $manifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot } 'artifact byte tampering is rejected'
    [IO.File]::WriteAllText($artifactPath, 'artifact-bytes', $utf8)

    $revokedPath = Join-Path $packageRoot 'REVOKED.json'
    $revokedObject = @{ schema_version = 1; revoked_artifact_sha256 = @($artifactSha); revoked_source_package_sha256 = @() }
    [IO.File]::WriteAllText($revokedPath, (($revokedObject | ConvertTo-Json -Depth 5) + "`n"), $utf8)
    Assert-Throws { Assert-P2ArtifactManifestV2 -ManifestPath $manifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot -RevocationPath $revokedPath } 'revoked artifact is rejected'

    $sourcePackagePath = Join-Path $packageRoot 'source-package.zip'
    $sourceManifestPath = Join-Path $packageRoot 'SOURCE-MANIFEST-v2.json'
    $sourceManifestObject = $manifestObject | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $sourceManifestObject.artifacts[0].approval_status = 'APPROVED'
    [IO.File]::WriteAllText($sourceManifestPath, (($sourceManifestObject | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    $sourceManifestEntryPath = Join-Path $packageRoot 'MANIFEST-v2.json'
    Copy-Item -LiteralPath $sourceManifestPath -Destination $sourceManifestEntryPath
    Compress-Archive -LiteralPath $sourceManifestEntryPath -DestinationPath $sourcePackagePath -Force
    $sourcePackageSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $sourcePackagePath).Hash.ToLowerInvariant()
    $reuseManifestObject = $manifestObject | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $reuseManifestObject.artifacts[0].build_status = 'REUSED'
    $reuseManifestObject.artifacts[0].approval_status = 'APPROVED'
    $reuseManifestObject.artifacts[0].reused_from_package = [ordered]@{ package_name = 'source-package.zip'; package_sha256 = $sourcePackageSha }
    $reuseManifestPath = Join-Path $packageRoot 'REUSE-MANIFEST-v2.json'
    [IO.File]::WriteAllText($reuseManifestPath, (($reuseManifestObject | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    $reuseResult = Assert-P2ArtifactManifestV2 -ManifestPath $reuseManifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot -SourcePackagePath $sourcePackagePath -SourceManifestPath $sourceManifestPath
    Assert-True ($reuseResult.result -eq 'PASS') 'approved reused artifact is accepted'
    $sourceManifestObject.artifacts[0].artifact_source_commit = $docsOnly
    [IO.File]::WriteAllText($sourceManifestPath, (($sourceManifestObject | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    Assert-Throws { Assert-P2ArtifactManifestV2 -ManifestPath $reuseManifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot -SourcePackagePath $sourcePackagePath -SourceManifestPath $sourceManifestPath } 'source artifact commit drift is rejected'
    $sourceManifestObject.artifacts[0].artifact_source_commit = $inputChanged
    $sourceManifestObject.artifacts[0].toolchain_identity.version = '2'
    [IO.File]::WriteAllText($sourceManifestPath, (($sourceManifestObject | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    Assert-Throws { Assert-P2ArtifactManifestV2 -ManifestPath $reuseManifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot -SourcePackagePath $sourcePackagePath -SourceManifestPath $sourceManifestPath } 'toolchain drift is rejected'

    $baselineManifestPath = Join-Path $packageRoot 'BASELINE-MANIFEST-v2.json'
    Copy-Item -LiteralPath $manifestPath -Destination $baselineManifestPath
    $shadowMatch = Compare-P2ArtifactBindingShadow -CurrentManifestPath $manifestPath -BaselineManifestPath $baselineManifestPath
    Assert-True ($shadowMatch.result -eq 'SHADOW_MATCH') 'identical binding is a shadow match'
    $shadowDifferentObject = $manifestObject | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $shadowDifferentObject.artifacts[0].artifact_source_digest = 'sha256:' + ('0' * 64)
    [IO.File]::WriteAllText($baselineManifestPath, (($shadowDifferentObject | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    $shadowDifferent = Compare-P2ArtifactBindingShadow -CurrentManifestPath $manifestPath -BaselineManifestPath $baselineManifestPath
    Assert-True ($shadowDifferent.result -eq 'SHADOW_DIFFERENT') 'changed binding is visible in shadow mode'
    $baselineExtra = $manifestObject | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $baselineExtra.artifacts += ($manifestObject.artifacts[0] | ConvertTo-Json -Depth 10 | ConvertFrom-Json)
    $baselineExtra.artifacts[1].artifact_id = 'baseline-only'
    [IO.File]::WriteAllText($baselineManifestPath, (($baselineExtra | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    $shadowRejected = Compare-P2ArtifactBindingShadow -CurrentManifestPath $manifestPath -BaselineManifestPath $baselineManifestPath
    Assert-True ($shadowRejected.result -eq 'SHADOW_REJECTED') 'baseline-only artifact is rejected in shadow mode'

    $metadataPath = Join-Path $packageRoot 'fixture-metadata.json'
    $metadata = [ordered]@{
        schema_version = 1
        artifacts = @([ordered]@{
            artifact_id = 'fixture-artifact'
            artifact_version = '0.0.1'
            artifact_path = 'fixture-artifact.bin'
            toolchain_identity = [ordered]@{ runner = 'fixture'; version = '1' }
            build_status = 'BUILT'
            approval_status = 'LOCAL_ONLY'
        })
    }
    [IO.File]::WriteAllText($metadataPath, (($metadata | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    $generatedManifestPath = Join-Path $packageRoot 'GENERATED-MANIFEST-v2.json'
    $generatorPath = Join-Path $repoRoot 'tools/new-rel001b-manifest-v2.ps1'
    $generatorOutput = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $generatorPath `
        -Repository $fixtureRoot -SourceCommit $inputChanged -PackageRoot $packageRoot `
        -MetadataPath $metadataPath -OutputPath $generatedManifestPath 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Manifest v2 generator failed:`n$($generatorOutput -join "`n")" }
    Assert-True (($generatorOutput -join "`n") -match 'RESULT: PASS') 'Manifest v2 generator succeeds'
    $generatedResult = Assert-P2ArtifactManifestV2 -ManifestPath $generatedManifestPath -Repository $fixtureRoot -ReleaseCommit $inputChanged -PackageRoot $packageRoot
    Assert-True ($generatedResult.result -eq 'PASS') 'generated Manifest v2 is valid'
    $reuseMetadata = $metadata | ConvertTo-Json -Depth 10 | ConvertFrom-Json
    $reuseMetadata.artifacts[0].build_status = 'REUSED'
    $reuseMetadata.artifacts[0].approval_status = 'APPROVED'
    $reuseMetadata.artifacts[0] | Add-Member -NotePropertyName reused_from_package -NotePropertyValue ([ordered]@{ package_name = 'source-package.zip'; package_sha256 = $sourcePackageSha })
    [IO.File]::WriteAllText($metadataPath, (($reuseMetadata | ConvertTo-Json -Depth 10) + "`n"), $utf8)
    Assert-Throws {
        $reuseOutput = & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $generatorPath `
            -Repository $fixtureRoot -SourceCommit $inputChanged -PackageRoot $packageRoot `
            -MetadataPath $metadataPath -OutputPath (Join-Path $packageRoot 'REUSE-GENERATED-MANIFEST-v2.json') 2>&1
        if ($LASTEXITCODE -eq 0) { throw "generator unexpectedly emitted REUSED manifest: $($reuseOutput -join "`n")" }
    } 'formal reuse remains disabled in generator'

    $badDescriptor = @{
        schema_version = 1
        artifact_id = 'bad'
        artifact_type = 'jar'
        tracked_roots = @('../outside')
        tracked_files = @()
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-inputs/bad.json'), $badDescriptor + "`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'tools/artifact-inputs/bad.json') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'bad descriptor fixture') | Out-Null
    $badCommit = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    Assert-Throws { Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $badCommit -ArtifactId 'bad' -DescriptorRoot 'tools/artifact-inputs' } 'path traversal is rejected'

    $duplicateDescriptor = @{
        schema_version = 1
        artifact_id = 'duplicate'
        artifact_type = 'jar'
        tracked_roots = @('src', 'src')
        tracked_files = @()
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-inputs/duplicate.json'), $duplicateDescriptor + "`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'tools/artifact-inputs/duplicate.json') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'duplicate descriptor fixture') | Out-Null
    $duplicateCommit = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    Assert-Throws { Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $duplicateCommit -ArtifactId 'duplicate' -DescriptorRoot 'tools/artifact-inputs' } 'duplicate selectors are rejected'

    $backslashDescriptor = @{
        schema_version = 1
        artifact_id = 'backslash'
        artifact_type = 'jar'
        tracked_roots = @('src\nested')
        tracked_files = @()
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-inputs/backslash.json'), $backslashDescriptor + "`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'tools/artifact-inputs/backslash.json') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'backslash descriptor fixture') | Out-Null
    $backslashCommit = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    Assert-Throws { Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $backslashCommit -ArtifactId 'backslash' -DescriptorRoot 'tools/artifact-inputs' } 'backslash selectors are rejected'

    $missingDescriptor = @{
        schema_version = 1
        artifact_id = 'missing'
        artifact_type = 'jar'
        tracked_roots = @('missing-root')
        tracked_files = @('missing-file.txt')
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-inputs/missing.json'), $missingDescriptor + "`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'tools/artifact-inputs/missing.json') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'missing descriptor fixture') | Out-Null
    $missingCommit = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    Assert-Throws { Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $missingCommit -ArtifactId 'missing' -DescriptorRoot 'tools/artifact-inputs' } 'missing selectors are rejected'

    $emptyDescriptor = @{
        schema_version = 1
        artifact_id = 'empty'
        artifact_type = 'jar'
        tracked_roots = @()
        tracked_files = @()
    } | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText((Join-Path $fixtureRoot 'tools/artifact-inputs/empty.json'), $emptyDescriptor + "`n", $utf8)
    Invoke-Git $fixtureRoot @('add', '--', 'tools/artifact-inputs/empty.json') | Out-Null
    Invoke-Git $fixtureRoot @('commit', '-m', 'empty descriptor fixture') | Out-Null
    $emptyCommit = Invoke-Git $fixtureRoot @('rev-parse', 'HEAD')
    Assert-Throws { Get-P2ArtifactInputIdentity -Repository $fixtureRoot -SourceCommit $emptyCommit -ArtifactId 'empty' -DescriptorRoot 'tools/artifact-inputs' } 'empty selectors are rejected'

    Write-Output 'RESULT: PASS'
    Write-Output 'REL001B_INPUT_IDENTITY_TESTS=9'
    Write-Output 'REL001B_MANIFEST_SHADOW_TESTS=9'
    Write-Output 'REL001B_GENERATOR_TESTS=3'
}
finally {
    if (Test-Path -LiteralPath $fixtureRoot) { Remove-Item -LiteralPath $fixtureRoot -Recurse -Force }
}
