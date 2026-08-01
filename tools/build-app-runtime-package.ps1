[CmdletBinding()]
param(
    [ValidatePattern('^[0-9]+\.[0-9]+\.[0-9]+-r[0-9]+$')]
    [string]$Version = '0.3.0-r1',
    [Parameter(Mandatory = $true)]
    [string]$ImagePackage,
    [string]$OutputDirectory = '.\artifacts',
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9.-]+$')]
    [string]$PackageName = 'P2-Phase2-AppRuntime',
    [string]$AlembicHead = '20260801_0010'
)

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$outputRoot = [IO.Path]::GetFullPath((Join-Path $repoRoot $OutputDirectory))
$stageRoot = Join-Path ([IO.Path]::GetTempPath()) ('app-runtime-package-' + [guid]::NewGuid().ToString('N'))
$imageExtract = "$stageRoot-image-extract"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
$imageZip = (Resolve-Path (Join-Path $repoRoot $ImagePackage)).Path

function Copy-TrackedTree([string]$RelativeRoot) {
    $files = @(git -C $repoRoot ls-files -- $RelativeRoot)
    if ($files.Count -eq 0) { throw "No tracked files under $RelativeRoot" }
    foreach ($relative in $files) {
        $source = Join-Path $repoRoot $relative; $dest = Join-Path $stageRoot $relative
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
        Copy-Item -LiteralPath $source -Destination $dest -Force
    }
}
function Copy-TrackedFile([string]$RelativePath) {
    $source = Join-Path $repoRoot $RelativePath
    if (-not (Test-Path -LiteralPath $source -PathType Leaf)) { throw "Missing package entry: $RelativePath" }
    $dest = Join-Path $stageRoot $RelativePath
    New-Item -ItemType Directory -Force -Path (Split-Path -Parent $dest) | Out-Null
    Copy-Item -LiteralPath $source -Destination $dest -Force
}
function Normalize-DeploymentText([string]$Root) {
    $files = @(Get-ChildItem -LiteralPath $Root -Recurse -File | Where-Object { $_.Extension -in @('.sh', '.yml', '.yaml', '.conf') -or $_.Name -eq '.env.example' })
    foreach ($file in $files) {
        $content = [IO.File]::ReadAllText($file.FullName)
        [IO.File]::WriteAllText($file.FullName, $content.Replace("`r`n", "`n").Replace("`r", "`n"), $utf8NoBom)
    }
}
New-Item -ItemType Directory -Force -Path $outputRoot, $stageRoot, $imageExtract | Out-Null
try {
    $sourceCommit = (git -C $repoRoot rev-parse HEAD).Trim()
    if ($LASTEXITCODE -ne 0 -or $sourceCommit -notmatch '^[0-9a-f]{40}$') { throw 'Unable to resolve source Git commit' }
    $tracked = @(git -C $repoRoot status --porcelain --untracked-files=no)
    if ($tracked.Count -ne 0) { throw 'Tracked source changes are present; commit before packaging' }
    Copy-TrackedTree 'backend'; Copy-TrackedTree 'deploy/app-runtime'
    @(
        'docs/development/APP-RUNTIME-CONTROLLED-RUNBOOK.md',
        'docs/development/INT-004-controlled-runbook.md',
        'docs/development/INT-002-controlled-runbook.md',
        'docs/development/P2-002-PROXMOX-CONTROLLED-RUNBOOK.md',
        'docs/development/P2-003-Guacamole-controlled-runbook.md',
        'docs/development/P2-CONTROLLED-VALIDATION-PLAN.md',
        'docs/tasks/INT-001-飞书OAuth登录.md',
        'docs/tasks/INT-002-飞书医院主数据同步.md',
        'docs/tasks/INT-004-本地账号认证与用户管理.md',
        'docs/tasks/P2-002-Proxmox-VM状态适配器.md',
        'docs/tasks/P2-003-Guacamole连接映射与会话适配器.md'
    ) | ForEach-Object { Copy-TrackedFile $_ }
    Normalize-DeploymentText $stageRoot
    Expand-Archive -LiteralPath $imageZip -DestinationPath $imageExtract
    $imageHashFile = Join-Path (Split-Path -Parent $imageZip) 'APP-IMAGE-BUNDLE-SHA256SUMS.txt'
    if (-not (Test-Path -LiteralPath $imageHashFile)) { throw 'Missing APP-IMAGE-BUNDLE-SHA256SUMS.txt' }
    $name = Split-Path -Leaf $imageZip
    $line = @(Get-Content -LiteralPath $imageHashFile | Where-Object { $_ -match [regex]::Escape($name) }) | Select-Object -First 1
    if (-not $line) { throw 'Image bundle hash entry missing' }
    if ((($line -split '\s+', 2)[0]).ToLowerInvariant() -ne (Get-FileHash -Algorithm SHA256 -LiteralPath $imageZip).Hash.ToLowerInvariant()) { throw 'Image bundle SHA mismatch' }
    $imageStage = Join-Path $stageRoot 'images'; New-Item -ItemType Directory -Force -Path $imageStage | Out-Null
    @('mysql-8.4.tar', "api-$Version.tar", 'IMAGE-BUNDLE-MANIFEST.md', 'IMAGE-BUNDLE-SHA256SUMS.txt', 'IMAGE-BUNDLE-SOURCE-COMMIT.txt') | ForEach-Object {
        $source = Join-Path $imageExtract $_; if (-not (Test-Path -LiteralPath $source)) { throw "Missing image entry: $_" }; Copy-Item -LiteralPath $source -Destination (Join-Path $imageStage $_) -Force
    }
    if ((Get-Content -Raw (Join-Path $imageStage 'IMAGE-BUNDLE-SOURCE-COMMIT.txt')).Trim() -ne $sourceCommit) { throw 'Image bundle source commit mismatch' }
    $envPath = Join-Path $stageRoot 'deploy/app-runtime/.env.example'
    $env = [IO.File]::ReadAllText($envPath).Replace('<VERSION>', $Version).Replace("`r`n", "`n").Replace("`r", "`n")
    [IO.File]::WriteAllText($envPath, $env, $utf8NoBom); [IO.File]::WriteAllText((Join-Path $stageRoot '.env.example'), $env, $utf8NoBom)
    [IO.File]::WriteAllText((Join-Path $stageRoot 'SOURCE-COMMIT.txt'), "$sourceCommit`n", $utf8NoBom)
    $readmeLines = @(
        "# $PackageName 交付包 v$Version",
        '',
        '## 1. 交付物',
        '',
        "- 外层 ZIP：本文件所在交付目录中的 ``$PackageName-v$Version.zip``",
        '- 外层校验文件：同名 `.sha256`',
        "- 源码提交：``$sourceCommit``",
        "- API 镜像：``remote-ops/api:$Version``",
        '- MySQL：8.4',
        "- Alembic head：``$AlembicHead``",
        '- P2-001 MySQL 专用验证：使用独立的 DEV-002 验收包/Compose，不与本包共享 `.env` 或数据卷。',
        '',
        '只向公司工作机传输外层 ZIP 和 `.sha256`。不要传输 `.env`、真实凭据或个人电脑上的临时文件。',
        '',
        '## 2. 公司工作机传输与 Ubuntu 解压',
        '',
        '将 ZIP 和 `.sha256` 放到公司工作机临时目录，再传到 Ubuntu。以下命令中的 `/path/to/transfer` 替换为实际传输目录；不要把真实路径、IP 或凭据回传到个人仓库。',
        '',
        '```bash',
        'cd /opt/remote-ops-platform',
        "mkdir -p app-runtime-v$Version",
        "cp /path/to/transfer/$PackageName-v$Version.zip .",
        "cp /path/to/transfer/$PackageName-v$Version.zip.sha256 .",
        "sha256sum -c $PackageName-v$Version.zip.sha256",
        "unzip -q $PackageName-v$Version.zip -d app-runtime-v$Version",
        "cd /opt/remote-ops-platform/app-runtime-v$Version",
        'sha256sum -c MANIFEST-SHA256.txt',
        '```',
        '',
        '不要覆盖已有 `dev002-*` 目录，也不要使用 DEV-002 的 `.env`。本包使用独立 Compose 项目 `remote-ops-app` 和数据卷 `app-mysql84-data`。',
        '',
        '## 3. 创建受控环境配置',
        '',
        '```bash',
        "cd /opt/remote-ops-platform/app-runtime-v$Version",
        'cp deploy/app-runtime/.env.example .env',
        'chmod 600 .env',
        '```',
        '',
        '仅在 Ubuntu 的 `.env` 中填写受控环境值，包括数据库密码、飞书应用、Base、表、回调地址和 CORS。不得打印、提交或回传完整 `.env`。',
        '',
        '## 4. 执行顺序',
        '',
        '```bash',
        'bash deploy/app-runtime/scripts/ubuntu-deploy.sh preflight',
        'bash deploy/app-runtime/scripts/ubuntu-deploy.sh deploy',
        'bash deploy/app-runtime/scripts/ubuntu-deploy.sh validate',
        'bash deploy/app-runtime/scripts/ubuntu-deploy.sh status',
        '```',
        '',
        '`validate` 只验证 API、MySQL 和 Alembic 运行状态；首版本地账号首次管理员引导和登录按D-031执行，详细步骤见 `docs/development/INT-004-controlled-runbook.md`；真实 OAuth/域账号登录延期；真实 Base 同步、P2-002 和 P2-003 受控验证必须按包内对应手册逐项执行。',
        '',
        '## 5. 禁止事项与结果回传',
        '',
        '- 不执行 `docker pull`、`docker build`、宿主机 Python/Node 安装或手工启动 API。',
        '- 不执行 `down -v`，保留 `app-mysql84-data`。',
        '- 回传仅包含脱敏的命令结果、版本、状态、错误码和证据文件名；不得包含 Token、Secret、Cookie、IP、域名、医院名称或完整配置。',
        '- 真实飞书 OAuth/域账号登录按D-031延期；Ubuntu现场 Base 同步完成前，本包状态为 `PENDING`，不能写成现场通过。'
    )
    $readme = ($readmeLines -join "`n") + "`n"
    [IO.File]::WriteAllText((Join-Path $stageRoot 'APP-RUNTIME-DELIVERY-README.md'), $readme, $utf8NoBom)
    $manifestPath = Join-Path $stageRoot 'MANIFEST-SHA256.txt'
    $rows = Get-ChildItem -LiteralPath $stageRoot -Recurse -File | Where-Object { $_.FullName -ne $manifestPath } | ForEach-Object { "$((Get-FileHash -Algorithm SHA256 -LiteralPath $_.FullName).Hash.ToLowerInvariant())  $($_.FullName.Substring($stageRoot.Length + 1).Replace('\','/'))" } | Sort-Object
    [IO.File]::WriteAllLines($manifestPath, $rows, $utf8NoBom)
    $bundleName = "$PackageName-v$Version.zip"; $bundlePath = Join-Path $outputRoot $bundleName
    Compress-Archive -Path (Join-Path $stageRoot '*') -DestinationPath $bundlePath -CompressionLevel Optimal -Force
    $hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $bundlePath).Hash.ToLowerInvariant(); [IO.File]::WriteAllText("$bundlePath.sha256", "$hash  $bundleName`n", $utf8NoBom)
    Write-Output "BUNDLE=$bundlePath"; Write-Output "SHA256=$hash"; Write-Output "SOURCE_COMMIT=$sourceCommit"; Write-Output "MANIFEST_ENTRIES=$($rows.Count)"
} finally {
    if (Test-Path -LiteralPath $stageRoot) { Remove-Item -LiteralPath $stageRoot -Recurse -Force }
    if (Test-Path -LiteralPath $imageExtract) { Remove-Item -LiteralPath $imageExtract -Recurse -Force }
}
