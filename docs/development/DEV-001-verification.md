# DEV-001 验证记录

验证日期：2026-07-30
环境：用户个人电脑，Windows PowerShell 5.1

## 依赖盘点

| 能力 | 本机事实 |
|---|---|
| Git | 2.54.0.windows.1 |
| Node.js | 24.15.0 |
| npm | 12.0.1 |
| Python | 3.10.9 |
| Docker / Compose | 未安装 |
| MySQL 客户端/服务 | 未发现 |

## MySQL 8.4 LTS 基线与结论边界

当前分支已整合项目经理的权威基线提交 `a974681` （`docs: adopt MySQL 8.4 LTS for V1`），并完整重读更新后的 `AGENTS.md`、DEV-001 任务书和 ADR-0025。根据该裁决，V1 尚未建立业务数据，新建业务数据库直接以 MySQL 8.4 LTS 为目标基线，不采用“先 8.0 后升级”路径。`deploy/dev` 现仅提供默认的 MySQL 8.4 业务平台开发服务。MySQL 8.0 仅是 P0 Guacamole 已有隔离 POC 的暂存版本，本任务未修改该 POC 的 Compose、实例或数据。

由于本机没有 Docker 或 MySQL，不具备执行真实 8.4 实例迁移和备份恢复的能力。本次只能记录：

- 离线 Alembic 升级/回滚 SQL 生成是否成功。
- PyMySQL、SQLAlchemy 2 和 Alembic 的本机单元/静态检查是否成功。
- Compose 文件的 YAML 语法和静态内容；无 Docker 时不能执行 `docker compose config`。
- 可复现的 MySQL 8.4 版本/配置查询、Alembic 往返迁移以及 `mysqldump` 备份恢复命令。

因此本件已完成 8.4 代码与配置基线调整，但不把未执行的实例测试报告为 PASS。应在具备 Docker 的受控开发/验收机上补跑 MySQL 8.4 迁移与备份恢复步骤。

### 与原 8.0 开发配置的差异

- Compose 默认镜像从 `mysql:8.0` 调整为 `mysql:8.4`，服务名统一为 `mysql`，数据卷为 `mysql84-data`。
- 删除 8.0 默认服务与 8.4 候选 profile，避免继续表达“8.0 是业务基线”。
- SQLAlchemy 2、PyMySQL DSN、`utf8mb4`、InnoDB、UTC 会话配置和 Alembic 迁移脚本无需修改；离线 MySQL dialect SQL 生成结果不变。
- 实例级差异尚未在本机验证，需以实际 `SELECT VERSION()`、迁移和恢复结果补齐事实。

## 执行结果

| 验证项 | 结果 | 事实 |
|---|---|---|
| 后端单元测试 | PASS | `pytest backend`：9 passed，覆盖率 96% |
| 后端 Ruff 检查/格式 | PASS | `ruff check backend` 与 `ruff format --check backend` |
| 后端 mypy | PASS | `mypy backend/app`：11 个源文件无问题 |
| API 进程启动 | PASS | Uvicorn 绑定 `127.0.0.1:8000`，完成请求后已停止 |
| `GET /health` | PASS | 返回 `status=ok`、`service=remote-ops-api`、`version=0.1.0` 和 UTC 时间 |
| Alembic 离线升级 SQL | PASS | `upgrade head --sql` 生成基线版本表和 `20260730_0001` 版本写入 |
| Alembic 离线回滚 SQL | PASS | `downgrade 20260730_0001:base --sql` 生成版本删除与基线表回滚 SQL |
| 前端单元测试 | PASS | Vitest：1 个测试文件，2 passed |
| 前端 ESLint/类型/格式 | PASS | ESLint 0 warning，`vue-tsc` 通过，Prettier 通过 |
| 前端生产构建 | PASS | Vite 8.2.0 成功构建，主 JS gzip 24.65 kB |
| npm 依赖审计 | PASS | 生产与全量依赖均为 0 vulnerabilities |
| Compose YAML 语法 | PASS | PyYAML 安全解析 `deploy/dev/docker-compose.yml` 成功 |
| Compose 配置解析 | 未执行 | 本机未安装 Docker / Compose |
| MySQL 8.4 实例迁移 | 未执行 | 本机无 Docker/MySQL，未伪造 PASS |
| MySQL 8.4 备份恢复 | 未执行 | 已提供隔离开发库的可复现命令；本机无 Docker/MySQL |

后端测试还报告 1 条上游 `StarletteDeprecationWarning`：FastAPI 导出的 `TestClient` 对 `httpx` 的支持将转向 `httpx2`。当前测试全部通过，不影响运行时；后续升级 FastAPI/Starlette 测试栈时应复核。
