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

## MySQL 8.0 / 8.4 结论边界

仓库提供 MySQL 8.0 默认开发服务和显式 profile 下的 MySQL 8.4 候选服务，两者使用独立端口和数据卷。由于本机没有 Docker 或 MySQL，不具备执行真实 8.0/8.4 迁移矩阵的能力。本次只能记录：

- 离线 Alembic 升级/回滚 SQL 生成是否成功。
- PyMySQL、SQLAlchemy 2 和 Alembic 的本机单元/静态检查是否成功。
- Compose 文件的静态内容；无 Docker 时不能执行 `docker compose config`。

因此本件不为 D-020 提供“8.4 已通过”结论。建议保持 D-008 的 MySQL 8.0 正式基线与 D-020 `PROVISIONAL` 状态，在有 Docker 的受控开发/验收机上执行本文档的双版本迁移矩阵，并另行完成 Guacamole 与备份恢复验证后再裁决。

## 执行结果

| 验证项 | 结果 | 事实 |
|---|---|---|
| 后端单元测试 | PASS | `pytest backend`：7 passed，覆盖率 85% |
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
| Compose 配置解析 | 未执行 | 本机未安装 Docker / Compose |
| MySQL 8.0 实例迁移 | 未执行 | 本机无 Docker/MySQL，未伪造 PASS |
| MySQL 8.4 实例迁移 | 未执行 | 本机无 Docker/MySQL，未伪造 PASS |

后端测试还报告 1 条上游 `StarletteDeprecationWarning`：FastAPI 导出的 `TestClient` 对 `httpx` 的支持将转向 `httpx2`。当前测试全部通过，不影响运行时；后续升级 FastAPI/Starlette 测试栈时应复核。
