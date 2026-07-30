# DEV-001：Phase 1基础工程初始化

状态：IN_PROGRESS
执行方式：个人电脑独立Codex工作树开发
验收方：当前项目经理会话

## 目标

建立可持续开发的 Vue 3、FastAPI、MySQL 单仓库基础工程，使后续领域模型、飞书集成和工作空间管理任务可以在统一约束下开发、测试和交付。

## 开始前必须阅读

- `AGENTS.md`
- `docs/v0.2/README.md`及其引用文档
- `docs/project/STATUS.md`
- `docs/project/BACKLOG.md`
- `docs/project/DECISIONS.md`
- `docs/project/RISKS.md`
- 本任务书

## 任务范围

1. 盘点当前仓库结构和本机可用的Node.js、Python、Docker能力，不假设可以访问公司环境。
2. 建立前端基础工程：Vue 3、TypeScript、Vite，包含最小首页、健康状态展示、构建和测试入口。
3. 建立后端基础工程：FastAPI、SQLAlchemy 2、Alembic、MySQL驱动，包含统一配置、日志、错误响应和`/health`接口。
4. 建立MySQL开发环境配置，遵守InnoDB、utf8mb4和Alembic迁移约束；不得提交真实密码。
5. 建立后端单元测试、前端基础测试、格式检查和静态检查命令。
6. 提供`.env.example`、本地启动说明和可复现验证命令。
7. 按D-020/ADR-0025使用MySQL 8.4 LTS，并验证SQLAlchemy、驱动、Alembic和基础备份恢复能力；Guacamole POC的MySQL 8.0不在本任务升级。
8. 更新与本任务直接相关的开发文档；架构或范围变化必须提出ADR建议，不得自行扩大范围。

## 建议目录边界

```text
backend/
frontend/
deploy/dev/
docs/development/
```

可以根据现有仓库事实微调，但必须在交付说明中解释。

## 不在本任务范围

- 不实现飞书OAuth登录。
- 不连接或同步飞书多维表格。
- 不实现医院、远程环境、工作空间或租约业务模型。
- 不集成Proxmox或Guacamole API。
- 不自动登录VPN，不处理验证码或MFA。
- 不访问公司内网、PVE、Ubuntu/Windows VM或医院网络。
- 不提交真实IP、医院信息、账号、密码、Token或密钥。

## 验收标准

- 前端能够安装依赖、运行测试并完成生产构建。
- 后端能够安装依赖、运行测试和静态检查，并启动`/health`接口。
- Alembic能够在空数据库上执行升级；迁移具备可回滚基线。
- MySQL连接明确使用`utf8mb4`，表默认使用InnoDB。
- 本地开发配置不含真实Secret，仓库忽略规则覆盖运行配置和生成物。
- README包含Windows PowerShell 5.1可执行的本地启动、测试和停止步骤；交付包另须包含可在公司Ubuntu 24.04 VM执行的校验、启动、迁移、备份恢复和停止手册。
- 交付报告列出修改文件、验证结果、未解决问题、MySQL 8.4兼容验证结果及对决策/风险的影响。

## Git与交付要求

- 使用独立工作树和`codex/`前缀分支。
- 只提交本任务范围内文件，不修改或提交用户的`.agents/`、`skills-lock.json`。
- 完成后提交代码并回传commit hash，由项目经理审查后决定是否合入主分支。
- 若本机缺少Docker或其他依赖，先完成不依赖该能力的实现与静态验证，并明确列出未执行项，不伪造PASS。
