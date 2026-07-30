> 状态：尚未启动  
> 最后同步：2026-07-30

Phase 1 只有在 Phase 0 正式退出评审通过后才能启动。当前页面仅记录候选范围，不代表已经批准实施。

## 候选范围

- 初始化 Vue 3、FastAPI 和 MySQL 项目骨架。
- 使用 Alembic 建立数据库迁移基线。
- 实现管理员和普通用户两级角色。
- 接入飞书 OAuth 登录。
- 从飞书多维表格单向同步医院主数据。
- 建立医院、远程环境、工作空间、租约、会话和审计的核心模型。
- 验证 MySQL 8.4 LTS，并完成正式版本决策。

## 前置决策

- MySQL UUID 存储形式。
- 凭据加密与密钥管理方案。
- Guacamole 会话事件同步方式。
- Windows 正式版本与授权方式。

## 权威来源

- `docs/project/ROADMAP.md`
- `docs/project/BACKLOG.md`
- `docs/v0.2/09-Codex开发说明.md`
