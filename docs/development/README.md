# Phase 1 基础工程本地开发

## 2026-10-08适用说明

FE-014的新后端为唯一0024，A0仅精确允许0023/0024；Gateway0003保持。公司日常按D-104既有daemon及T1原生入口，开发迭代不生成正式ZIP。

参见[FE-014运行说明](FE-014-root持久化控制说明.md)与[受控验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)。

本文档的命令以 Windows PowerShell 5.1 为基线，适用于个人电脑本地开发与静态验证。本地环境不访问公司内网、Proxmox、Windows VM 或医院网络。公司 Ubuntu 24.04 VM 的实际交付和运行时验收必须按 [`deploy/dev/UBUNTU-24.04-RUNBOOK.md`](../../deploy/dev/UBUNTU-24.04-RUNBOOK.md) 执行。飞书医院主数据的受控联调另见 [`INT-002-controlled-runbook.md`](INT-002-controlled-runbook.md)。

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
`APP_DATABASE_URL` 是必填配置，只能通过环境变量或未跟踪的 `.env` 注入；代码中没有默认数据库口令，缺少该值时应用和 Alembic 会直接拒绝启动。pytest 则在 `backend/tests/conftest.py` 中显式注入仅用于测试的虚拟 URL。

## 启动与停止

启动 V1 新建业务数据库基线 MySQL 8.4 LTS：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml up -d mysql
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
backend\.venv\Scripts\python.exe -m mypy --config-file backend/pyproject.toml backend/app

npm --prefix frontend run test
npm --prefix frontend run lint
npm --prefix frontend run typecheck
npm --prefix frontend run format:check
npm --prefix frontend run build
```

## Alembic 迁移

MySQL 8.4 LTS 升级、回滚和再升级：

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

## MySQL 8.4 LTS 实例与备份恢复验证

先确认运行版本、引擎、字符集、排序规则和时区：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml up -d mysql
docker compose --env-file .env -f deploy/dev/docker-compose.yml exec mysql sh -c 'mysql -uroot -p"$MYSQL_ROOT_PASSWORD" -e "SELECT VERSION(), @@default_storage_engine, @@character_set_server, @@collation_server, @@session.time_zone;"'
```

执行 SQLAlchemy/PyMySQL 连接与 Alembic 往返迁移：

```powershell
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini downgrade base
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini upgrade head
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini current
```

以下步骤会删除并重建 `deploy/dev/docker-compose.yml` 创建的本地开发库，只能在确认其中没有需要保留的数据后执行。备份文件仅写入该隔离开发容器的 `/tmp`，不会访问 P0 Guacamole 数据库：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml exec mysql sh -c 'mysqldump --single-transaction --routines --triggers --events --set-gtid-purged=OFF -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" > /tmp/remote_ops.sql'
docker compose --env-file .env -f deploy/dev/docker-compose.yml exec mysql sh -c 'mysqladmin -uroot -p"$MYSQL_ROOT_PASSWORD" --force drop "$MYSQL_DATABASE" && mysqladmin -uroot -p"$MYSQL_ROOT_PASSWORD" --default-character-set=utf8mb4 create "$MYSQL_DATABASE" && mysql -uroot -p"$MYSQL_ROOT_PASSWORD" "$MYSQL_DATABASE" < /tmp/remote_ops.sql'
backend\.venv\Scripts\alembic.exe -c backend/alembic.ini current
backend\.venv\Scripts\python.exe -m pytest backend
```

验证结束后停止服务，默认保留开发数据卷：

```powershell
docker compose --env-file .env -f deploy/dev/docker-compose.yml down
```

验证记录应包含 `SELECT VERSION()` 结果、三次迁移命令、恢复后的 Alembic revision 和应用测试结果。MySQL 8.0 仅属于 P0 Guacamole 已有隔离 POC 的暂存版本，不是 V1 业务平台基线，本任务不对其做升级或数据操作。
