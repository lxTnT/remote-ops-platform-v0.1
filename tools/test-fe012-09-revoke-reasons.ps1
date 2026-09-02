[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$fixturePath = Join-Path $repo 'gateway\contracts\revoke-reasons.json'

function Read-EnumValues([string]$Path, [string]$ClassName) {
    $content = Get-Content -Raw -Encoding UTF8 $Path
    $class = [regex]::Match(
        $content,
        '(?ms)^class\s+' + [regex]::Escape($ClassName) + '\b.*?(?=^class\s|\z)'
    )
    if (-not $class.Success) { throw "Enum class not found: $ClassName" }
    $values = @(
        [regex]::Matches(
            $class.Value,
            '(?m)^\s{4}[A-Z][A-Z0-9_]*\s*=\s*["'']([^"'']+)["'']\s*$'
        ) | ForEach-Object { $_.Groups[1].Value }
    )
    if ($values.Count -eq 0) { throw "Enum class has no literal values: $ClassName" }
    return $values
}

if (-not (Test-Path -LiteralPath $fixturePath -PathType Leaf)) {
    throw 'Versioned revoke-reason contract fixture is missing'
}
$fixture = Get-Content -Raw -Encoding UTF8 $fixturePath | ConvertFrom-Json
$expected = @($fixture.reasons)
if ($fixture.contract -ne 'remote-ops-guacamole-revoke-reason' -or $fixture.version -ne 'v1') {
    throw 'Revoke-reason fixture identity is invalid'
}
if ($expected.Count -eq 0 -or $expected.Count -ne (@($expected | Select-Object -Unique)).Count) {
    throw 'Revoke-reason fixture must contain a non-empty unique set'
}

$gatewayValues = Read-EnumValues (Join-Path $repo 'gateway\app\schemas.py') 'RevokeReason'
$backendValues = Read-EnumValues (Join-Path $repo 'backend\app\guacamole\provider.py') 'GuacamoleRevokeReason'
if (($gatewayValues -join "`n") -cne ($expected -join "`n")) {
    throw 'Gateway revoke-reason enum differs from fixture'
}
if (($backendValues -join "`n") -cne ($expected -join "`n")) {
    throw 'Backend revoke-reason enum differs from fixture'
}
if ('NEW_SESSION_AFTER_DISCONNECT' -cnotin $expected) {
    throw 'Housekeeping revoke reason is missing from the finite contract'
}

Write-Output 'RESULT: PASS'
Write-Output 'CHECK: Gateway/backend revoke-reason enums match the versioned fixture'
