Set-StrictMode -Version Latest
$script:P2ImageTagBody = '[A-Za-z0-9][A-Za-z0-9._-]{0,127}'
$script:P2ImageTagPattern = '^' + $script:P2ImageTagBody + '$'

function Get-P2ImageTagPattern {
    return $script:P2ImageTagPattern
}

function Set-P2PackageImageTag {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)]
        [string]$EnvPath,
        [Parameter(Mandatory = $true)]
        [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')]
        [string]$ImageTag
    )

    $resolved = (Resolve-Path -LiteralPath $EnvPath).Path
    if ($ImageTag -notmatch $script:P2ImageTagPattern) { throw 'ImageTag is invalid' }
    $text = [IO.File]::ReadAllText($resolved)
    $apiPattern = '(?m)^API_IMAGE=[^\r\n]+$'
    $gatewayPattern = '(?m)^GATEWAY_IMAGE=[^\r\n]+$'
    $frontendPattern = '(?m)^FRONTEND_IMAGE=[^\r\n]+$'
    if ([regex]::Matches($text, $apiPattern).Count -ne 1) {
        throw 'environment template must contain exactly one API_IMAGE assignment'
    }
    if ([regex]::Matches($text, $gatewayPattern).Count -ne 1) {
        throw 'environment template must contain exactly one GATEWAY_IMAGE assignment'
    }
    $text = [regex]::Replace($text, $apiPattern, "API_IMAGE=remote-ops/api:$ImageTag")
    $text = [regex]::Replace($text, $gatewayPattern, "GATEWAY_IMAGE=remote-ops/gateway:$ImageTag")
    if ([regex]::Matches($text, $frontendPattern).Count -eq 1) {
        $text = [regex]::Replace($text, $frontendPattern, "FRONTEND_IMAGE=remote-ops/frontend:$ImageTag")
    }
    [IO.File]::WriteAllText($resolved, $text, (New-Object Text.UTF8Encoding($false)))
}

function Get-P2PackageEnvValue {
    param([string]$Text, [string]$Key)
    $matches = [regex]::Matches($Text, "(?m)^$([regex]::Escape($Key))=([^\r\n]+)$")
    if ($matches.Count -ne 1) { throw "environment template must contain exactly one $Key assignment" }
    return $matches[0].Groups[1].Value
}

function Assert-P2PackageEnvImageManifest {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$EnvPath,
        [Parameter(Mandatory = $true)] [object[]]$Entries
    )

    $text = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $EnvPath).Path)
    $apiImage = Get-P2PackageEnvValue $text 'API_IMAGE'
    $gatewayImage = Get-P2PackageEnvValue $text 'GATEWAY_IMAGE'
    $frontendLineCount = [regex]::Matches($text, '(?m)^FRONTEND_IMAGE=[^\r\n]+$').Count
    $manifestFrontend = @($Entries | Where-Object { [string]$_.image -like 'remote-ops/frontend:*' })
    if ($manifestFrontend.Count -gt 1) {
        throw 'image Manifest contains multiple Frontend images'
    }
    $frontendImage = $null
    if ($manifestFrontend.Count -eq 1) {
        if ($frontendLineCount -ne 1) { throw 'FE-004 image Manifest requires exactly one FRONTEND_IMAGE assignment' }
        $frontendImage = Get-P2PackageEnvValue $text 'FRONTEND_IMAGE'
    }
    elseif ($frontendLineCount -ne 0) {
        throw 'legacy six-image Manifest must not contain FRONTEND_IMAGE'
    }
    foreach ($expected in @($apiImage, $gatewayImage, $frontendImage)) {
        if ([string]::IsNullOrWhiteSpace($expected)) { continue }
        $matches = @($Entries | Where-Object { [string]$_.image -eq $expected })
        if ($matches.Count -ne 1) {
            throw "environment image reference is not bound exactly once in Manifest: $expected"
        }
    }
    $apiReferencePattern = '^remote-ops/api:(' + $script:P2ImageTagBody + ')$'
    if ($apiImage -notmatch $apiReferencePattern) {
        throw 'API_IMAGE is not a controlled remote-ops API reference'
    }
    $imageTag = $Matches[1]
    if ($gatewayImage -ne "remote-ops/gateway:$imageTag") {
        throw 'API_IMAGE and GATEWAY_IMAGE are not bound to the same ImageTag'
    }
    if ($null -ne $frontendImage -and $frontendImage -ne "remote-ops/frontend:$imageTag") {
        throw 'API_IMAGE, GATEWAY_IMAGE and FRONTEND_IMAGE are not bound to the same ImageTag'
    }
}

Export-ModuleMember -Function Get-P2ImageTagPattern, Set-P2PackageImageTag, Assert-P2PackageEnvImageManifest
