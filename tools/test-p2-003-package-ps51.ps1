[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$builder = Join-Path $PSScriptRoot 'build-p2-003-package.ps1'
$text = [IO.File]::ReadAllText($builder)

if (-not $text.Contains("Copy-DocsByPattern 'docs/development' 'P2-003F-*.md'")) {
    throw 'P2-003F company runbook is not selected through the ASCII-only unique matcher'
}
if (-not $text.Contains("Copy-DocsByPattern 'docs/development' 'FE-004-*.md' 'FE-004-r1*'")) {
    throw 'FE-004 authoritative runbook selection does not exclude the r1 pre-validation manual'
}
if (-not $text.Contains("Copy-TrackedFilesByPattern 'docs/tasks' 'FE-004*.md'")) {
    throw 'FE-004A/B task files are not selected through an ASCII-only tracked matcher'
}
if (-not $text.Contains("Copy-DocsByPattern 'docs/adr' 'ADR-0048-*.md'")) {
    throw 'ADR-0048 release lifecycle boundary is not included in the FE-004 package'
}
if (-not $text.Contains("Copy-DocsByPattern 'docs/adr' 'ADR-0049-*.md'")) {
    throw 'ADR-0049 FE-004C boundary is not included in the FE-004 package'
}
if (-not $text.Contains("Copy-DocsByPattern 'docs/development' 'FE-004C-*.md'")) {
    throw 'FE-004C company AI runbook is not included in the FE-004 package'
}
if ($text.Contains("Copy-TrackedFile 'docs/development/P2-003F-")) {
    throw 'P2-003F company runbook uses a source-level path literal'
}
if (-not $text.Contains("$path -notlike 'evidence/*'")) {
    throw 'local evidence is not excluded from package inputs'
}
if ($text.Contains('Get-Command pwsh')) {
    throw 'final ZIP validation is still optional when pwsh is unavailable'
}
if (-not $text.Contains('Publish-P2ValidatedPackage')) {
    throw 'package builder does not use the validated publish transaction'
}

$publishModule = Join-Path $PSScriptRoot 'P2PackagePublish.psm1'
if (-not (Test-Path -LiteralPath $publishModule -PathType Leaf)) {
    throw 'validated package publish module is missing'
}
Import-Module $publishModule -Force
$publishText = [IO.File]::ReadAllText($publishModule)
if (-not $publishText.Contains('& $validator -ZipPath $candidateZip')) {
    throw 'publish transaction does not validate the staged ZIP in the current PowerShell host'
}
$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('p2-package-publish-test-' + [guid]::NewGuid().ToString('N'))
$contentRoot = Join-Path $tempRoot 'content'
$outputRoot = Join-Path $tempRoot 'output'
New-Item -ItemType Directory -Path $contentRoot, $outputRoot | Out-Null
try {
    [IO.File]::WriteAllText((Join-Path $contentRoot 'payload.txt'), 'controlled', [Text.Encoding]::ASCII)
    $failingValidator = Join-Path $tempRoot 'fail-validator.ps1'
    [IO.File]::WriteAllText($failingValidator, "param([string]`$ZipPath)`r`nthrow 'injected validator failure'`r`n", [Text.Encoding]::ASCII)
    $failed = $false
    try {
        Publish-P2ValidatedPackage -ContentRoot $contentRoot -OutputRoot $outputRoot `
            -BundleName 'candidate.zip' -ValidatorPath $failingValidator | Out-Null
    }
    catch { $failed = $_.Exception.Message -like '*injected validator failure*' }
    if (-not $failed) { throw 'injected validator failure did not fail the publish transaction' }
    if (Test-Path -LiteralPath (Join-Path $outputRoot 'candidate.zip')) {
        throw 'validator failure left a final ZIP'
    }
    if (Test-Path -LiteralPath (Join-Path $outputRoot 'candidate.zip.sha256')) {
        throw 'validator failure left a final SHA file'
    }
    if (@(Get-ChildItem -LiteralPath $outputRoot -Force).Count -ne 0) {
        throw 'validator failure left transaction files in the final output directory'
    }

    $oldZip = Join-Path $outputRoot 'existing.zip'
    $oldSha = "$oldZip.sha256"
    [IO.File]::WriteAllText($oldZip, 'old-valid-zip', [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText($oldSha, 'old-valid-sha', [Text.Encoding]::ASCII)
    $failed = $false
    try {
        Publish-P2ValidatedPackage -ContentRoot $contentRoot -OutputRoot $outputRoot `
            -BundleName 'existing.zip' -ValidatorPath $failingValidator | Out-Null
    }
    catch { $failed = $_.Exception.Message -like '*already exists*' }
    if (-not $failed) { throw 'existing final package did not fail closed' }
    if ([IO.File]::ReadAllText($oldZip) -ne 'old-valid-zip' -or [IO.File]::ReadAllText($oldSha) -ne 'old-valid-sha') {
        throw 'existing final package was overwritten'
    }

    Remove-Item -LiteralPath $oldZip, $oldSha -Force
    $existingLock = Join-Path $outputRoot '.p2-003-package-publish.lock'
    [IO.File]::WriteAllText($existingLock, 'owned-by-another-transaction', [Text.Encoding]::ASCII)
    $failed = $false
    try {
        Publish-P2ValidatedPackage -ContentRoot $contentRoot -OutputRoot $outputRoot `
            -BundleName 'locked.zip' -ValidatorPath $failingValidator | Out-Null
    }
    catch { $failed = $_.Exception.Message -like '*another package publish transaction*' }
    if (-not $failed) { throw 'pre-existing publish lock did not fail closed' }
    if (-not (Test-Path -LiteralPath $existingLock -PathType Leaf) -or
        [IO.File]::ReadAllText($existingLock) -ne 'owned-by-another-transaction') {
        throw 'pre-existing publish lock was removed or modified'
    }
    foreach ($forbidden in @('locked.zip', 'locked.zip.sha256')) {
        if (Test-Path -LiteralPath (Join-Path $outputRoot $forbidden)) {
            throw "locked publish created a final artifact: $forbidden"
        }
    }
    $transactionDirectories = @(Get-ChildItem -LiteralPath $outputRoot -Force -Directory |
        Where-Object { $_.Name -like '.p2-003-package-stage-*' })
    if ($transactionDirectories.Count -ne 0) {
        throw 'locked publish created a transaction directory'
    }

    $portableContentRoot = Join-Path $tempRoot 'portable-content'
    $portableOutputRoot = Join-Path $tempRoot 'portable-output'
    New-Item -ItemType Directory -Path (Join-Path $portableContentRoot 'docs/development'), $portableOutputRoot | Out-Null
    [IO.File]::WriteAllText(
        (Join-Path $portableContentRoot 'docs/development/manual.md'),
        'portable',
        [Text.Encoding]::ASCII)
    $passingValidator = Join-Path $tempRoot 'pass-validator.ps1'
    [IO.File]::WriteAllText($passingValidator, "param([string]`$ZipPath)`r`nexit 0`r`n", [Text.Encoding]::ASCII)
    $portablePublished = Publish-P2ValidatedPackage -ContentRoot $portableContentRoot `
        -OutputRoot $portableOutputRoot -BundleName 'portable.zip' -ValidatorPath $passingValidator
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $portableArchive = [IO.Compression.ZipFile]::OpenRead($portablePublished.BundlePath)
    try {
        $portableEntries = @($portableArchive.Entries | ForEach-Object { $_.FullName })
    }
    finally {
        $portableArchive.Dispose()
    }
    if ($portableEntries -notcontains 'docs/development/manual.md') {
        throw 'published ZIP must use forward-slash entry names for Linux unzip'
    }
    if (@($portableEntries | Where-Object { $_.Contains('\') }).Count -ne 0) {
        throw 'published ZIP contains Windows backslash entry names'
    }
}
finally {
    if (Test-Path -LiteralPath $tempRoot) { Remove-Item -LiteralPath $tempRoot -Recurse -Force }
}

$matches = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs/development') -File |
    Where-Object { $_.Name -like 'P2-003F-*.md' })
if ($matches.Count -ne 1) {
    throw "Expected exactly one P2-003F development runbook; found $($matches.Count)"
}
$relative = $matches[0].FullName.Substring($repoRoot.Length + 1)
git -C $repoRoot ls-files --error-unmatch -- $relative | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'P2-003F development runbook is not tracked' }

$feRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs/development') -File |
    Where-Object { $_.Name -like 'FE-004-*.md' -and $_.Name -notlike 'FE-004-r1*' })
if ($feRunbooks.Count -ne 1) {
    throw "Expected exactly one FE-004 authoritative development runbook; found $($feRunbooks.Count)"
}
$feFollowUpRunbooks = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs/development') -File |
    Where-Object { $_.Name -like 'FE-004C-*.md' })
if ($feFollowUpRunbooks.Count -ne 1) {
    throw "Expected exactly one FE-004C company AI runbook; found $($feFollowUpRunbooks.Count)"
}
$feFollowUpRelative = $feFollowUpRunbooks[0].FullName.Substring($repoRoot.Length + 1)
git -C $repoRoot ls-files --error-unmatch -- $feFollowUpRelative | Out-Null
if ($LASTEXITCODE -ne 0) { throw 'FE-004C company AI runbook is not tracked' }
$feTasks = @(Get-ChildItem -LiteralPath (Join-Path $repoRoot 'docs/tasks') -File |
    Where-Object { $_.Name -like 'FE-004*.md' })
if ($feTasks.Count -lt 3) {
    throw "Expected FE-004, FE-004A and FE-004B task files; found $($feTasks.Count)"
}
foreach ($feFile in $feTasks) {
    $feRelative = $feFile.FullName.Substring($repoRoot.Length + 1)
    git -C $repoRoot ls-files --error-unmatch -- $feRelative | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "FE-004 task file is not tracked: $feRelative" }
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: Windows PowerShell 5.1 ASCII-only P2-003F runbook resolution'
