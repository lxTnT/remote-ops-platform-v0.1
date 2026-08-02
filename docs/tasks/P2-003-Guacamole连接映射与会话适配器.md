# P2-003：Guacamole 连接映射与会话适配器

## 状态

`FOLLOW_UP`

本地实现已合入主线 `3ba3ab6`（实现候选 `9deb986`），负责把已存在的工作空间实例、租约和 `RemoteSession` 模型接到受控的 Guacamole 适配边界。个人电脑本地自动化验证不等同于公司 Ubuntu、Guacamole、Proxmox 或医院网络现场验收；真实联调证据取得前，任务不得标记 `DONE`。

2026-08-02 按 D-034 拆分为：

- `P2-003A`：浏览器入口与启动合同；
- `P2-003B`：Guacamole 1.6.0 认证/Listener 扩展 POC；
- `P2-003C`：Gateway 服务、幂等票据与事件可靠性；
- `P2-003D`：Compose 网络、Secret 隔离与离线交付；
- `P2-003E`：公司 Ubuntu 真实 Guacamole 闭环验收。

在 A～D 完成并冻结前，不得生成正式交付 ZIP；Provider 已实现但 Gateway、浏览器入口或扩展未实现时不得进入最终包。

## 目标

在不绕过医院 VPN/医院堡垒机、不实现资产级 SSH/RDP 代理的前提下，实现：

1. 一个工作空间实例到一个受控 Guacamole 连接入口的映射；
2. 租约持有者通过统一 API 启动自己的远程会话；
3. Guacamole 连接/断开事件与 `RemoteSession`、租约状态机联动；
4. 外部不可用、重复事件、越权和会话状态不一致时 fail-closed、可审计且不泄露凭据。

## 依赖

- P2-001：工作空间实例、租约、断线宽限和释放闭环已合入主线。
- P2-002：Proxmox 外部状态适配器已合入主线；新租约分配的外部状态门禁不可被本任务绕过。
- DEV-002：MySQL 8.4、InnoDB、`utf8mb4`、UUID `BINARY(16)` 和现有 `remote_sessions` 表为正式基线。
- Guacamole POC：仅作为浏览器 RDP/文件策略的环境证据，不把 POC 的独立 MySQL 8.0 当作正式业务数据库基线。

## 本任务范围

### 1. 适配器协议与 Fake

- 定义业务层可依赖的 Guacamole provider/protocol，不允许业务代码拼接 Guacamole 私有 HTTP 细节。
- 提供可注入的 `FakeGuacamoleProvider`，覆盖成功、不可用、超时、非预期响应、重复会话和断线事件。
- 如实现 HTTP provider，只允许调用任务明确列出的受控端点/操作；不得提供任意 URL、任意 HTTP method 或管理员控制台代理。
- 连接入口返回平台内部的短期、受控引用或前端跳转信息，不返回 Guacamole 管理 Token、长期凭据、密码、完整敏感 URL 或原始响应。

### 2. 连接映射

- 使用 `WorkspaceInstance.guacamole_connection_id` 作为已有 Guacamole 连接映射；不存在或已停用时拒绝启动并返回稳定错误码。
- 启动请求必须绑定一个当前用户拥有的有效租约，并校验租约对应的远程环境、工作空间实例和 Proxmox 外部状态门禁。
- 不创建医院资产目录，不绕过医院堡垒机，不直接代理医院服务器的 SSH/RDP；Guacamole 工作空间内部仍由运维人员按医院现有流程访问 VPN 和 Web 堡垒机。
- 启动操作必须幂等：同一租约和幂等键只创建一条持久化启动意图；不同租约不能复用同一活动 Guacamole 会话。
- 启动成功只表示受控 provider 已接受可重试的短期启动引用；只有收到并认证的 connect 事件后，才创建 `RemoteSession` 和进入 `IN_USE`。
- 启动意图必须在 provider 调用前持久化，重试必须复用同一 `launch_reference`；provider 成功但本地后续失败时不得创建第二个外部入口。

### 3. 会话生命周期

- 连接成功事件创建一条 `RemoteSession`，关联 `lease_id` 与唯一 `guacamole_session_id`，记录连接时间。
- 重复的相同连接事件必须安全幂等；相同 Guacamole 会话 ID 指向不同租约时拒绝并记录冲突审计。
- 断开事件只允许结束属于该租约且未结束的会话，记录脱敏的 `disconnect_reason` 和断开时间，并调用现有租约服务进入 `DISCONNECTED`。
- 租约释放必须继续遵守 P2-001：活动 `RemoteSession` 存在时不能完成普通释放；断开后才能完成释放并归还实例/占用槽位。
- 过期任务不得回收仍有活动 `RemoteSession` 的租约；强制释放按现有管理员流程执行并保留审计。

### 4. API 与审计边界

- 实现 `POST /api/v1/leases/{id}/launch` 或与 V0.2 约定等价的启动边界。
- 启动只允许当前租约持有者；管理员不能借用普通用户租约启动会话，管理员控制仍使用现有受控强制释放边界。
- 接收 Guacamole 生命周期通知时必须有明确的来源校验/签名或受控内部调用边界；不得接受匿名伪造事件。
- 所有成功、拒绝、外部失败、重复事件和断线均写脱敏审计；不得记录 Token、密码、验证码、医院地址、真实 VM 地址或原始响应。
- 稳定错误码至少覆盖：`GUACAMOLE_NOT_CONFIGURED`、`GUACAMOLE_UNAVAILABLE`、`GUACAMOLE_SESSION_CONFLICT`、`LEASE_FORBIDDEN`、`LEASE_NOT_ACTIVE`、`REMOTE_SESSION_NOT_FOUND`、`REMOTE_EVENT_UNAUTHORIZED`。

### 5. 外部失败策略

- Guacamole 超时、网络错误、证书失败或非预期响应时，不创建 `RemoteSession`，不把租约标为 `IN_USE`，不释放或重新分配已获取的实例；返回 `GUACAMOLE_UNAVAILABLE` 并保留租约在可重试的当前状态。
- 失败重试必须有明确上限和幂等键；不得因重试产生多个连接入口或多个 `RemoteSession`。
- `FAILED` 启动意图在未过期且未达到 `guacamole_launch_max_attempts` 时属于可重试状态；同一幂等键复用原 `launch_reference`，换新幂等键不得绕过该失败意图。达到上限或过期后稳定拒绝。
- 断线通知缺失时，仍由 P2-001 的续用/释放/过期规则兜底；不得依赖内存状态作为唯一事实来源。

## 明确不做

- 不自动安装、登录或切换医院 VPN。
- 不采集、绕过或自动填写短信验证码、MFA、硬件密钥或人工审批。
- 不绕过或替代医院 Web 堡垒机。
- 不实现 V1 范围外的 SSH/RDP 资产级代理、资产发现、批量命令或通用文件上传接口。
- 不暴露 Guacamole 管理控制台，不在平台长期保存 Guacamole 管理凭据。
- 不修改 Proxmox VM，不把 Guacamole 状态覆盖 `WorkspaceInstance.status` 或 P2-002 外部快照。
- 不新增第二套医院主数据；医院名称和唯一标识仍来自飞书同步缓存。
- 不在个人电脑访问公司 Ubuntu、Proxmox、Guacamole、医院 VPN 或真实凭据。
- 不生成最终公司交付 ZIP；交付包必须在审查、主线冻结和发布门禁通过后单独生成。

## 建议接口/数据边界

### 启动结果

启动响应只返回：

- `lease_id`；
- `workspace_instance_id`；
- 平台生成的短期启动引用或受控跳转信息；
- 当前会话状态/过期时间（如适用）。

不得返回：Guacamole 管理 Token、连接密码、医院 VPN 凭据、原始 Guacamole 响应。

启动响应不返回 `remote_session_id`；该字段只允许出现在受控内部 connect/disconnect 事件确认中。

### `RemoteSession`

优先复用现有字段：

- `lease_id`；
- `guacamole_session_id`；
- `connected_at`；
- `disconnected_at`；
- `disconnect_reason`。

只有在现有模型无法表达幂等/来源校验且通过任务书变更登记后，才新增字段或迁移；任何迁移必须兼容 MySQL 8.4，不能用 SQLite 代替运行时证据。

## 验收标准

### 本地自动化验收

- Fake provider 覆盖成功、未配置、超时、不可用、非预期响应、重复启动、重复连接、断开和伪造事件。
- `launch` 只允许当前租约持有者，租约不存在、归属不符、已释放/过期/RELEASING 时稳定拒绝。
- 启动成功只创建一条持久化启动意图并保持租约 `LEASED`；只有认证 connect 事件才创建一条对应 `RemoteSession` 并使租约进入 `IN_USE`；重复调用不重复创建 provider 入口或平台启动意图。
- `CONFIGURING`、`MAINTENANCE`、`DISABLED` 等非 `ENABLED` 远程环境在 launch/connect 两条路径均稳定拒绝，且不改变租约、启动意图或会话状态。
- 启动请求缺少幂等键、复用幂等键但参数不一致、超过重试上限时稳定拒绝；provider 失败将启动意图标记失败但保留租约可重试状态。
- 连接/断开事件能正确调用现有 `mark_in_use`、`mark_disconnected` 和 `complete_release` 边界；活动会话阻止普通释放。
- 同一 `guacamole_session_id` 对应不同租约时拒绝；未知或未授权事件不修改业务状态。
- 外部不可用时不创建会话、不把租约改成 `IN_USE`、不释放实例、不破坏已有租约/槽位。
- 响应、异常和审计中无 Token、密码、验证码、完整敏感 URL、真实医院信息或原始外部响应。
- 代码没有任意 Guacamole URL/method passthrough，也没有医院资产级 SSH/RDP 代理路径。
- 后端定向测试、全量测试、Ruff、格式检查和敏感扫描通过；主线既有 `mypy` 基线错误不得被误报为本任务通过。

### 公司受控环境验收

- 在公司 Ubuntu/Guacamole/Proxmox 受控环境，以脱敏配置验证至少一个工作空间连接、断开、重复连接和租约释放闭环。
- 记录 Guacamole 版本、Ubuntu/Docker/Compose 版本、测试时间、脱敏结果和回滚步骤。
- 验证外部不可用或断线后的保留/重试行为；不得使用真实医院凭据或把敏感数据带回个人电脑。
- 在上述证据取得前，任务状态保持 `FOLLOW_UP`，不能写成公司环境 `PASS` 或 `DONE`。

## 交付物

- Guacamole provider/protocol、Fake provider、服务/API 边界和自动化测试。
- 必要时的 MySQL 8.4 Alembic 迁移、迁移回滚说明和脱敏验证脚本。
- 无真实凭据的 `.env.example`、公司 Ubuntu 执行手册、事件/回滚说明。
- 变更说明、测试证据、未执行项和风险影响；不包含最终交付 ZIP。

## 允许修改目录

- `backend/app/guacamole/`
- `backend/app/api/`
- `backend/tests/`
- `gateway/`
- `deploy/`
- `tools/`
- `docs/`

跨阶段目录、共享项目台账和发布脚本必须按 `RELEASE-CHECKLIST.md` 单独审查。

## 风险与后续门禁

- Guacamole 多版本 API/认证差异必须通过 provider 隔离，不能把版本细节泄露到业务层。
- P2-001 的 MySQL 8.4 双连接竞争和 P2-002 的 Proxmox 只读现场验证仍是独立门禁；本任务不得用本地 Fake 结果替代。
- 真实医院网络、VPN、堡垒机和长期会话稳定性仍属于受控环境/正式上架后的后续验证。

## 当前实现与验证记录

- 本地实现已增加 `app/guacamole/provider.py` 的窄协议、`FakeGuacamoleProvider`、受控 HTTPS gateway provider 和默认 fail-closed provider；业务层没有任意 URL/method passthrough、Guacamole 管理控制台或长期凭据字段。
- 受控 gateway 合同固定为 HTTPS `POST /v1/launches`：只发送已配置连接 ID、租约 UUID、短期启动引用和过期时间，要求网关原样返回启动引用；应用侧支持受控 CA 只读挂载、超时、禁止重定向和脱敏失败分类。P0 Guacamole Compose 不等同于该 gateway。
- 已增加持久化 `guacamole_launch_intents`（MySQL 8.4 Alembic `20260801_0009`）：provider 调用前写入幂等键、请求指纹、短期 `launch_reference` 和重试状态；重试复用同一引用。
- 已增加 `POST /api/v1/leases/{id}/launch`：仅租约持有者可启动，使用 `WorkspaceInstance.guacamole_connection_id`，启动返回 `PENDING` 的平台内部引用，不回显 `remote_session_id`、Guacamole Token、密码或原始响应；收到 connect 事件前不会创建 `RemoteSession` 或进入 `IN_USE`。
- 已增加受控内部事件边界 `POST /api/v1/guacamole/events/connect`、`POST /api/v1/guacamole/events/disconnect`，使用 `X-Guacamole-Event-Key` 校验；连接/断开、重复事件、越权、冲突、外部不可用和 Proxmox 外部状态不安全均有稳定错误码及脱敏审计。
- 缺失或错误事件密钥在 API 层写入 `GUACAMOLE_EVENT_AUTH_REJECTED` 脱敏审计；不记录密钥或请求原文。
- 已复用 P2-001 的 `mark_in_use`、`mark_disconnected`、`complete_release`：活动 `RemoteSession` 阻止普通释放，断开后进入宽限状态；`RELEASING` 租约在最后一个活动会话断开后完成释放。
- provider 失败/超时不会丢弃启动意图：未过期且未达上限时，同一幂等键复用同一个 `launch_reference` 重试；达到上限或意图过期后稳定拒绝。换新幂等键不会绕过可重试失败意图，避免产生第二个外部入口。`FAILED` 表示上次 provider 调用失败，但在上述条件满足时仍是可重试状态。
- 过期 `FAILED` 意图会先标记为 `EXPIRED` 并写审计，然后立即返回 `GUACAMOLE_LAUNCH_EXPIRED`；即使换用新幂等键也不会创建新意图或调用 provider。
- 未配置 `guacamole_connection_id` 的启动返回 `GUACAMOLE_NOT_CONFIGURED`，并写入不含密钥/原始响应的脱敏拒绝审计。
- 本地定向测试：provider 15 passed；Guacamole 适配器与 provider 组合 28 passed；后端全量 117 passed、10 skipped；Ruff、格式和目标模块 `mypy` 通过。SQLite 迁移测试覆盖新表，但 MySQL 8.4 运行时证据仍需公司环境复验。
- 默认未配置 gateway 时仍 fail-closed；未在个人电脑连接公司 Ubuntu、Guacamole、Proxmox 或医院网络。真实 gateway 部署、Guacamole 连接/断开受控联调和 MySQL 8.4 运行时证据待公司环境执行，任务保持 `FOLLOW_UP`。
