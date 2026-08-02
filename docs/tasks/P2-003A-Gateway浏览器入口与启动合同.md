# P2-003A：Gateway 浏览器入口与启动合同

状态：`FROZEN`（2026-08-02 设计冻结；实现、真实浏览器和公司环境门禁仍待后续任务）

基线：主线 `122fe997712b629287141a69ce2d1387c63e3ecc`
负责人：项目经理/架构评审

本任务只冻结跨组件合同，不实现 Gateway、Guacamole Java 扩展或浏览器页面，
不生成交付 ZIP。文中的 `MUST`/“必须”是 P2-003C～E 的验收约束；未取得现场
证据前，P2-003 和本任务不能标记为 `DONE`。

## 1. 范围、非范围与依赖

### 范围

- 冻结 API→Gateway 的固定启动请求/响应 schema。
- 冻结一次性浏览器兑换、受控跳转和恢复语义。
- 冻结 `launch_reference` 的格式、TTL、幂等、重复兑换、过期和冲突行为。
- 冻结 Gateway→API connect/disconnect 事件字段、独立认证、重试和恢复语义。
- 冻结启动意图、`RemoteSession` 与 P2-001 租约状态机的映射、稳定错误码和安全约束。

### 非范围

- 不实现 Gateway 服务、前端页面、Guacamole Java 扩展或任何生产代码。
- 不访问 Guacamole 管理 API、Guacamole MySQL、guacd 或医院网络。
- 不实现 VPN 登录、MFA/验证码采集、医院堡垒机替代或资产级 SSH/RDP 代理。
- 不在本任务决定 Guacamole 1.6.0 扩展的 Java 类、认证参数、JAR 打包方式或连接
  参数注入细节；这些是 P2-003B 的明确依赖。

### 依赖与责任边界

| 依赖 | 本任务冻结的边界 | 依赖任务决定的内容 |
|---|---|---|
| ADR-0034 | Gateway 独立于 `guac-backend`，只提供受控入口；API/Gateway/事件使用不同密钥 | Compose 网络、运行时 Secret 和离线交付由 P2-003D 实现 |
| P2-001 | 租约持有者、租约锁、断线宽限和释放规则是业务事实来源 | 不因 Gateway 状态改变租约规则 |
| P2-003 当前 Provider | 固定 `POST /v1/launches`，请求四个字段，响应只回显 `launch_reference` | Gateway 票据存储、浏览器兑换和事件 outbox 由 P2-003C 实现 |
| P2-003B | 事件必须能提供 connection ID、launch reference、tunnel/session ID | 1.6.0 Listener 取得字段的具体 API、认证声明和跳转参数必须由 P2-003B POC 证明 |
| P2-003E | 真实浏览器兑换、连接、断开、重复事件和释放必须有脱敏证据 | 现场地址、凭据和真实配置不写入 Git |

## 2. 参与方、网络和秘密分类

```text
已认证用户浏览器
    │ 仅访问固定浏览器入口（由边缘路由转发）
    ▼
remote-ops-guacamole-gateway ──受控 Guacamole 浏览器/扩展入口──> Guacamole
    ▲                                     │
    │ HTTPS POST /v1/launches              │ connect/disconnect
    │                                     ▼
业务 API ──MySQL 8.4 业务状态/审计──────> 业务 API 事件端点
```

- Gateway 只能加入 `remote-ops-control` 网络；不得加入 `guac-backend`，不得访问
  Guacamole MySQL、guacd 或 Guacamole 管理控制台。
- API→Gateway 使用独立的 `X-Remote-Ops-Gateway-Key`；Gateway→API 事件使用独立的
  `X-Guacamole-Event-Key`。两把密钥不能复用，浏览器永远不能得到它们。
- 密钥、CA 和扩展配置只通过运行时只读挂载注入；不进入 Git、镜像、HTTP 响应、URL、
  审计摘要或日志。
- `connection_id` 是服务端已配置的 Guacamole 映射标识，不是浏览器可选择的医院资产
  标识；浏览器只拿到短期、不可解析的引用/票据。

## 3. API→Gateway 启动合同

### 3.1 业务 API 启动边界

`POST /api/v1/leases/{lease_id}/launch` 仍是用户入口，使用现有登录会话。请求和
响应冻结如下：

| 方向 | Schema | 约束 |
|---|---|---|
| Request | `{ "idempotency_key": "string" }` | JSON object、`extra=forbid`、去首尾空格后 1～128 字符；缺失/空白为 `GUACAMOLE_IDEMPOTENCY_KEY_REQUIRED` |
| Response 200 | `{ "lease_id": UUID, "workspace_instance_id": UUID, "launch_reference": "string", "status": "PENDING\|CONNECTED", "expires_at": RFC3339 }` | 不返回 `remote_session_id`、Guacamole Token、密码、完整 URL 或原始外部响应 |

API 必须先锁定租约、校验当前用户是租约持有人、远程环境为 `ENABLED`、实例映射
一致且 Proxmox 外部状态安全，再持久化启动意图；外部调用失败不能把租约改为
`IN_USE`。浏览器端只把 `launch_reference` 作为兑换凭据提交到固定 Gateway 浏览器
入口，不把它拼入可长期保存的链接或第三方跳转地址。

### 3.2 固定 Gateway 请求/响应

应用 Provider 只允许下面一个端点和一个方法；不得提供任意 URL/method passthrough：

```http
POST /v1/launches HTTP/1.1
Host: <受控 Gateway 主机>
Accept: application/json
Content-Type: application/json
X-Remote-Ops-Gateway-Key: <运行时 Secret>

{
  "connection_id": "<已配置连接映射>",
  "lease_id": "<UUID>",
  "launch_reference": "remote-launch:<UUID>",
  "expires_at": "2026-08-02T01:02:03Z"
}
```

请求 body **必须且只能**包含上述四个键。`expires_at` 使用 UTC RFC3339（`Z`），
`connection_id`、`launch_reference` 均为 1～255 字符；Gateway 不解析
`launch_reference` 的业务含义，只把它当作不透明值保存和比较。

成功响应（首次接受和相同请求重放均为 200）必须是：

```json
{"launch_reference":"remote-launch:<UUID>"}
```

响应 body **必须且只能**包含 `launch_reference`，并且与请求完全相同。Gateway
不得返回连接密码、Guacamole 管理 Token、目标地址、Cookie、长期 URL 或任何原始
Guacamole 响应。应用侧当前 `HttpGuacamoleGatewayProvider` 已按此窄协议校验响应。

Gateway 错误使用与 API 相同的脱敏 envelope：

```json
{"error":{"code":"GUACAMOLE_SESSION_CONFLICT","message":"Guacamole session conflicts","details":null}}
```

`message` 只能是稳定的非敏感文案；不得把上游响应、异常文本或 Secret 放入
`details`。API Provider 只按 HTTP 状态和稳定分类处理，不把 Gateway 原文透传给用户。

### 3.3 Gateway 端幂等和冲突

Gateway 以 `launch_reference` 为第一幂等键，以四元组
`(launch_reference, lease_id, connection_id, expires_at)` 为请求指纹：

| 场景 | Gateway 行为 | API/用户可见结果 |
|---|---|---|
| 首次四元组 | 持久化 `ISSUED` 启动记录，返回同一 reference | API 返回 `PENDING`；不创建 `RemoteSession` |
| 相同四元组重试 | 原子重放同一记录和 reference，不新建入口 | 200；不增加外部连接/事件 |
| 同 reference 但任一字段不同 | 拒绝，不覆盖原记录，不延长 TTL | 409，映射为 `GUACAMOLE_SESSION_CONFLICT` |
| reference 已过期 | 标记不可兑换，不重建新记录 | 409 `GUACAMOLE_LAUNCH_EXPIRED` |
| 缺失/错误 Gateway key | 不落启动记录 | 401/503；API 对外统一 `GUACAMOLE_UNAVAILABLE` 或配置错误 |

API 侧幂等键仍是“租约 + `idempotency_key`”。相同租约和相同请求指纹重放同一
启动意图；同一 key 携带不同连接映射为 `GUACAMOLE_IDEMPOTENCY_KEY_REUSED`；已有
可重试 `FAILED` 意图时换新 key 不得绕过它，必须使用原 key 重试。Provider 超时
而 Gateway 可能已经落库时，后续调用必须复用原 `launch_reference`，不能创建第二个
外部入口。

## 4. `launch_reference`、TTL 与浏览器一次性兑换

### 4.1 Reference 和有效期

- `launch_reference` 由 API 在持久化启动意图时生成，格式当前为
  `remote-launch:<UUIDv4>`；它是高熵不透明 bearer reference，不包含医院、VM、用户
  或连接信息。Gateway 不得依赖前缀解析授权。
- 有效期为 `min(租约 expected_end_at, 创建时刻 + guacamole_launch_ttl_seconds)`。
  当前配置默认 300 秒、允许范围 60～3600 秒；以 API 持久化的 `expires_at` 为业务
  截止时间。Gateway 使用 UTC 时钟，最多允许 30 秒时钟偏差校验，不得因重放或重定向
  延长有效期。
- 过期是硬截止：浏览器 redeem、Gateway launch 重放和 connect 事件均拒绝；不提供
  过期宽限。断线宽限（当前默认 900 秒）只属于 P2-001 租约释放，不延长 launch
  reference。
- HTTP、浏览器、Gateway 响应必须使用 `Cache-Control: no-store`；入口响应增加
  `Referrer-Policy: no-referrer` 和 `X-Content-Type-Options: nosniff`。

### 4.2 浏览器入口、兑换和跳转路径

浏览器入口使用固定路径，由边缘路由把该路径转发至 Gateway；入口不接受浏览器
自定义目标 URL、connection ID 或 API key。推荐的最小流程如下：

1. 用户调用 API launch，前端得到 `launch_reference` 和 `expires_at`。
2. 前端在同源/受控 Gateway 浏览器入口发起：

   ```http
   POST /v1/browser/redeem
   Origin: <受控平台 Origin>
   Content-Type: application/json

   {"launch_reference":"remote-launch:<UUID>","redeem_attempt_id":"<UUIDv4>"}
   ```

   `redeem_attempt_id` 由浏览器用 Web Crypto 生成，每次页面尝试固定一个值；不得
   使用用户可预测的时间戳或租约 ID。

3. Gateway 在同一事务中校验 reference、TTL、来源和未兑换状态，创建一个只用于本次
   浏览器跳转的短期 `browser_ticket`，把 reference 标为 `REDEEMED`，然后返回
   `303 See Other`：

   ```http
   Location: /v1/browser/sessions/<opaque-browser-ticket>
   Cache-Control: no-store
   ```

   `browser_ticket` 是 Gateway 生成、单连接、单浏览器、TTL 不超过 60 秒且不等同于
   Guacamole 管理 Token 的不透明值。Location 只能指向固定 allowlist 路径，不能采用
   请求中的 redirect URL。

   在标记 `REDEEMED` 前，Gateway 还必须向 API 做一次受控的 launch 授权校验（复用
   独立事件认证边界或等价的内部双向认证）：API 以 `launch_reference + lease_id`
   查找业务事实，仅对仍为 `LEASED`/断线宽限内 `DISCONNECTED` 且未过期的意图返回
   “允许”。授权查询失败、API 不可用、租约已 `RELEASING`/终态或 reference 已被
   API 释放时，Gateway 必须 fail-closed，不创建票据。P2-003C 需要把该校验实现为
   固定内部接口或等价的释放撤销握手，但不得依赖 Gateway 自己缓存的租约状态。

4. 浏览器访问 `/v1/browser/sessions/{browser_ticket}`。Gateway 将该票据交给受控的
   Guacamole 浏览器适配层，并跳转到固定的 Guacamole 浏览器入口；跳转中不得出现
   长期密码、管理 Token、目标主机地址或任意外部 URL。Guacamole 1.6.0 的具体路径、
   fragment/参数位置和声明格式由 P2-003B 决定，见第 8 节。

### 4.3 Redeem 重放、恢复和冲突

| 场景 | 处理 | 稳定结果 |
|---|---|---|
| 首次 reference + 新 attempt | 原子兑换一次，创建一个 browser ticket | 303；只允许对应连接继续建立 |
| 同 reference + 同 attempt 重试（响应丢失） | 在原票据 TTL 内重放**同一个** redirect，不新建票据/连接 | 303；安全恢复 |
| 同 reference + 不同 attempt | 不再发新票据，不触发第二个 tunnel | 409 `GUACAMOLE_LAUNCH_ALREADY_REDEEMED` |
| reference 不存在、格式错误或租约映射冲突 | 不泄露是否存在有效租约 | 401/409，统一脱敏文案 |
| reference 已过期或已被 API 撤销 | 不兑换、不创建票据 | 409 `GUACAMOLE_LAUNCH_EXPIRED` |
| browser ticket 过期/已消费 | 不重新跳转、不创建新连接 | 409 `GUACAMOLE_BROWSER_TICKET_EXPIRED` |
| redeem 请求来源不在 allowlist 或含 redirect 参数 | 拒绝，写安全审计 | 403 `BROWSER_ORIGIN_FORBIDDEN` |

“一次性”指一个 launch reference 最多绑定一个 browser session；同 attempt 的网络
重试是幂等恢复，不是第二次兑换。若同 attempt 的响应和票据均丢失，不得自动生成
新 attempt；应重新使用原 API idempotency key，或按管理员强制释放/重新获取租约的
受控流程处理。任何恢复都不能绕过租约持有者、TTL 或状态机。

## 5. Gateway→API 生命周期事件合同

### 5.1 端点、认证和字段

Gateway 只向下列内部端点发送事件，不能接受匿名公网 webhook，也不能用用户 Cookie
代替事件认证：

```http
POST /api/v1/guacamole/events/connect
POST /api/v1/guacamole/events/disconnect
Content-Type: application/json
X-Guacamole-Event-Key: <与 Gateway key 不同的运行时 Secret>
```

API 使用常量时间比较校验 `X-Guacamole-Event-Key`；未配置、缺失或错误均返回
`401 REMOTE_EVENT_UNAUTHORIZED`，写入不含密钥和请求原文的审计。事件认证密钥缺失
时，应用不得启用能产生外部启动意图的 Gateway Provider（当前 Provider factory
只检查 Gateway URL/key，这一缺口必须在 P2-003C/配套任务中补齐）。

事件 body 是版本 1 的窄 schema，未知字段拒绝；Gateway 重试必须复用完全相同的
body，事件传输的内部 outbox ID 不需要暴露给 API：

| 事件 | 必填字段 | 约束 |
|---|---|---|
| connect | `lease_id: UUID`、`connection_id: string`、`launch_reference: string`、`guacamole_session_id: string` | 所有字符串 1～255 字符；connection ID 必须与实例映射一致；reference 必须是该租约的有效启动意图 |
| disconnect | `lease_id: UUID`、`guacamole_session_id: string`、`disconnect_reason: string\|null` | session ID 1～255 字符；reason 仅 `client`/`server`/`timeout`/`network`/`unknown`，其他值归一化为 `unknown` |

API 的事件响应只返回脱敏确认（含 `lease_id`、实例 ID、内部 `remote_session_id`、
状态和 expiry）；Gateway 不把该响应返回给浏览器。`remote_session_id` 不出现在
用户的 launch 响应中。

### 5.2 事件幂等、重试与恢复

- connect 的去重键是 `(lease_id, launch_reference, guacamole_session_id)`；相同事件
  重放返回已有 `RemoteSession`，不创建第二行。相同 Guacamole session ID 指向
  不同租约时为 `GUACAMOLE_SESSION_CONFLICT`，不得修改任一租约。
- disconnect 的去重键是 `guacamole_session_id`；已断开的同一 session 重放返回原
  结果，不重复推进状态。未知 session 或租约不匹配为 `REMOTE_SESSION_NOT_FOUND`，
  不得凭事件创建会话。
- Gateway 必须把待发送事件持久化（不能只放内存），并在重启后恢复；同一事件使用同一
  body、事件类型和事件认证 Secret。立即重试上限为 5 次，建议退避 1/2/4/8/15 秒；
  之后进入持久化 `RETRYABLE`，直到收到 2xx、达到配置的事件投递截止时间（默认 24 小时）
  或被人工标记终止。截止后只记录 `EVENT_DELIVERY_EXPIRED`，不伪造 connect/disconnect
  成功，也不直接改写租约状态。
- 网络超时、连接失败、TLS 失败、429、5xx 可重试；401/403、schema/映射 4xx、
  非预期响应为终止失败并告警。API 已对重复事件提供 2xx 幂等确认，因此普通重试
  不会产生重复 `RemoteSession`。
- API 不可用期间，租约仍由 MySQL 中的 P2-001 规则负责续用、断线宽限、过期和释放；
  Gateway 不得以本地内存状态代替 API 事实，也不得因事件未送达就释放实例。

## 6. 与租约/会话状态机的冻结映射

`GuacamoleLaunchIntentStatus` 的 `PENDING`/`CONNECTED`/`FAILED`/`EXPIRED` 与租约
状态是两套状态；`PENDING` **不等同** `IN_USE`。最终事实以 MySQL 事务和现有 P2-001
服务为准：

| 触发/阶段 | 启动意图 | `RemoteSession` | 租约状态 | 允许动作/禁止动作 |
|---|---|---|---|---|
| 已获取租约，尚未 launch | 无 | 无 | `LEASED` | 仅持有人可 launch；不能从 Gateway 事件直接创建会话 |
| API 已持久化并接受 launch | `PENDING` | 无 | `LEASED` | 可用原 key/reference 重放或受限重试；不标 `IN_USE` |
| launch 已兑换但尚未收到 connect | Gateway 内部 `REDEEMED`；API 意图仍 `PENDING` | 无 | `LEASED` | 仅允许同一 browser attempt 恢复；API 释放/过期后必须撤销兑换 |
| 认证 connect 首次到达 | `CONNECTED` | 新建且未断开 | `IN_USE` | `mark_in_use` 同事务；活动会话阻止普通 release |
| 连接断开 | `CONNECTED` | 设置 `disconnected_at`/脱敏 reason | `DISCONNECTED` | 进入 P2-001 断线宽限；宽限内可用原 intent 重新 connect |
| 用户 release 且仍有活动会话 | `CONNECTED` | 仍活动 | `RELEASING` | 等 disconnect；普通 release 不得删除活动会话 |
| disconnect 到达 `RELEASING` | `CONNECTED` | 已断开 | `RELEASED`（强制流程则 `FORCE_RELEASED`） | `complete_release` 归还实例/槽位并写审计 |
| release 时无活动会话 | 不变 | 无活动 | `RELEASED`/`FORCE_RELEASED` | 释放是幂等终态；Gateway 迟到事件不改状态 |
| provider 失败 | `FAILED` | 无 | 保持原租约状态（通常 `LEASED`） | 原 key 且未过期/未达 `guacamole_launch_max_attempts` 才能重试 |
| PENDING/REDEEMED 意图对应租约先被释放或过期 | `EXPIRED`（或由 C 实现等价的撤销态） | 无 | `RELEASED`/`EXPIRED`/`FORCE_RELEASED` | Gateway 授权校验必须拒绝；不得因浏览器迟到请求复活租约 |
| reference/租约过期 | `EXPIRED` 或租约 `EXPIRED` | 不得新建 | 终止态 | redeem/connect/disconnect 不得复活租约；需受控重新获取 |

connect 必须校验当前租约持有人对应的环境/实例映射；disconnect 可在环境已进入
`MAINTENANCE`/`DISABLED` 时完成清理（不允许借此启动）。`IN_USE`、`DISCONNECTED`、
`RELEASING` 的推进只能调用现有 `mark_in_use`、`mark_disconnected`、`complete_release`
边界，不得由 Gateway 直接更新 `WorkspaceInstance.status` 或 Proxmox 快照。

## 7. 错误码与安全约束验收表

### 7.1 稳定错误码

| Code | HTTP | 触发 | 是否可重试 |
|---|---:|---|---|
| `GUACAMOLE_NOT_CONFIGURED` | 503 | 未配置 connection、Gateway 或事件认证依赖 | 配置修复后重试；当前请求不重放外部入口 |
| `GUACAMOLE_UNAVAILABLE` | 503 | Gateway 超时、网络/TLS/5xx/非预期响应 | 原 key/reference 重试 |
| `GUACAMOLE_SESSION_CONFLICT` | 409 | reference/连接/租约不一致或 session ID 跨租约 | 否，需人工审查 |
| `GUACAMOLE_IDEMPOTENCY_KEY_REQUIRED` | 422 | launch 缺少有效 key | 修正请求 |
| `GUACAMOLE_IDEMPOTENCY_KEY_REUSED` | 409 | 同 key 的请求指纹改变 | 否，使用正确原请求 |
| `GUACAMOLE_RETRY_REQUIRED` | 409 | 新 key 试图绕过可重试失败意图 | 使用原 key |
| `GUACAMOLE_RETRY_LIMIT` | 409 | 达到最大 provider 尝试次数 | 否，重新受控获取租约 |
| `GUACAMOLE_LAUNCH_EXPIRED` | 409 | launch/reference TTL 到期 | 否 |
| `GUACAMOLE_LAUNCH_ALREADY_REDEEMED` | 409 | 不同 attempt 二次 redeem | 否；同 attempt 才能恢复 |
| `GUACAMOLE_BROWSER_TICKET_EXPIRED` | 409 | browser ticket 过期或已消费 | 否；按租约流程重新处理 |
| `LEASE_FORBIDDEN` | 403 | 非租约持有人 launch | 否 |
| `LEASE_NOT_ACTIVE` | 409 | 租约为释放/终止态 | 否 |
| `REMOTE_EVENT_UNAUTHORIZED` | 401 | 事件 key 缺失/错误或事件来源不受控 | 否，先修复认证 |
| `REMOTE_SESSION_NOT_FOUND` | 404 | disconnect 未知 session/租约不匹配 | 否 |
| `REMOTE_ENVIRONMENT_NOT_ENABLED` | 409 | connect/launch 环境不是 `ENABLED` | 配置恢复后由持有人重试 |
| `WORKSPACE_SESSION_INCONSISTENT` | 409 | 租约、实例、环境或活动会话互相矛盾 | 否，管理员审查 |
| `BROWSER_ORIGIN_FORBIDDEN` | 403 | 非 allowlist Origin 或带任意 redirect | 否 |

错误响应统一为 `{"error":{"code","message","details":null}}`。用户响应、审计和
日志不得包含 Token、密码、验证码、完整 URL、VM/IP、医院名称、密钥、请求原文或
Gateway/Guacamole 上游异常文本。

### 7.2 必须通过的行为检查

| 检查 | 预期证据 |
|---|---|
| API launch 首次/同 key 重放/指纹冲突 | Gateway 只有一个四元组记录；API 只返回同一 reference |
| provider 超时后重试 | 同一意图、同一 reference；租约仍 `LEASED`，无 `RemoteSession` |
| 首次 redeem、同 attempt 重试、不同 attempt 重放 | 只产生一个 browser session；冲突返回稳定 409 |
| expired launch/ticket | 不调用 Guacamole、不产生事件、不改变租约 |
| connect 首次/重复/跨租约 session | 仅首次创建 `RemoteSession`；重复幂等；跨租约拒绝并审计 |
| disconnect 首次/重复/未知 session | 只首次写断开时间；重复 2xx；未知不改业务状态 |
| API 暂停或 Gateway 重启 | 事件 outbox 可恢复；同 body 重试；租约由 P2-001 规则兜底 |
| 缺失/错误两类 Secret | 启动 fail-closed；事件 401；日志无 Secret |
| 安全扫描/网络检查 | 无任意 URL/method、无管理 API、无 `guac-backend` 网络、无敏感回显 |

## 8. P2-003B 必须先证明、不得在本任务臆测的 Guacamole 1.6.0 细节

P2-003A 只要求扩展能在下列抽象边界产出事件；不预设类名、参数名或认证机制。P2-003B
必须以脱敏 POC 和版本/checksum 证据决定：

1. 自定义认证模块如何校验 Gateway 生成的短期声明，并把它绑定到唯一的
   `connection_id`/`launch_reference`；不得默认共享管理员/service account。
2. `TunnelConnectEvent`/`TunnelCloseEvent` 在 Guacamole 1.6.0 中可取得的 tunnel UUID、
   connection ID、launch reference 及断开原因映射；若某字段只能从其他事件获得，必须
   记录降级和拒绝策略。
3. `browser_ticket` 传入 Guacamole 的具体路径、fragment 或参数位置、消费时机和扩展
   重启后的恢复；不能把管理 Token 当作替代实现。
4. 扩展重启、重复 connect、不同租约复用同一 connection ID、Listener 发送失败时，
   如何保留事件 outbox 的同一事件语义。
5. 扩展 JAR 与确切 Guacamole 1.6.0 版本绑定、checksum、回滚到 P0 只读形态的方法。

在上述结论冻结前，P2-003C 只能使用 fake/contract adapter 做离线测试；不得把猜测的
Guacamole 私有 API、HTTP 管理端点或 Token 字段写入生产代码或交付包。

## 9. 回滚、交付和未决项

- 停止 Gateway 并移除应用 Gateway 配置后，Provider 必须回到 fail-closed；保留租约、
  启动意图、会话和审计，不删除业务数据。扩展回滚不得改写 P2-001/P2-002 状态机。
- 本任务不生成 ZIP。P2-003A～D 的代码、测试、配置模板、Manifest/SHA 和手册全部
  冻结后，才允许按 `RELEASE-CHECKLIST.md` 生成唯一 P2-003 总 ZIP；P2-003E 的公司
  脱敏证据缺失时保持 `FOLLOW_UP`。
- P2-003C 仍需实现 Gateway 票据持久化、固定浏览器路径、事件 outbox、错误 envelope、
  配置门禁和对应契约测试；本任务不指定其数据库/队列技术。
- P2-003D 仍需冻结浏览器入口的受控 Origin、TLS/CA 挂载和 `remote-ops-control` 网络
  规则；真实 Secret 和地址只在公司环境创建。
- P2-003E 仍需在公司 Ubuntu/Guacamole 取得一次真实兑换、connect、disconnect、重复
  事件、租约释放和失败重试证据；个人电脑 Fake 或离线测试不能替代现场 PASS。

## 10. 设计验证记录

- 已阅读并对齐：`AGENTS.md`、`docs/v0.2/README.md`、`docs/project/STATUS.md`、
  `docs/project/RELEASE-CHECKLIST.md`、ADR-0034、P2-003、P2-003B/C，以及现有
  `backend/app/guacamole/service.py`、`backend/app/api/workspaces.py` 和 P2-001 状态服务。
- 现有 Provider 的固定请求四字段/响应单字段、API 事件端点和错误边界已作为本合同
  基线；本任务未修改生产代码、迁移、测试、部署文件或交付物。
- 设计验证仅为本地静态/文档一致性检查；Gateway、Guacamole 1.6.0 扩展、公司 Ubuntu、
  Proxmox 和医院网络均未访问，现场门禁保持 `PENDING`。

## 允许修改目录

- `docs/tasks/P2-003A*`
- `docs/adr/`（如需追加 ADR）
- `docs/project/`（仅必要台账）
