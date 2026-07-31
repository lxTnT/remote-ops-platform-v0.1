> 状态：已启动
> 最后同步：2026-07-31

Phase 0已按D-024退出，Phase 1基础开发已启动。

个人电脑 Docker Desktop 构建环境已就绪并通过 WSL2、Linux containers 和 `linux/amd64` 验证；公司 Ubuntu 仍只接收离线镜像包并执行导入、启动和验收。

公司侧交付规则已调整为每个阶段只接收一个总 ZIP；总包内附部署、校验、回滚和结果回传说明，详见 `docs/delivery/DELIVERY-TO-COMPANY.md` 与 Git 决策 D-028。

DEV-001-PKG 已完成并在公司 Ubuntu 验收：修复后总包内直接包含 `code/`、根级 `deploy/`、镜像 TAR、Manifest/SHA 和公司交付说明；最终 handoff 目录只保留一个总 ZIP及必要的非压缩校验/报告文件。

DEV-001-DEPLOY 已补齐 Ubuntu 单节点统一 Bash 入口 `deploy/dev/scripts/ubuntu-deploy.sh`；`deploy` 负责前置检查、离线镜像校验/导入、Compose 配置和 MySQL 启动，`validate` 才执行迁移、回滚和备份恢复。当前不引入 Ansible。

DEV-002 已完成数据库领域模型开发并合入 `main`（`50642d3`）。Alembic revision 为 `20260731_0002`，包含 9 张核心表、MySQL `BINARY(16)` UUID、固定/池化归属约束、租约唯一占用槽位和审计模型。本地 Docker MySQL 8.4 已通过表属性、外键、索引、UTC、双连接并发、迁移往返和备份恢复探针；用户确认公司 Ubuntu 已按 r4 完成运行时验收，当前状态为“已完成”。

## 候选范围

- 初始化Vue 3、FastAPI和MySQL 8.4 LTS项目骨架。
- 使用 Alembic 建立数据库迁移基线。
- 实现管理员和普通用户两级角色。
- 接入飞书 OAuth 登录。
- 从飞书多维表格单向同步医院主数据。
- 建立医院、远程环境、工作空间、租约、会话和审计的核心模型。
- 验证MySQL 8.4 LTS驱动、迁移和备份恢复能力；正式版本已由D-020/ADR-0025确定。

## 前置决策

- 保留公司 Ubuntu 的 DEV-002 验收结论；原始运行数据不回传个人仓库。
- DEV-002 r4 单一交付包：`DEV-002-MySQL84-runtime-v0.2.0-r4.zip`；源码/镜像/Manifest 绑定 `de0cc7b`，外层 SHA-256 为 `7ff68636ef9ae0d167d2fabde2101f731be45be2d638c2abe2577e72f0b7a7d9`。
- 凭据加密与密钥管理方案。
- Guacamole 会话事件同步方式。
- Windows 正式版本与授权方式。

## 权威来源

- `docs/project/ROADMAP.md`
- `docs/project/BACKLOG.md`
- `docs/v0.2/09-Codex开发说明.md`

## 下一批 P1 基础能力（2026-07-31）

DEV-002 关闭后，下一批已启动四条任务轨道：

- `INT-001`：飞书 OAuth 登录。
- `INT-002`：飞书多维表格医院主数据单向同步。
- `FE-001`：医院目录与远程环境页面。
- `QA-001`：状态机、权限、幂等和并发测试基线。

四项任务均已有独立任务书并标记为 `IN_PROGRESS`。本批只建设 Phase 1 平台基础能力，不实现 Proxmox/Guacamole 工作空间闭环、VPN 自动登录、医院堡垒机替代或资产代理。Git 项目台账和任务书为技术权威来源；飞书知识库仅同步脱敏的阶段结论。

最后同步日期：2026-07-31。

## INT-001 本地实现完成（2026-07-31）

INT-001 飞书 OAuth 登录已完成本地实现并合入主线提交 `770d07f`。范围包括 OAuth provider、一次性 state 校验、按飞书用户唯一 ID 幂等映射、禁用用户拒绝、服务端会话、登出、审计和无凭据测试替身；本地门禁结果为 `25 passed、6 skipped`。

当前结论是“本地实现完成、受控环境待验收”。真实飞书应用凭据、回调地址、租户配置和公司环境联调尚未执行；不得把本地测试结果写成公司现场通过。

最后同步日期：2026-07-31。
