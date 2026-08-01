# QA-001 测试矩阵与结果摘要

版本：P2-001 工作空间调度与租约闭环本地基线（2026-08-01）
适用环境：个人电脑本地、脱敏 SQLite fixture 和临时 Docker MySQL 8.4；不代表公司 Ubuntu、飞书或医院现场通过。
测试原则：关键行为优先，覆盖率数字不能替代行为验收。

## 结果状态

- `PASS`：本地自动化测试已覆盖且当前通过。
- `PENDING`：实现或现场条件尚未具备；必须保留为门禁，不得以相近测试替代。
- `BLOCKED`：存在明确阻断缺陷，需要修复后才能继续。

## 已覆盖门禁

| 范围 | 场景 | 测试位置 | 状态 | 证据/说明 |
|---|---|---|---|---|
| OAuth | 普通用户登录、重复登录幂等、登出后失效 | `backend/tests/test_auth.py` | PASS | 服务端会话、用户唯一映射、审计 |
| OAuth | 禁用用户拒绝建立会话 | `backend/tests/test_auth.py` | PASS | `AUTH_USER_DISABLED` |
| OAuth | state、provider 失败和敏感信息不落日志 | `backend/tests/test_auth.py` | PASS | 未使用真实凭据 |
| 同步 | 4000 条分页、改名幂等、单条坏数据继续 | `backend/tests/test_sync.py` | PASS | 合成记录、单批次统计 |
| 同步 | 停用/缺失软停用，源不可用保留缓存 | `backend/tests/test_sync.py` | PASS | 远程环境和审计历史不删除 |
| 同步 | 重复触发、异常收尾、失败锁释放 | `backend/tests/test_sync.py` | PASS | 不产生重叠运行批次 |
| 医院可见性 | 普通用户仅见已启用远程环境；管理员可筛选全部状态 | `backend/tests/test_sync.py` | PASS | 不新增 `hospitals.remote_enabled` |
| 远程环境 API | 管理员 CRUD、普通用户只读、状态过滤、稳定错误码 | `backend/tests/test_remote_environments.py` | PASS | 44 项后端门禁包含此范围 |
| 远程环境 API | VPN/堡垒机原文不回显，校验错误不回显输入值 | `backend/tests/test_remote_environments.py` | PASS | 仅返回 `*_configured` |
| 数据模型 | 固定/池化归属互斥、外键、MySQL InnoDB/utf8mb4 | `backend/tests/test_domain_models.py`, `test_mysql_runtime_constraints.py` | PASS/PENDING | SQLite 与迁移静态检查 PASS；MySQL 8.4 运行时及公司 Ubuntu 现场待受控验证 |
| 租约持久化 | 状态枚举、预计结束时间约束、释放时间约束 | `backend/tests/test_qa001_baseline.py` | PASS | 4 个 QA-001 保护性测试 |
| 租约持久化 | 当前占用槽位单实例唯一；释放槽位后保留历史并允许替换 | `backend/tests/test_domain_models.py`, `test_qa001_baseline.py` | PASS | 应用层不能只依赖“先查再写” |
| 并发 | MySQL 双连接同时插入同一占用槽位最多一个成功 | `backend/tests/test_mysql_runtime_constraints.py` | PENDING | 当前个人机未执行 MySQL 8.4 双连接门禁；需在公司 Ubuntu/受控环境用 `RUN_MYSQL_RUNTIME_TESTS=1` 运行 |

## P2-001 行为门禁与后续适配器门禁

以下行为已由 P2-001 服务/API 或 SQLite 行为测试覆盖；MySQL 双连接和外部适配器仍单独保留门禁。QA-001 不把数据库枚举测试当作流程验收：

| 范围 | 必须覆盖行为 | 当前状态 | 进入条件 |
|---|---|---|---|
| 工作空间状态机 | `PROVISIONING → AVAILABLE → LEASED → IN_USE`、断线宽限、`RELEASING` 清理等待、维护/离线/异常禁止分配 | PASS | `backend/tests/test_workspace_leases.py`；外部适配器状态同步待 P2-002/P2-003 |
| 租约获取 | 固定/池化选择、持久化幂等重放、兼容性筛选、无可用实例稳定返回 `WORKSPACE_BUSY`/`VM_OFFLINE` | PASS | SQLite API/service 行为测试；MySQL 双连接竞争为现场门禁 |
| 租约续用 | 仅当前租约用户可续用；带持久化幂等键的重复续用可安全重试；键复用参数变化稳定失败 | PASS | `backend/tests/test_workspace_leases.py` |
| 主动释放 | 重复释放幂等；释放后删除占用槽位但保留历史 | PASS | `backend/tests/test_workspace_leases.py` |
| 强制释放 | 仅管理员、二次确认、原因必填、审计记录完整 | PASS | `backend/tests/test_workspace_leases.py`；API 要求 `confirmed=true`，前端仍需提供确认交互 |
| 错误状态 | `MAINTENANCE`、`OFFLINE`、`ERROR`、异常会话不应被误分配 | PASS | `backend/tests/test_workspace_leases.py` |
| 状态一致性 | AVAILABLE 实例存在孤立 active RemoteSession 时标记 `ERROR`、禁止分配并返回 `WORKSPACE_SESSION_INCONSISTENT` | PASS | `backend/tests/test_workspace_leases.py`；外部会话适配器仍待后续门禁 |
| 端到端并发 | 两个真实 API 请求竞争同一实例，最多一个租约成功 | PENDING | `test_mysql_runtime_constraints.py` 已加入真实 service 双连接探针，需 `RUN_MYSQL_RUNTIME_TESTS=1` 在 MySQL 8.4 运行 |

## 未覆盖项与风险

1. 本地默认测试使用合成 SQLite；MySQL 8.4 双连接运行时探针当前未在个人机执行，必须保留为 PENDING 并在公司 Ubuntu/受控环境取得证据。
2. 没有访问真实飞书、Proxmox、Guacamole、医院网络或真实凭据；这些属于后续受控环境门禁。
3. P2-001 本地 SQLite 闭环已实现；不能用 SQLite 结果替代 MySQL 8.4 双连接或公司 Ubuntu 现场证据。
4. 测试结果未包含任何真实医院名称、地址、账号、Token、密钥或手机号。
