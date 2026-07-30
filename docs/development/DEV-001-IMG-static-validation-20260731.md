# DEV-001-IMG 静态验证记录（2026-07-31）

## 基线与范围

- 分支：`codex/dev-001-phase1-foundation`
- 权威来源：项目经理提交 `0884492`，在本分支以 patch-equivalent 提交 `8ed1654` 整合。
- 镜像范围：仅 `mysql:8.4` 和 `remote-ops/backend-validator:0.1.0-r4`。
- 排除项：`python:3.12-slim` 独立 TAR、前端运行时、Guacamole、guacd 和 P0 MySQL 8.0。

## 本机能力盘点

| 能力 | 结果 |
|---|---|
| Git | 可用 |
| Windows PowerShell 5.1 | 可用 |
| Docker Engine/CLI | 不可用 |
| Bash / sh | 不可用 |
| 后端 Python 虚拟环境 | 可用；实际为 Python 3.10.9，正式镜像仍以 `python:3.12-slim` 构建 |
| 前端 Node 依赖 | 可用 |

## 已执行验证

| 验证项 | 结果 | 事实 |
|---|---|---|
| PowerShell AST 解析 | PASS | `build-offline-images.ps1`、`build-dev001-package.ps1` 无语法错误 |
| 镜像边界静态检查 | PASS | 构建脚本只保存 MySQL 8.4 和 backend-validator，未包含前端、Guacamole、guacd 或 Python 基础层 TAR |
| Git 忽略规则 | PASS | `deploy/dev/offline-images/dist/` 和 `artifacts/` 命中忽略规则 |
| 后端 Pytest/覆盖率 | PASS | 11 passed；总覆盖率 96%；有 1 条第三方 Starlette/httpx 弃用告警 |
| Ruff check | PASS | All checks passed |
| Ruff format check | PASS | 17 files already formatted |
| Mypy | PASS | 11 个源文件无问题 |
| Alembic 离线升级/回滚 SQL | PASS | 使用显式无真实秘密测试 URL；升级 SQL 557 bytes，回滚 SQL 465 bytes |
| 前端测试 | PASS | 1 个测试文件、2 个测试通过 |
| 前端 lint/typecheck/format/build | PASS | 全部通过；Vite 构建成功 |
| npm audit | PASS | 0 vulnerabilities |

## 尚未执行的验收门禁

由于当前个人电脑没有 Docker，以下项目未执行，不能标记 PASS：

- 拉取并检查 `mysql:8.4` 的真实 `linux/amd64` 镜像。
- 使用当前源码构建 `remote-ops/backend-validator:0.1.0-r4`。
- 生成两个镜像 TAR、镜像 ZIP、Manifest 和 SHA-256 交付文件。
- 在公司 Ubuntu 上校验、`docker load` 和执行 `ubuntu-validate.sh`。
- 针对真实 MySQL 8.4 空库执行 Alembic 升级、回滚、再升级及 `mysqldump` 备份恢复。

因此 DEV-001-IMG 和 DEV-001 的真实 MySQL 8.4 运行验收仍未完成。下一步须在满足任务书要求的独立联网 Docker 构建环境运行 `deploy/dev/build-offline-images.ps1`，再由公司 Ubuntu 执行端完成离线导入和运行验证。

优先可在本个人 Windows 电脑安装 Docker Desktop（WSL2、Linux containers）后完成构建；若设备策略或资源不允许，则使用独立在线 Docker 构建机。Docker Desktop 不进入 Ubuntu 交付清单。
