[CmdletBinding()]
param([string]$ReportPath = '')

$ErrorActionPreference = 'Stop'
$builder = Join-Path $PSScriptRoot 'build-fe009-production-jar.ps1'
$digest = 'maven@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4'
$legacy = 'maven:remote-ops-offline-b595d844'
$fixed = 'maven:remote-ops-offline-b595d844-amd64-eafcdbd2'
$legacyId = 'sha256:9f6afe3614000e4d676585f3e64d26235788709a34d1189e086a5c5abcf8da09'
$fixedId = 'sha256:eafcdbd2dc380e5f960eeea462612a735f70509c64ddabc8afc0a778f136722d'
$source = '7f55dab7c954662547ac59b9bad7291404c7f505'

function New-InspectFixture([string]$Id, [string]$Os = 'linux', [string]$Arch = 'amd64', [object]$Digests = $null) {
    return @{ Id = $Id; Os = $Os; Architecture = $Arch; RepoDigests = $Digests }
}

# Only responses are faked. The complete production builder runs its own
# HEAD/clean gate and selector. Successful selection stops at the fake run;
# no native Docker, volume, Maven, JAR creation or validator is invoked.
function git {
    $global:LASTEXITCODE = 0
    if (@($args) -contains 'rev-parse') { return $global:Fe009SelectionCase.Head }
    if (@($args) -contains 'status') {
        if ($global:Fe009SelectionCase.Dirty) {
            if ($global:Fe009SelectionCase.Dirty -is [string]) { return $global:Fe009SelectionCase.Dirty }
            return ' M gateway/guacamole-extension/production/pom.xml'
        }
        return
    }
    throw 'Unexpected fake git command'
}
function docker {
    $a = @($args)
    [void]$global:Fe009SelectionCalls.Add(($a -join ' '))
    if ($a[0] -eq 'image' -and $a[1] -eq 'inspect') {
        $reference = [string]$a[2]
        $global:LASTEXITCODE = 1
        if (-not $global:Fe009SelectionCase.Images.ContainsKey($reference)) {
            return "Error response from daemon: No such image: $reference"
        }
        $response = $global:Fe009SelectionCase.Images[$reference]
        if ($response.ContainsKey('Failure')) { return $response.Failure }
        $global:LASTEXITCODE = 0
        if ($response.ContainsKey('Raw')) { return $response.Raw }
        $digestJson = 'null'
        if ($null -ne $response.RepoDigests) { $digestJson = ConvertTo-Json -InputObject $response.RepoDigests -Compress }
        return ((ConvertTo-Json -InputObject $response.Id -Compress) + '|' +
            (ConvertTo-Json -InputObject $response.Os -Compress) + '|' +
            (ConvertTo-Json -InputObject $response.Architecture -Compress) + '|' +
            $digestJson)
    }
    if ($a[0] -eq 'volume' -and $a[1] -eq 'inspect') { $global:LASTEXITCODE = 0; return }
    if ($a[0] -eq 'run') { $global:LASTEXITCODE = 17; return }
    throw 'Forbidden or unexpected fake Docker command'
}

$cases = @(
    @{ Name = 'digest'; Images = @{ $digest = (New-InspectFixture $fixedId 'linux' 'amd64' @($digest)) }; Selected = $digest; Branch = 'DIGEST'; Id = $fixedId },
    @{ Name = 'legacy'; Images = @{ $legacy = (New-InspectFixture $legacyId) }; Selected = $legacy; Branch = 'LEGACY_OFFLINE'; Id = $legacyId },
    @{ Name = 'fixed-amd64'; Images = @{ $fixed = (New-InspectFixture $fixedId) }; Selected = $fixed; Branch = 'FIXED_AMD64_OFFLINE'; Id = $fixedId },
    @{ Name = 'none'; Images = @{}; Error = 'refusing implicit pull' },
    @{ Name = 'wrong-digest-no-fallback'; Images = @{ $digest = (New-InspectFixture $fixedId 'linux' 'amd64' @('maven@sha256:' + ('a' * 64))); $fixed = (New-InspectFixture $fixedId) }; Error = 'digest could not be verified'; MaxInspects = 1 },
    @{ Name = 'wrong-legacy-no-fallback'; Images = @{ $legacy = (New-InspectFixture $fixedId); $fixed = (New-InspectFixture $fixedId) }; Error = 'Offline-imported Docker Maven image ID'; MaxInspects = 2 },
    @{ Name = 'fixed-wrong-full-id'; Images = @{ $fixed = (New-InspectFixture $legacyId) }; Error = 'offline Maven image identity' },
    @{ Name = 'fixed-same-prefix-different-full-id'; Images = @{ $fixed = (New-InspectFixture ($fixedId.Substring(0, $fixedId.Length - 1) + '0')) }; Error = 'offline Maven image identity' },
    @{ Name = 'fixed-truncated-id'; Images = @{ $fixed = (New-InspectFixture 'sha256:eafcdbd2') }; Error = 'inspect response is malformed' },
    @{ Name = 'fixed-arm64'; Images = @{ $fixed = (New-InspectFixture $fixedId 'linux' 'arm64') }; Error = 'offline Maven image identity' },
    @{ Name = 'fixed-windows'; Images = @{ $fixed = (New-InspectFixture $fixedId 'windows' 'amd64') }; Error = 'offline Maven image identity' },
    @{ Name = 'fixed-malformed'; Images = @{ $fixed = @{ Raw = 'not-json-fields' } }; Error = 'inspect response is malformed' },
    @{ Name = 'fixed-malformed-platform-field'; Images = @{ $fixed = @{ Raw = ('"' + $fixedId + '"|["linux"]|"amd64"|null') } }; Error = 'inspect response is malformed' },
    @{ Name = 'fixed-inspect-failure'; Images = @{ $fixed = @{ Failure = 'permission denied' } }; Error = 'image inspect failed' },
    @{ Name = 'digest-inspect-failure-no-fallback'; Images = @{ $digest = @{ Failure = 'daemon unavailable' }; $fixed = (New-InspectFixture $fixedId) }; Error = 'image inspect failed'; MaxInspects = 1 },
    @{ Name = 'legacy-malformed-no-fallback'; Images = @{ $legacy = @{ Raw = 'broken' }; $fixed = (New-InspectFixture $fixedId) }; Error = 'inspect response is malformed'; MaxInspects = 2 },
    @{ Name = 'dirty-source'; Images = @{ $fixed = (New-InspectFixture $fixedId) }; Dirty = $true; Error = 'Frozen worktree must be clean'; MaxInspects = 0 },
    @{ Name = 'untracked-source'; Images = @{ $fixed = (New-InspectFixture $fixedId) }; Dirty = '?? gateway/guacamole-extension/production/.fe009-build-contract-test.java'; Error = 'Frozen worktree must be clean'; MaxInspects = 0 },
    @{ Name = 'source-mismatch'; Images = @{ $fixed = (New-InspectFixture $fixedId) }; RequestedSource = ('a' * 40); Error = 'SourceCommit must equal frozen HEAD'; MaxInspects = 0 },
    @{ Name = 'invalid-head'; Images = @{ $fixed = (New-InspectFixture $fixedId) }; Head = 'invalid'; Error = 'Unable to resolve frozen HEAD'; MaxInspects = 0 }
)
$results = @()
try {
    foreach ($case in $cases) {
        if (-not $case.ContainsKey('Head')) { $case.Head = $source }
        if (-not $case.ContainsKey('RequestedSource')) { $case.RequestedSource = $source }
        $global:Fe009SelectionCase = $case
        $global:Fe009SelectionCalls = New-Object Collections.ArrayList
        $captured = New-Object Collections.ArrayList
        $failure = ''
        try { & $builder -SourceCommit $case.RequestedSource | ForEach-Object { [void]$captured.Add([string]$_) } }
        catch { $failure = $_.Exception.Message }
        $output = @($captured) -join "`n"
        $inspects = @($global:Fe009SelectionCalls | Where-Object { $_ -like 'image inspect *' })
        $mutations = @($global:Fe009SelectionCalls | Where-Object { $_ -notlike 'image inspect *' })
        if ($case.ContainsKey('Selected')) {
            if ($failure -ne 'Docker Maven production JAR build failed' -or
                $output -notmatch [regex]::Escape("MAVEN_IMAGE_REFERENCE=$($case.Selected)") -or
                $output -notmatch [regex]::Escape("MAVEN_IMAGE_ID=$($case.Id)") -or
                $output -notmatch [regex]::Escape("MAVEN_IMAGE_SELECTION=$($case.Branch)")) { throw "Selection failed: $($case.Name) / $failure" }
            if ($mutations.Count -ne 2 -or $mutations[0] -notlike 'volume inspect *' -or
                $mutations[1] -notmatch [regex]::Escape("run --rm --platform linux/amd64 --network none") -or
                $mutations[1] -notmatch [regex]::Escape("$($case.Selected) mvn -o -B -q -Dremoteops.sourceCommit=$source -Djar.forceCreation=true clean test package")) {
                throw "Original offline execution changed: $($case.Name)"
            }
        }
        elseif ($failure -notmatch [regex]::Escape($case.Error) -or $mutations.Count -ne 0 -or $output -match 'MAVEN_IMAGE_SELECTION=') {
            throw "Rejection failed before mutation: $($case.Name) / $failure"
        }
        if ($case.ContainsKey('MaxInspects') -and $inspects.Count -ne $case.MaxInspects) { throw "Rejected candidate was skipped: $($case.Name)" }
        $results += [pscustomobject]@{ Case = $case.Name; Passed = $true; Inspects = $inspects.Count; FakeMutationCalls = $mutations.Count; NativeDockerExecuted = $false }
    }
}
finally {
    Remove-Variable Fe009SelectionCase, Fe009SelectionCalls -Scope Global
}
if (-not [string]::IsNullOrWhiteSpace($ReportPath)) {
    [IO.File]::WriteAllText($ReportPath, (($results | ConvertTo-Json -Depth 5) + "`n"), (New-Object Text.UTF8Encoding($false)))
}
Write-Output "CHECK: production Maven selection cases=$($results.Count) PASS; no native Docker/build"
Write-Output 'RESULT: PASS'
