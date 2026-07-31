[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [string]$ZipPath
)

$ErrorActionPreference = 'Stop'
$zip = (Resolve-Path -LiteralPath $ZipPath).Path
$tmp = Join-Path ([System.IO.Path]::GetTempPath()) ('delivery-package-check-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
try {
    Expand-Archive -LiteralPath $zip -DestinationPath $tmp
    $shellScripts = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '*.sh')
    $crlfScripts = @()
    foreach ($shellScript in $shellScripts) {
        $bytes = [System.IO.File]::ReadAllBytes($shellScript.FullName)
        for ($index = 1; $index -lt $bytes.Length; $index++) {
            if ($bytes[$index] -eq 10 -and $bytes[$index - 1] -eq 13) {
                $crlfScripts += $shellScript.FullName
                break
            }
        }
    }
    if ($crlfScripts.Count -gt 0) {
        throw "Delivery ZIP contains CRLF shell scripts: $($crlfScripts -join ', ')"
    }
    $nestedZips = @(Get-ChildItem -LiteralPath $tmp -Recurse -File -Filter '*.zip')
    if ($nestedZips.Count -gt 0) {
        throw "Delivery ZIP contains nested ZIP files: $($nestedZips.FullName -join ', ')"
    }
    Write-Output "RESULT: PASS"
    Write-Output "SHELL_SCRIPT_COUNT=$($shellScripts.Count)"
    Write-Output 'CRLF_SHELL_SCRIPT_COUNT=0'
    Write-Output 'NESTED_ZIP_COUNT=0'
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force
}
