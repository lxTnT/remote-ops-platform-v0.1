# Codex项目协作说明

## 权威文档

- 当前需求和架构基线：`docs/v0.2/README.md`
- 项目路线和任务：`docs/project/ROADMAP.md`、`docs/project/BACKLOG.md`
- 决策与风险：`docs/project/DECISIONS.md`、`docs/project/RISKS.md`
- 当前状态：`docs/project/STATUS.md`

V0.1仅为历史归档。发生冲突时，以V0.2及更新的决策记录为准。

## 开发边界

- 不实现VPN自动登录、验证码采集或MFA绕过。
- 不绕过或替代医院堡垒机。
- 不实现V1范围外的SSH/RDP资产代理。
- 医院主数据仅从飞书多维表格同步，不在平台创建第二套医院主数据。
- 数据库使用MySQL 8.0、InnoDB、utf8mb4和Alembic迁移。
- 任何真实凭据、Token、密钥、医院敏感信息不得进入Git。

## 多会话协作

- 每个开发会话只执行一个任务单规定的范围。
- 开始前读取V0.2文档、项目状态和对应任务书。
- 并行任务使用独立Git分支或worktree，避免直接覆盖其他任务。
- 完成时报告修改文件、验证结果、未解决问题和对文档/决策的影响。
- 架构或范围变化先登记决策，不在实现中静默改变。

