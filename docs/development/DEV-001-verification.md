# DEV-001 验证记录

## 2026-07-31 公司 Ubuntu 证据与交付缺陷修复

- 公司执行人员报告：Ubuntu 24.04.4、Docker 29.1.3、Compose 2.40.3 环境成功校验并导入两个离线镜像。
- 旧总包默认执行 `ubuntu-deploy.sh deploy` 时，因 `backend-validator` 属于 `validation` profile，而脚本使用未启用 profile 的 `docker compose config --images`，导致镜像已经导入但配置检查误报失败。
- 使用一次性 `COMPOSE_PROFILES=validation` workaround 后，旧包 `deploy`、`validate` 和 `status` 均由公司执行人员报告 PASS；其中 `validate` 覆盖真实 MySQL 8.4 迁移升级、回滚、再升级、备份恢复和后端测试。
- 正式修复仅在配置检查中显式展开 `validation` profile；`deploy` 仍执行 `docker compose up -d mysql`，不会启动 validator，正式命令不再需要临时环境变量。
- 个人 Docker 29.6.2 复验：默认 `config --images` 只返回 `mysql:8.4`；显式 `--profile validation config --images` 同时返回 `mysql:8.4` 和 `remote-ops/backend-validator:0.1.0-r4`。三个 Ubuntu Bash 脚本语法、LF 行尾、禁止 pull/build 及 mysql-only 启动路径检查均通过。
- 修复回归验证：后端 pytest 11 passed/覆盖率 96%，Ruff check/format、mypy、Alembic 离线升级/回滚均通过；前端测试 2 passed，lint/typecheck/format/build 和两次 npm audit 均通过且为 0 vulnerabilities。Ubuntu 验收容器统一使用 `python -m pytest`，确保覆盖率采集指向镜像工作目录中的源码而不是已安装副本。
- 2026-07-31 用户确认：修复后的精确总包已在公司 Ubuntu 使用默认命令 `deploy`、`validate` 和 `status` 验收通过，不再设置 `COMPOSE_PROFILES`。原始脱敏日志保留在公司环境，未带回个人电脑。

> 交付修正：r3 仅覆盖个人电脑 Windows PowerShell 本地验证。根据项目的公司执行环境约束，r4 增加 Ubuntu 24.04 执行手册和 MySQL 8.4 运行时验收脚本；r4 才是面向公司 Ubuntu VM 的交付包。

验证日期：2026-07-30
环境：用户个人电脑，Windows PowerShell 5.1
第三轮复验起始 HEAD：`9ca79b0a4f48814df70d663a5ef05cd555309f9c`
第三轮最终 HEAD：由修正提交后生成的 `artifacts/DEV-001-Phase1-foundation-v0.1.0-r3.head.txt` 记录，并与最终回传值一致。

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
真实 MySQL 8.4 空库升级、回滚、再升级和备份恢复已由公司执行环境完成；DEV-001 运行时验收门禁关闭。

### 与原 8.0 开发配置的差异

- Compose 默认镜像从 `mysql:8.0` 调整为 `mysql:8.4`，服务名统一为 `mysql`，数据卷为 `mysql84-data`。
- 删除 8.0 默认服务与 8.4 候选 profile，避免继续表达“8.0 是业务基线”。
- SQLAlchemy 2、PyMySQL DSN、`utf8mb4`、InnoDB、UTC 会话配置和 Alembic 迁移脚本无需修改；离线 MySQL dialect SQL 生成结果不变。
- 实例级差异尚未在本机验证，需以实际 `SELECT VERSION()`、迁移和恢复结果补齐事实。

## 完整修改文件与模块清单

| 范围 | 文件/模块 | 用途 |
|---|---|---|
| 根目录 | `.env.example`、`.gitignore`、`README.md` | 无真实密钥的配置模板、生成物忽略和开发入口 |
| 后端构建 | `backend/pyproject.toml`、`backend/Dockerfile`、`backend/README.md` | 依赖、质量工具、容器化验证镜像与从 `app.__version__` 读取的动态版本 |
| 后端入口 | `backend/app/__init__.py`、`backend/app/main.py` | 唯一版本源、FastAPI 工厂和 CORS |
| API | `backend/app/api/__init__.py`、`errors.py`、`health.py` | 统一错误响应和 `/health` |
| 配置/日志 | `backend/app/core/__init__.py`、`config.py`、`logging.py` | 必填 `APP_DATABASE_URL` 密文配置和结构化日志 |
| 数据库 | `backend/app/db/__init__.py`、`base.py`、`session.py` | SQLAlchemy 2、PyMySQL、InnoDB、utf8mb4 和 UTC 会话 |
| Alembic | `backend/alembic.ini`、`backend/alembic/env.py`、`script.py.mako`、`versions/20260730_0001_foundation_baseline.py` | 可回滚的空基线迁移 |
| 后端测试 | `backend/tests/conftest.py`、`test_database_config.py`、`test_errors.py`、`test_health.py` | 显式测试 DSN、8.4 静态约束、错误响应、健康和单一版本源 |
| 前端构建 | `frontend/package.json`、`package-lock.json`、`tsconfig*.json`、`vite.config.ts`、`vitest.config.ts`、`eslint.config.js`、`.prettierrc.json`、`.prettierignore` | Vue 3、TypeScript、Vite、Vitest、ESLint 和 Prettier 基线 |
| 前端应用 | `frontend/index.html`、`src/main.ts`、`src/App.vue`、`src/App.test.ts`、`src/api/health.ts`、`src/env.d.ts`、`src/styles.css`、`frontend/README.md` | 最小首页、API 健康展示和测试 |
| 本地数据库 | `deploy/dev/docker-compose.yml`、`deploy/dev/README.md` | 默认 MySQL 8.4 LTS 隔离开发服务及一次性后端验证服务 |
| 开发文档 | `docs/development/README.md`、`deploy/dev/UBUNTU-24.04-RUNBOOK.md`、`deploy/dev/scripts/`、`DEV-001-verification.md`、`DEV-001-r3-validation-output.txt` | PowerShell 本地验证手册、Ubuntu 24.04 执行手册、运行时验收脚本、事实报告和 r3 完整命令输出 |
| 权威基线 | `a974681` 原样 cherry-pick 为 `dd07621` | 包含 `AGENTS.md`、ADR-0025、DEV-001 任务书及相关 V0.2/架构/知识库/项目状态文档；修正提交未另行改写 `docs/project` |

## 决策与风险影响

- 决策：实现已遵循 ADR-0025 和 D-020 `ACCEPTED`，V1 业务库默认为 MySQL 8.4 LTS；D-008 的 MySQL 8.0 部分已被替代。本任务没有产生新的架构或范围决策，无需新增 ADR。
- 凭据风险：代码不再包含固定数据库 URL/口令；`APP_DATABASE_URL` 必须从环境或未跟踪 `.env` 注入，并以 `SecretStr` 减少意外回显，降低 R-008 相关泄漏风险。
- 协作风险：持续使用独立 worktree/分支，权威文档以 patch-equivalent cherry-pick 整合，未改写历史，降低 R-012。
- 剩余门禁：本机无 Docker/MySQL，真实 MySQL 8.4 迁移与备份恢复仍未验证；这是完整验收阻断项，不得以离线 SQL 或静态检查替代。
- P0 边界：Guacamole 隔离 POC 的 MySQL 8.0 配置和数据未修改，不将 8.0 数据目录挂载给 8.4。

## 执行结果

| 验证项 | 结果 | 事实 |
|---|---|---|
| 后端单元测试 | PASS | `pytest backend`：11 passed，覆盖率 96% |
| 后端 Ruff 检查/格式 | PASS | `ruff check backend` 与 `ruff format --check backend` |
| 后端 mypy | PASS | 在 `backend` 目录执行 `.\.venv\Scripts\python.exe -m mypy app`：`Success: no issues found in 11 source files` |
| API 进程启动 | PASS | 显式注入测试 `APP_DATABASE_URL` 后，Uvicorn 在临时端口 `127.0.0.1:8011` 启动，完成请求后已停止 |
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

第三轮复验的完整 stdout、stderr、命令和退出码已保存在 `docs/development/DEV-001-r3-validation-output.txt`。

## 交付物定位

最终修正提交后，从该 commit 重新生成以下本地交付物：

- ZIP：`artifacts/DEV-001-Phase1-foundation-v0.1.0-r4.zip`
- 逐文件 SHA-256：`artifacts/DEV-001-Phase1-foundation-v0.1.0-r4.manifest.sha256`
- ZIP SHA-256：`artifacts/DEV-001-Phase1-foundation-v0.1.0-r4.zip.sha256`
- 最终 HEAD：`artifacts/DEV-001-Phase1-foundation-v0.1.0-r4.head.txt`
- Ubuntu 执行手册：ZIP 内 `deploy/dev/UBUNTU-24.04-RUNBOOK.md`
- Ubuntu 脚本：ZIP 内 `deploy/dev/scripts/ubuntu-preflight.sh`、`deploy/dev/scripts/ubuntu-validate.sh`

`artifacts/` 已被 `.gitignore` 忽略，交付二进制文件和校验清单不提交 Git。

## 验收结论

代码、配置、单元测试、静态检查、前端构建、Alembic 离线 SQL 及公司 Ubuntu 真实 MySQL 8.4 运行时验证均已完成。DEV-001 当前结论为 **PASS**；旧包 profile workaround 仅作为缺陷定位记录，修复后精确总包已按默认命令通过。
