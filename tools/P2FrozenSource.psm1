Set-StrictMode -Version Latest

function Get-P2PackageRelevantWorktreeChanges {
    param([Parameter(Mandatory = $true)] [string]$Repository)

    $rows = @(git -c core.quotepath=false -C $Repository status --porcelain=v1 --untracked-files=all)
    if ($LASTEXITCODE -ne 0) { throw 'unable to inspect source worktree' }
    return @($rows | Where-Object {
        $line = [string]$_
        if ($line.Length -lt 4) { return $false }
        $path = $line.Substring(3).Replace('\', '/')
        return (
            $path -ne 'skills-lock.json' -and
            $path -notlike '.agents/*' -and
            $path -notlike 'evidence/*'
        )
    })
}

function Assert-P2FrozenSource {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit
    )

    if ($SourceCommit -notmatch '^[0-9a-fA-F]{40}$') {
        throw 'SourceCommit must be a full 40-character commit SHA'
    }
    $head = (git -C $Repository rev-parse HEAD).Trim().ToLowerInvariant()
    if ($LASTEXITCODE -ne 0 -or $head -notmatch '^[0-9a-f]{40}$') {
        throw 'unable to resolve repository HEAD'
    }
    if ($head -ne $SourceCommit.ToLowerInvariant()) {
        throw 'repository HEAD does not match SourceCommit'
    }
    $changes = @(Get-P2PackageRelevantWorktreeChanges -Repository $Repository)
    if ($changes.Count -ne 0) {
        throw "package-related worktree changes are present: $($changes -join '; ')"
    }
}

function New-P2FrozenSourceContext {
    [CmdletBinding()]
    param(
        [Parameter(Mandatory = $true)] [string]$Repository,
        [Parameter(Mandatory = $true)] [string]$SourceCommit
    )

    Assert-P2FrozenSource -Repository $Repository -SourceCommit $SourceCommit
    $root = Join-Path ([IO.Path]::GetTempPath()) ('p2-frozen-source-context-' + [guid]::NewGuid().ToString('N'))
    $context = Join-Path $root 'context'
    $archive = Join-Path $root 'source.zip'
    New-Item -ItemType Directory -Path $root, $context | Out-Null
    try {
        git -C $Repository archive --format=zip "--output=$archive" $SourceCommit
        if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $archive -PathType Leaf)) {
            throw 'unable to create frozen source archive'
        }
        Expand-Archive -LiteralPath $archive -DestinationPath $context
        return [pscustomobject]@{ root = $root; context = $context }
    }
    catch {
        if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Recurse -Force }
        throw
    }
}

Export-ModuleMember -Function Assert-P2FrozenSource, New-P2FrozenSourceContext
