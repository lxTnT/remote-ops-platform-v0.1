Set-StrictMode -Version Latest

function New-P2PortableZip {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$ContentRoot,
        [Parameter(Mandatory = $true)] [string]$ZipPath
    )

    Add-Type -AssemblyName System.IO.Compression
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $root = (Resolve-Path -LiteralPath $ContentRoot).Path.TrimEnd('\')
    $fileStream = [IO.File]::Open(
        $ZipPath,
        [IO.FileMode]::CreateNew,
        [IO.FileAccess]::Write,
        [IO.FileShare]::None)
    $archive = $null
    try {
        $archive = New-Object System.IO.Compression.ZipArchive(
            $fileStream,
            [IO.Compression.ZipArchiveMode]::Create,
            $false)
        foreach ($file in @(Get-ChildItem -LiteralPath $root -Recurse -File)) {
            $entryName = $file.FullName.Substring($root.Length + 1).Replace('\', '/')
            $entry = $archive.CreateEntry(
                $entryName,
                [IO.Compression.CompressionLevel]::Optimal)
            $input = [IO.File]::OpenRead($file.FullName)
            $output = $null
            try {
                $output = $entry.Open()
                $input.CopyTo($output)
            }
            finally {
                if ($null -ne $output) { $output.Dispose() }
                $input.Dispose()
            }
        }
    }
    finally {
        if ($null -ne $archive) { $archive.Dispose() }
        $fileStream.Dispose()
    }
}

function Publish-P2ValidatedPackage {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$ContentRoot,
        [Parameter(Mandatory = $true)] [string]$OutputRoot,
        [Parameter(Mandatory = $true)] [string]$BundleName,
        [Parameter(Mandatory = $true)] [string]$ValidatorPath
    )

    $content = (Resolve-Path -LiteralPath $ContentRoot).Path
    $validator = (Resolve-Path -LiteralPath $ValidatorPath).Path
    New-Item -ItemType Directory -Force -Path $OutputRoot | Out-Null
    $output = (Resolve-Path -LiteralPath $OutputRoot).Path
    if ([IO.Path]::GetFileName($BundleName) -ne $BundleName -or $BundleName -notlike '*.zip') {
        throw 'BundleName must be a ZIP filename without a directory component'
    }

    $finalZip = Join-Path $output $BundleName
    $finalSha = "$finalZip.sha256"
    $lockPath = Join-Path $output '.p2-003-package-publish.lock'
    $transactionRoot = Join-Path $output ('.p2-003-package-stage-' + [guid]::NewGuid().ToString('N'))
    $candidateZip = Join-Path $transactionRoot $BundleName
    $candidateSha = "$candidateZip.sha256"
    $lock = $null
    $lockOwned = $false
    $publishedSha = $false
    $publishedZip = $false
    try {
        try {
            $lock = [IO.File]::Open($lockPath, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
            $lockOwned = $true
        }
        catch [IO.IOException] {
            throw 'another package publish transaction is active or requires controlled cleanup'
        }
        if ((Test-Path -LiteralPath $finalZip) -or (Test-Path -LiteralPath $finalSha)) {
            throw "final package already exists: $BundleName"
        }

        New-Item -ItemType Directory -Path $transactionRoot | Out-Null
        New-P2PortableZip -ContentRoot $content -ZipPath $candidateZip
        $bundleSha = (Get-FileHash -Algorithm SHA256 -LiteralPath $candidateZip).Hash.ToLowerInvariant()
        [IO.File]::WriteAllText($candidateSha, "$bundleSha  $BundleName`n", (New-Object Text.UTF8Encoding($false)))

        $global:LASTEXITCODE = 0
        & $validator -ZipPath $candidateZip | Out-Null
        if ($LASTEXITCODE -ne 0) {
            throw "Delivery package validation failed with exit code $LASTEXITCODE"
        }

        # Recheck while holding the exclusive lock. Publish the sidecar first;
        # the ZIP is the final commit marker visible to consumers.
        if ((Test-Path -LiteralPath $finalZip) -or (Test-Path -LiteralPath $finalSha)) {
            throw "final package already exists: $BundleName"
        }
        Move-Item -LiteralPath $candidateSha -Destination $finalSha
        $publishedSha = $true
        Move-Item -LiteralPath $candidateZip -Destination $finalZip
        $publishedZip = $true

        return [pscustomobject]@{
            BundlePath = $finalZip
            BundleSha = $bundleSha
        }
    }
    catch {
        if ($publishedZip -and (Test-Path -LiteralPath $finalZip)) {
            Remove-Item -LiteralPath $finalZip -Force
        }
        if ($publishedSha -and (Test-Path -LiteralPath $finalSha)) {
            Remove-Item -LiteralPath $finalSha -Force
        }
        throw
    }
    finally {
        if ($null -ne $lock) { $lock.Dispose() }
        if (Test-Path -LiteralPath $transactionRoot) {
            Remove-Item -LiteralPath $transactionRoot -Recurse -Force
        }
        if ($lockOwned -and (Test-Path -LiteralPath $lockPath)) {
            Remove-Item -LiteralPath $lockPath -Force
        }
    }
}

Export-ModuleMember -Function Publish-P2ValidatedPackage
