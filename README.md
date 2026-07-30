# 医院远程运维接入平台

版本：V0.2（开发前基线）

## 文档入口

当前有效文档位于 [docs/v0.2/README.md](docs/v0.2/README.md)。历史 V0.1 文档已归档至 [docs/v0.1/README.md](docs/v0.1/README.md)，遇到冲突时以 V0.2 为准。

项目推进信息位于 [docs/project/STATUS.md](docs/project/STATUS.md)，路线图和待办分别见 [docs/project/ROADMAP.md](docs/project/ROADMAP.md) 与 [docs/project/BACKLOG.md](docs/project/BACKLOG.md)。

飞书个人知识库的版本化内容镜像位于 [docs/knowledge-base/README.md](docs/knowledge-base/README.md)。技术规格仍以 V0.2、项目管理文档、ADR、脚本和验收报告为权威来源。

## 项目定位

医院远程运维接入平台不是替代医院VPN或堡垒机，而是建设统一远程运维入口，将医院远程访问环境集中管理。

## 第一阶段目标

-   10家医院试点
-   通过统一入口进入医院远程工作空间
-   降低VPN环境准备时间
-   管理远程环境使用状态

## 技术方向

-   部署：公司机房优先
-   虚拟化：Proxmox VE（MVP基线）
-   工作空间：Windows VM
-   远程访问：Apache Guacamole
-   后端：FastAPI（建议）
-   前端：Vue3
-   数据库：MySQL 8.4 LTS

## 当前边界

第一阶段不实现：

- VPN自动登录
- SSH代理
- 替代医院堡垒机
- 自动MFA处理

## 本地开发

Phase 1 基础工程位于 `backend/`、`frontend/` 和 `deploy/dev/`。个人电脑本地验证步骤见 [docs/development/README.md](docs/development/README.md)；公司 Ubuntu 24.04 VM 的交付、MySQL 8.4 运行时验收和回滚步骤见 [deploy/dev/UBUNTU-24.04-RUNBOOK.md](deploy/dev/UBUNTU-24.04-RUNBOOK.md)。
