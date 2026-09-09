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
    $isWindowsHost = $PSVersionTable.PSEdition -eq 'Desktop' -or
        ($null -ne (Get-Variable IsWindows -ErrorAction SilentlyContinue) -and $IsWindows)
    if ($isWindowsHost) {
        # Windows PowerShell removes unescaped quotes when invoking docker.exe.
        # Backslash-escaped JSON quotes reach Docker's --change parser unchanged.
        return "$Instruction $($json.Replace('"', '\"'))"
    }
    # PowerShell Core on Unix passes native arguments without removing JSON quotes.
    return "$Instruction $json"
}

Export-ModuleMember -Function ConvertTo-P2CanonicalJson, New-P2DockerJsonArrayChange
