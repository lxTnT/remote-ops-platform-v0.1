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
    Invoke-Git $fixtureRoot @('add', '--', 'src', 'README.md', 'tools/artifact-inputs/fixture-artifact.json') | Out-Null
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

    Write-Output 'RESULT: PASS'
    Write-Output 'REL001B_INPUT_IDENTITY_TESTS=5'
}
finally {
    if (Test-Path -LiteralPath $fixtureRoot) { Remove-Item -LiteralPath $fixtureRoot -Recurse -Force }
}
