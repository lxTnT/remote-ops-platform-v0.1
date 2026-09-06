[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
Import-Module (Join-Path $PSScriptRoot 'P2FrozenSource.psm1') -Force

$frozenSourceText = (Get-Content -Raw -LiteralPath (Join-Path $PSScriptRoot 'P2FrozenSource.psm1')).Replace("`r`n", "`n").Replace("`r", "`n")
$functionIndex = $frozenSourceText.IndexOf('function New-P2FrozenSourceContext')
$tryIndex = $frozenSourceText.IndexOf('    try {', $functionIndex)
$firstNewItemIndex = $frozenSourceText.IndexOf('New-Item', $functionIndex)
if ($functionIndex -lt 0 -or $tryIndex -lt 0 -or $firstNewItemIndex -lt $tryIndex) {
    throw 'frozen source context creation must own all New-Item operations inside try'
}
foreach ($contract in @(
        '$rootCreated = $false',
        '$contextCreated = $false',
        '$archiveCreated = $false',
        '$markerCreated = $false',
        '$ownershipTransferred = $false',
        'p2-frozen-source-context-v1',
        'ReparsePoint',
        '[IO.FileMode]::CreateNew',
        '[IO.FileShare]::None',
        'Assert-P2FrozenSourceDirectorySafe',
        'Expand-Archive -LiteralPath $archive -DestinationPath $context -ErrorAction Stop',
        'if ($rootCreated -and -not $ownershipTransferred)',
        'BLOCKED_CODE=FROZEN_SOURCE_CONTEXT_CLEANUP_FAILED'
    )) {
    if (-not $frozenSourceText.Contains($contract)) {
        throw "frozen source ownership/cleanup contract is missing: $contract"
    }
}

$root = Join-Path ([IO.Path]::GetTempPath()) ('p2-frozen-source-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $root | Out-Null
try {
    git -C $root init --quiet
    git -C $root config user.email 'test@example.invalid'
    git -C $root config user.name 'P2 Test'
    [IO.File]::WriteAllText((Join-Path $root 'tracked.txt'), 'one', [Text.Encoding]::ASCII)
    git -C $root add tracked.txt
    git -C $root commit --quiet -m first
    $first = (git -C $root rev-parse HEAD).Trim()
    Assert-P2FrozenSource -Repository $root -SourceCommit $first

    [IO.File]::WriteAllText((Join-Path $root 'tracked.txt'), 'two', [Text.Encoding]::ASCII)
    git -C $root add tracked.txt
    git -C $root commit --quiet -m second
    $second = (git -C $root rev-parse HEAD).Trim()

    $failed = $false
    try { Assert-P2FrozenSource -Repository $root -SourceCommit $first }
    catch { $failed = $_.Exception.Message -like '*HEAD does not match SourceCommit*' }
    if (-not $failed) { throw 'non-HEAD SourceCommit was accepted' }

    [IO.File]::WriteAllText((Join-Path $root 'tracked.txt'), 'dirty', [Text.Encoding]::ASCII)
    $failed = $false
    try { Assert-P2FrozenSource -Repository $root -SourceCommit $second }
    catch { $failed = $_.Exception.Message -like '*package-related worktree changes*' }
    if (-not $failed) { throw 'dirty tracked source was accepted' }
    git -C $root checkout --quiet -- tracked.txt

    [IO.File]::WriteAllText((Join-Path $root 'untracked.txt'), 'dirty', [Text.Encoding]::ASCII)
    $failed = $false
    try { Assert-P2FrozenSource -Repository $root -SourceCommit $second }
    catch { $failed = $_.Exception.Message -like '*package-related worktree changes*' }
    if (-not $failed) { throw 'dirty untracked source was accepted' }
    Remove-Item -LiteralPath (Join-Path $root 'untracked.txt')

    New-Item -ItemType Directory -Path (Join-Path $root '.agents'), (Join-Path $root 'evidence') | Out-Null
    [IO.File]::WriteAllText((Join-Path $root '.agents/local.txt'), 'local', [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $root 'evidence/local.txt'), 'local', [Text.Encoding]::ASCII)
    [IO.File]::WriteAllText((Join-Path $root 'skills-lock.json'), '{}', [Text.Encoding]::ASCII)
    Assert-P2FrozenSource -Repository $root -SourceCommit $second

    $frozen = New-P2FrozenSourceContext -Repository $root -SourceCommit $second
    try {
        if ([IO.File]::ReadAllText((Join-Path $frozen.context 'tracked.txt')) -ne 'two') {
            throw 'frozen context was not extracted from SourceCommit'
        }
        if (Test-Path -LiteralPath (Join-Path $frozen.context '.agents/local.txt')) {
            throw 'local excluded metadata leaked into frozen context'
        }
    }
    finally { Remove-Item -LiteralPath $frozen.root -Recurse -Force }

    $builder = [IO.File]::ReadAllText((Join-Path $PSScriptRoot 'build-p2-003-offline-images.ps1'))
    if ([regex]::Matches($builder, 'New-P2FrozenSourceContext').Count -lt 2) {
        throw 'online and offline-rebase paths are not both sourced from git archive'
    }
    if ($builder -match "'--load',\`$repo\)") {
        throw 'online build still uses the mutable repository root as its Docker context'
    }

    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: frozen source commit and worktree boundary'
}
finally {
    Remove-Item -LiteralPath $root -Recurse -Force
}
