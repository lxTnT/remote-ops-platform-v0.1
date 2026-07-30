# Phase 1 基础工程本地开发

本文档的命令以 Windows PowerShell 5.1 为基线，均从仓库根目录执行。本地环境不访问公司内网、Proxmox、Windows VM 或医院网络。

## 前置依赖

- Node.js 20.19 或更高版本，npm。
- Python 3.10 或更高版本。
- 需要实际运行 MySQL 迁移时：Docker Engine 与 Docker Compose。

## 初始化

```powershell
Copy-Item .env.example .env

python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install --upgrade pip
backend\.venv\Scripts\python.exe -m pip install -e ".\backend[dev]"

npm --prefix frontend ci
```

`.env.example` 只包含本地示例值。真实环境密码、Token、IP 或医院信息不得写入该文件或 Git。

## 启动与停止

启动当前正式基线 MySQL 8.0：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml up -d mysql80
docker compose --env-file .env -f deploy/dev/docker-compose.yml ps
```

在终端 A 启动 API：

```powershell
backend\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8000
```

在终端 B 启动前端：

```powershell
npm --prefix frontend run dev -- --host 127.0.0.1
```

打开 `http://127.0.0.1:5173`；API 存活检查为 `http://127.0.0.1:8000/health`。

停止前后端时在各终端按 `Ctrl+C`，然后停止开发数据库：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml down
```

上述 `down` 保留命名卷中的本地开发数据。只在明确需要删除本地开发数据时，才由操作人人工选择是否删除卷。

## 质量检查

```powershell
backend\.venv\Scripts\python.exe -m pytest backend
backend\.venv\Scripts\python.exe -m ruff check backend
backend\.venv\Scripts\python.exe -m ruff format --check backend
backend\.venv\Scripts\python.exe -m mypy backend/app

npm --prefix frontend run test
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend run format:check
npm --prefix frontend run build
```

## Alembic 迁移

MySQL 8.0 升级、回滚和再升级：

```powershell
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini downgrade base
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head
```

无 Docker/MySQL 时可执行离线 SQL 生成，它只检查 Alembic 配置和 SQL 编译，不等于真实数据库兼容通过：

```powershell
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head --sql
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini downgrade 20260730_0001:base --sql
```

## MySQL 8.4 候选兼容验证

8.4 服务绑定到本机 `3307`，不改动 8.0 正式基线：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml --profile mysql84 up -d mysql84

$previousDatabaseUrl = $env:APP_DATABASE_URL
$env:APP_DATABASE_URL = "mysql+pymysql://remote_ops:local-development-only@127.0.0.1:3307/remote_ops?charset=utf8mb4"
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini downgrade base
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head
$env:APP_DATABASE_URL = $previousDatabaseUrl

docker compose --env-file .env -f deploy/dev/docker-compose.yml --profile mysql84 down
```

验证时应记录 `SELECT VERSION()`、三次迁移命令结果，并执行应用测试。D-020 还需 Guacamole 和备份恢复事实，不能仅根据本基础工程的 Alembic 结果改变数据库正式版本。
