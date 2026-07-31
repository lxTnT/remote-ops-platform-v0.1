# 05 P1应用交付与MySQL 8.4

最后验证：2026-07-31

状态：代码、离线镜像和修复后单一总交付包检查完成；精确新包已在公司Ubuntu默认命令验收通过

## 交付内容

Phase 1基础工程包含Vue 3前端、FastAPI后端、SQLAlchemy 2、Alembic、PyMySQL和MySQL 8.4 Compose开发服务。个人电脑使用 Docker Desktop 构建脱敏的 `backend-validator` 镜像，最终对公司只生成一个总交付 ZIP；代码、离线镜像物料、部署说明、Manifest 和 SHA-256 均包含在总包内。代码 ZIP 和镜像 ZIP只能作为构建中间物料，不作为公司最终交付物。

## Ubuntu执行顺序

1. 校验ZIP和Manifest。
2. 在公司Ubuntu创建权限为600的`.env`，不带回个人电脑。
3. 执行统一入口：`bash deploy/dev/scripts/ubuntu-deploy.sh deploy`；脚本内部会展开`validation` profile，不需要设置`COMPOSE_PROFILES`；不在宿主机安装Python、Node.js或npm。
4. 需要真实数据库验收时显式执行：`bash deploy/dev/scripts/ubuntu-deploy.sh validate`。
5. `validate`执行版本、InnoDB、utf8mb4、UTC、Alembic升级→回滚→再升级、mysqldump备份恢复及后端测试。
6. 保存脱敏结果；失败时保留具体错误，不手工改成PASS。

## 当前已验证

个人电脑上的后端11项测试、96%覆盖率、Ruff、mypy、前端测试、ESLint、类型检查、格式检查、生产构建、npm audit和Alembic离线SQL均通过。该结果不等于公司Ubuntu上的真实MySQL兼容性通过。

## 当前门禁

旧包曾在公司Ubuntu使用一次性`COMPOSE_PROFILES=validation` workaround；修复后的精确新包已无需该变量，并完成默认`deploy`、`validate`和`status`验收。原始脱敏执行证据保留在公司环境。

DEV-002已合入主线（`50642d3`），新增Alembic revision `20260731_0002`及9张核心领域表；本地 Docker MySQL 8.4 的表属性、外键、索引、UTC、双连接并发、迁移往返和备份恢复均通过。r8单一交付包已在公司 Ubuntu 完成技术验收，源码绑定`8fd0fb6`，外层SHA-256为 `878db0cdfa6aff3547749a537af413c938f60d86d5df0b0e7ee704ff42bf8fb7`。r5/r6/r7因部署文本CRLF作废。

## 关键经验

代码交付包必须以公司Ubuntu执行端为目标，不能只提供Windows本地开发说明。r3曾遗漏Ubuntu执行手册和脚本，已在r4补齐；后续所有交付包都必须检查目标OS、安装命令、回滚步骤、结果采集和离线物料边界。

## 权威入口

- `deploy/dev/UBUNTU-24.04-RUNBOOK.md`
- `deploy/dev/scripts/ubuntu-preflight.sh`
- `deploy/dev/scripts/ubuntu-validate.sh`
- `docs/tasks/DEV-001-Phase1基础工程初始化.md`
- `docs/development/DEV-001-verification.md`
