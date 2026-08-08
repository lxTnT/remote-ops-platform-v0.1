Set-StrictMode -Version Latest

function ConvertTo-P2CanonicalJson {
    param([AllowNull()] [object]$Value)
    if ($null -eq $Value) { return 'null' }
    return (ConvertTo-Json -InputObject $Value -Depth 12 -Compress)
}

function New-P2DockerJsonArrayChange {
    param(
        [Parameter(Mandatory = $true)] [ValidateSet('ENTRYPOINT', 'CMD')] [string]$Instruction,
        [Parameter(Mandatory = $true)] [string[]]$Values
    )
    foreach ($value in $Values) {
        if ($value -notmatch '^/[A-Za-z0-9._/-]+$') { throw 'Docker JSON-array change contains an unsafe value' }
    }
    $json = ConvertTo-Json -InputObject ([object[]]$Values) -Compress
    # Windows PowerShell removes unescaped quotes when invoking docker.exe.
    # Backslash-escaped JSON quotes reach Docker's --change parser unchanged.
    return "$Instruction $($json.Replace('"', '\"'))"
}

Export-ModuleMember -Function ConvertTo-P2CanonicalJson, New-P2DockerJsonArrayChange
