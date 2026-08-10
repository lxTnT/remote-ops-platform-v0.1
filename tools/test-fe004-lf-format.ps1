[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$prettier = Join-Path $repo 'frontend/node_modules/prettier/bin/prettier.cjs'
if (-not (Test-Path -LiteralPath $prettier -PathType Leaf)) {
    throw 'frontend dependencies are required for the LF format gate'
}

$tempRoot = Join-Path ([IO.Path]::GetTempPath()) ('fe004-lf-format-' + [guid]::NewGuid().ToString('N'))
$archive = Join-Path $tempRoot 'frontend-source.tar'
New-Item -ItemType Directory -Force -Path $tempRoot | Out-Null
try {
    # --worktree-attributes is intentional: this gate must honor the checked-in
    # frontend/** eol=lf contract even on a Windows checkout with autocrlf=true.
    & git -C $repo archive --worktree-attributes --format=tar --output=$archive HEAD -- frontend
    if ($LASTEXITCODE -ne 0) { throw 'git archive could not create the frozen frontend context' }
    & tar.exe -xf $archive -C $tempRoot
    if ($LASTEXITCODE -ne 0) { throw 'tar could not extract the frozen frontend context' }
    $frontendRoot = Join-Path $tempRoot 'frontend'
    Push-Location $frontendRoot
    try {
        & node $prettier --check .
        $prettierExitCode = $LASTEXITCODE
    }
    finally {
        Pop-Location
    }
    if ($prettierExitCode -ne 0) { throw 'Prettier rejected the frozen LF frontend archive' }
    Write-Output 'RESULT: PASS'
    Write-Output 'CHECK: FE-004 frozen git archive LF format'
}
finally {
    if (Test-Path -LiteralPath $tempRoot) { Remove-Item -LiteralPath $tempRoot -Recurse -Force }
}
