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
    $textFiles = @(Get-ChildItem -LiteralPath $tmp -Recurse -File | Where-Object {
        $_.Extension -in @('.sh', '.yml', '.yaml', '.conf') -or $_.Name -eq '.env.example'
    })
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
    Write-Output "RESULT: PASS"
    Write-Output "DEPLOYMENT_TEXT_FILE_COUNT=$($textFiles.Count)"
    Write-Output 'CRLF_DEPLOYMENT_TEXT_FILE_COUNT=0'
    Write-Output 'NESTED_ZIP_COUNT=0'
}
finally {
    Remove-Item -LiteralPath $tmp -Recurse -Force
}
