# P2-002：Proxmox VM 状态适配器

## 状态

`FOLLOW_UP`（本地只读实现已完成；公司 Proxmox 只读 Token、网络和证书验证待执行）

## 目标

在不启停、删除或修改真实 VM 的前提下，建立平台工作空间实例与 Proxmox VM 实际状态之间的只读适配边界，为后续租约分配和管理员看板提供可审计的外部状态快照。

## 依赖

- P2-001：工作空间实例、租约和状态边界已合入主线。
- DEV-002：`workspace_instances` 使用 `proxmox_node` 与 `proxmox_vm_id` 作为外部映射。
- 公司执行环境：Proxmox API 地址、只读 API Token 和网络放行仅由公司执行会话填写，不进入 Git 或个人电脑。

## 本任务范围

1. 定义 Proxmox 只读适配器协议和可控 Fake 实现；业务服务不得直接依赖 Proxmox 私有 HTTP 细节。
2. 实现只读 VM 状态读取：节点、VM ID、名称、运行状态、基础健康字段和采集时间。
3. 为 `workspace_instances` 增加外部状态快照字段及 Alembic 迁移；快照与业务租约状态分离，不能用外部状态覆盖 `LEASED`、`IN_USE`、`DISCONNECTED` 或 `RELEASING`。
4. 提供管理员触发单实例刷新或等价的受控服务边界；普通用户不能触发外部刷新，响应不得回显 Token、完整 API URL 或医院敏感信息。
5. Proxmox 不可用、超时、证书失败或返回异常时：保留最后成功快照，记录脱敏审计和明确错误码，不把未知状态误写成 `AVAILABLE`。
6. P2-001 新租约分配必须 fail-closed：仅允许存在最近的 `RUNNING` 快照且没有更新的刷新失败证据的实例；无快照、`STOPPED`、`UNKNOWN`、过期快照或刷新失败均拒绝新分配并记录 `VM_EXTERNAL_STATUS_UNSAFE`，不释放或修改已有租约。
7. 使用 HTTPS、证书校验、最小权限 Token、连接和读取超时；日志只记录节点/VM ID 的非敏感摘要和错误类别，不记录 Token。
8. 只读限制必须由代码和测试同时保证：不得实现 start、stop、shutdown、delete、clone 或修改配置调用。

## 明确不做

- 不启停、删除、克隆或修改 Proxmox VM。
- 不接入医院网络、VPN、医院堡垒机或 Guacamole。
- 不改变 P2-001 的租约获取、续用、释放和强制释放流程。
- 不在个人电脑连接公司 Proxmox；真实 Token、地址、VM 名称和公司网络信息不得进入仓库。
- 不生成最终公司交付包；交付包由项目经理在任务审查通过后按最新主线冻结提交生成。

## 建议数据边界

外部快照至少包含：

- `proxmox_status`：`RUNNING`、`STOPPED`、`UNKNOWN` 等受控枚举。
- `proxmox_status_reason`：短的脱敏原因类别，不保存原始响应。
- `proxmox_last_synced_at`：最近成功采集时间。
- `proxmox_last_error_at`：最近一次采集失败时间（可空）。

业务 `WorkspaceInstance.status` 仍由工作空间/租约状态机管理。Proxmox 返回 `STOPPED` 或 `UNKNOWN` 时不得自动把有活动租约的实例标为可分配；是否将无租约实例置为 `OFFLINE` 必须有明确、可测试的安全策略。

## 验收标准

- Fake 适配器覆盖 running、stopped、unknown、超时、证书失败和 malformed response。
- 成功刷新保存快照和采集时间；失败刷新保留上一份成功快照并产生稳定错误码/脱敏审计。
- 管理员刷新边界通过认证与角色检查；普通用户被拒绝。
- 业务状态与外部状态分离；有活动租约的实例不会因外部刷新被错误释放或重新分配。
- P2-001 新租约分配对无快照、`STOPPED`、`UNKNOWN`、过期快照和刷新失败均 fail-closed；错误码稳定，已有租约不受影响。
- 测试确认不存在任何写 Proxmox API 方法或启停路径；请求方法仅允许 GET。
- 本地后端测试、Ruff、格式检查和敏感信息扫描通过；不得把个人电脑本地结果写成公司 Proxmox 验收通过。
- 公司执行会话另行使用受控只读 Token 做最小单 VM 刷新验证，回传脱敏结果；在此证据取得前任务保持 `FOLLOW_UP`。

## 交付物

- Proxmox adapter/provider、服务边界、API/错误码和测试。
- Alembic 迁移及 MySQL 8.4 兼容验证。
- 无真实凭据的 `.env.example`、公司执行手册和回滚说明。
- 变更说明、测试证据和未执行项；不包含最终交付 ZIP。

## 当前实现与本地验证记录

- provider/service/API 已隔离：`HttpProxmoxProvider` 仅构造 HTTPS GET 状态读取；`FakeProxmoxProvider` 用于脱敏本地验证。
- `workspace_instances` 增加 Proxmox 外部状态快照字段和 `20260801_0008` Alembic 迁移；快照不覆盖业务 `status`、租约或占用槽位。
- 成功刷新记录状态、健康字段和最近成功时间；失败只记录最近失败时间/错误类别，保留上一成功快照并写脱敏审计。
- 管理员刷新接口：`POST /api/v1/workspace-instances/{instance_id}/proxmox-refresh`；普通用户由服务端角色依赖拒绝。响应不回显 Token、完整 API URL、原始响应或外部凭据。
- 本地验证：P2-002 定向测试覆盖只读 HTTP、快照保留、管理员权限、无快照/停止/未知/过期/刷新失败分配拒绝及静态负向检查；全量后端测试与 MySQL 现场门禁结果以本提交验证记录为准。
- MySQL 8.4 迁移/约束验证不能由 SQLite 代替；个人电脑未连接公司 MySQL 时保持 `PENDING`，由公司 Ubuntu 执行 `RUN_MYSQL_RUNTIME_TESTS=1` 的真实 MySQL 门禁并回传脱敏结果。
- `mypy backend/app` 仍报告主线既有的 2 个基线错误（`core/config.py` Settings 构造、`api/sync.py` 响应类型），本任务未新增错误。
- 待现场验证：公司 Ubuntu 上使用受控只读 Token 完成单 VM 刷新、证书/网络最小权限和失败保留证据；未取得证据前保持 `FOLLOW_UP`。
