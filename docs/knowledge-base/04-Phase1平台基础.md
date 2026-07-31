> 状态：已启动
> 最后同步：2026-07-31

Phase 0已按D-024退出，Phase 1基础开发已启动。

个人电脑 Docker Desktop 构建环境已就绪并通过 WSL2、Linux containers 和 `linux/amd64` 验证；公司 Ubuntu 仍只接收离线镜像包并执行导入、启动和验收。

公司侧交付规则已调整为每个阶段只接收一个总 ZIP；总包内附部署、校验、回滚和结果回传说明，详见 `docs/delivery/DELIVERY-TO-COMPANY.md` 与 Git 决策 D-028。

DEV-001-PKG 已完成个人环境构建：总包内直接包含 `code/`、根级 `deploy/`、镜像 TAR、Manifest/SHA 和公司交付说明；最终 handoff 目录只保留一个总 ZIP及必要的非压缩校验/报告文件。公司 Ubuntu 导入、Compose运行和真实MySQL 8.4验收仍待执行。

DEV-001-DEPLOY 已补齐 Ubuntu 单节点统一 Bash 入口 `deploy/dev/scripts/ubuntu-deploy.sh`；`deploy` 负责前置检查、离线镜像校验/导入、Compose 配置和 MySQL 启动，`validate` 才执行迁移、回滚和备份恢复。当前不引入 Ansible。

## 候选范围

- 初始化Vue 3、FastAPI和MySQL 8.4 LTS项目骨架。
- 使用 Alembic 建立数据库迁移基线。
- 实现管理员和普通用户两级角色。
- 接入飞书 OAuth 登录。
- 从飞书多维表格单向同步医院主数据。
- 建立医院、远程环境、工作空间、租约、会话和审计的核心模型。
- 验证MySQL 8.4 LTS驱动、迁移和备份恢复能力；正式版本已由D-020/ADR-0025确定。

## 前置决策

- MySQL UUID 存储形式。
- 凭据加密与密钥管理方案。
- Guacamole 会话事件同步方式。
- Windows 正式版本与授权方式。

## 权威来源

- `docs/project/ROADMAP.md`
- `docs/project/BACKLOG.md`
- `docs/v0.2/09-Codex开发说明.md`
