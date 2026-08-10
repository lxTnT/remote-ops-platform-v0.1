# P2-003A：Gateway 浏览器入口与启动合同

状态：`IN_PROGRESS`（设计合同已冻结；本机 Gateway/票据合同已实现，真实浏览器和公司环境门禁仍待 P2-003D～E）

基线：主线 `122fe997712b629287141a69ce2d1387c63e3ecc`

设计冻结修订：2026-08-02（本地镜像变更需后续同步并回读飞书）
负责人：项目经理/架构评审

本任务只冻结跨组件合同，不实现 Gateway、Guacamole Java 扩展或浏览器页面，
不生成交付 ZIP。文中的 `MUST`/“必须”是 P2-003C～E 的验收约束；未取得现场
证据前，P2-003A 和 P2-003 不能标记为 `DONE`。

## 1. 范围、非范围与依赖

### 范围

- 冻结 API→Gateway 的固定启动、撤销请求/响应 schema。
- 冻结 Gateway→API 的 redeem 预授权、提交确认和 connect/disconnect 事件合同。
- 冻结一次性浏览器兑换、票据消费、GET 丢响应恢复和断线宽限重连语义。
- 冻结 `launch_reference` 的格式、TTL、幂等、重复兑换、过期和冲突行为。
- 冻结事件 outbox 的唯一键、原子入队、worker 租约、崩溃恢复、顺序和终态。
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
| ADR-0034 | Gateway 独立于 `guac-backend`，只提供受控入口；launch/revoke、control、event 三类方向使用不同 Secret | Compose 网络、运行时 Secret 和离线交付由 P2-003D 实现 |
| P2-001 | 租约持有人、租约锁、断线宽限和释放规则是业务事实来源；释放与 redeem claim 使用同一锁序 | 既有状态服务实现和 MySQL 运行时门禁不由本任务修改 |
| P2-003 当前 Provider | 现有 launch 仍固定 `POST /v1/launches`，请求四个字段，响应只回显 `launch_reference` | Gateway 票据、授权 claim、撤销、事件 outbox 由 P2-003C 实现 |
| P2-003B | 扩展必须能提供 connection ID、launch reference、tunnel/session ID | 1.6.0 Listener 取得字段的具体 API、认证声明和跳转参数必须由 P2-003B POC 证明 |
| P2-003E | 真实浏览器兑换、连接、断开、重复事件和释放必须有脱敏证据 | 现场地址、凭据和真实配置不写入 Git |

## 2. 参与方、网络和 Secret 分类

```text
已认证用户浏览器
    │ 仅访问固定浏览器入口（由边缘路由转发）
    ▼
remote-ops-guacamole-gateway ──受控 Guacamole 浏览器/扩展入口──> Guacamole
    ▲                  │                         │ connect/disconnect
    │ HTTPS launch/revoke                         ▼
业务 API ──MySQL 8.4 业务状态/审计──────> 业务 API 内部控制/事件端点
```

- Gateway 只能加入 `remote-ops-control` 网络；不得加入 `guac-backend`，不得访问
  Guacamole MySQL、guacd 或 Guacamole 管理控制台。
- API→Gateway launch/revoke 使用 `X-Remote-Ops-Gateway-Key`；Gateway→API redeem
  授权/提交使用 `X-Guacamole-Control-Key`；Gateway→API 生命周期事件使用
  `X-Guacamole-Event-Key`。三把密钥必须不同，浏览器永远不能得到它们。
- 密钥、CA 和扩展配置只通过运行时只读挂载注入；不进入 Git、镜像、HTTP 响应、URL、
  审计摘要或日志。缺少任一必需 Secret 时，相关方向 fail-closed。
- `connection_id` 是服务端已配置的 Guacamole 映射标识，不是浏览器可选择的医院资产
  标识；浏览器只拿到短期、不可解析的引用/票据。

## 3. API→Gateway 启动合同（保持现有 Provider 兼容）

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

### 3.2 固定 Gateway launch 请求/响应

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
Guacamole 响应。应用侧当前 `HttpGuacamoleGatewayProvider` 已按此窄协议校验。

### 3.3 API→Gateway revoke 请求/响应

撤销是与现有 launch Provider **分开的**内部操作，不改变 `POST /v1/launches` 的
请求/响应兼容边界。API 在租约释放、自动过期或管理员强制释放后持久化撤销 outbox，
由受控 worker 调用：

```http
POST /v1/launches/revoke HTTP/1.1
X-Remote-Ops-Gateway-Key: <与 control/event key 不同的运行时 Secret>
Content-Type: application/json

{
  "lease_id": "<UUID>",
  "launch_reference": "remote-launch:<UUID>",
  "reason": "LEASE_RELEASED|LEASE_EXPIRED|FORCE_RELEASED"
}
```

请求 body **必须且只能**包含三个键。成功和重复撤销均为 200：

```json
{"launch_reference":"remote-launch:<UUID>","status":"REVOKED"}
```

Gateway 对已知 reference 原子标记 `REVOKED`，使未兑换/已兑换但未建立的浏览器入口
失效；已建立的活动 Guacamole tunnel 不由此接口伪造断开，仍由 Listener 的 disconnect
事件和 P2-001 强制释放边界处理。未知 reference 返回同样的脱敏 `REVOKED` tombstone，
不泄露存在性；同 reference 但 `lease_id` 不匹配为 409 `GUACAMOLE_SESSION_CONFLICT`。
Gateway 必须保留 tombstone 至少覆盖配置的 launch TTL，避免延迟 redeem 复活。

### 3.4 Gateway 端 launch 幂等和 Provider 兼容

Gateway 以 `launch_reference` 为第一幂等键，以四元组
`(launch_reference, lease_id, connection_id, expires_at)` 为请求指纹：

| 场景 | Gateway 行为 | API/用户可见结果 |
|---|---|---|
| 首次四元组 | 持久化 `ISSUED` 启动记录，返回同一 reference | API 返回 `PENDING`；不创建 `RemoteSession` |
| 相同四元组重试 | 原子重放同一记录和 reference，不新建入口 | 200；不增加外部连接/事件 |
| 同 reference 但任一字段不同 | 拒绝，不覆盖原记录，不延长 TTL | 409 `GUACAMOLE_SESSION_CONFLICT` |
| reference 已过期 | 标记不可兑换，不重建新记录 | 由 API 本地过期检查返回 `GUACAMOLE_LAUNCH_EXPIRED`；不调用 Provider |
| 缺失/错误 Gateway key | 不落启动记录 | 401/503；API 对外统一 `GUACAMOLE_UNAVAILABLE` 或配置错误 |
| 已撤销 reference 重试 | 不复活、不重新签发 | 409 `GUACAMOLE_SESSION_CONFLICT` |

现有 `HttpGuacamoleGatewayProvider` 将 `/v1/launches` 任意 HTTP 409 归类为
`GuacamoleFailureReason.CONFLICT`，因此该端点的 409 **只允许**表示
`GUACAMOLE_SESSION_CONFLICT`，不能在该端点返回专用过期码。浏览器 redeem、控制握手
和 revoke 不是该 Provider 调用，才可使用下文的业务错误码。

API 侧幂等键仍是“租约 + `idempotency_key`”。相同租约和相同请求指纹重放同一
启动意图；同一 key 携带不同连接映射为 `GUACAMOLE_IDEMPOTENCY_KEY_REUSED`；已有
可重试 `FAILED` 意图时换新 key 不得绕过它，必须使用原 key 重试。Provider 超时
而 Gateway 可能已经落库时，后续调用必须复用原 `launch_reference`，不能创建第二个
外部入口。

## 4. `launch_reference`、授权 claim 与浏览器兑换

### 4.1 Reference 和 TTL

- `launch_reference` 由 API 在持久化启动意图时生成，格式当前为
  `remote-launch:<UUIDv4>`；它是高熵不透明 bearer reference，不包含医院、VM、用户
  或连接信息。Gateway 不得依赖前缀解析授权。
- 有效期为 `min(租约 expected_end_at, 创建时刻 + guacamole_launch_ttl_seconds)`。
  当前应用配置默认 300 秒、允许范围 60～3600 秒；以 API 持久化的 `expires_at` 为
  业务截止时间。Gateway 使用 UTC 时钟，允许的时钟偏差、入口票据 TTL、claim TTL、
  outbox deadline 和 worker lease 均为部署配置，使用本合同的默认值和安全上限，不由
  用户请求覆盖：

  | 参数 | 默认值 | 安全约束 |
  |---|---:|---|
  | `guacamole_launch_ttl_seconds` | 300 秒（现有设置） | 60～3600 秒；不因重放延长 |
  | `browser_ticket_ttl_seconds` | 300 秒 | 不得超过剩余 launch TTL；建议配置范围 15～300 秒 |
  | `redeem_claim_ttl_seconds` | 30 秒 | 建议配置范围 5～120 秒；过期立即无效 |
  | `event_retry_deadline_seconds` | 86400 秒 | 建议配置范围 3600～172800 秒；只影响投递，不改变租约 |
  | `event_worker_lease_seconds` | 30 秒 | 必须大于单次 API timeout；过期 lease 可抢占 |
  | `workspace_disconnect_grace_seconds` | 900 秒（P2-001 现有设置） | 由 P2-001 配置控制，不延长 launch TTL |

- 过期是硬截止：浏览器 redeem、控制授权、Gateway launch 重放和 connect 事件均拒绝；
  不提供 launch 过期宽限。断线宽限只属于 P2-001 租约释放。
- HTTP、浏览器、Gateway 响应必须使用 `Cache-Control: no-store`；入口响应增加
  `Referrer-Policy: no-referrer` 和 `X-Content-Type-Options: nosniff`。

### 4.2 Gateway→API redeem 预授权、提交和并发握手

Gateway 在生成或暴露 browser ticket 前，必须取得 API 的一次性授权 claim；不能依赖
Gateway 自己缓存的租约状态。控制握手使用独立的 `X-Guacamole-Control-Key`，不复用
事件 key 或 Gateway launch key。

#### 4.2.1 预授权 endpoint

```http
POST /api/v1/guacamole/launch-authorizations HTTP/1.1
X-Guacamole-Control-Key: <运行时 Secret>
Content-Type: application/json

{
  "lease_id": "<UUID>",
  "launch_reference": "remote-launch:<UUID>",
  "redeem_attempt_id": "<UUIDv4>",
  "operation": "INITIAL_REDEEM|RECONNECT"
}
```

API 在一个 MySQL 事务内按固定锁序 `lease → launch_intent → redeem_claim`：

1. 校验 control key、lease/reference 归属、环境和实例映射；`INITIAL_REDEEM` 只允许
   `LEASED + PENDING`，`RECONNECT` 只允许 `DISCONNECTED + CONNECTED` 且没有活动
   `RemoteSession`。
2. 校验 `expires_at`、当前 claim 和 `redeem_attempt_id`。相同 attempt 重试返回原
   claim；不同 attempt 不创建第二个 claim，并返回 409 `GUACAMOLE_SESSION_CONFLICT`。
3. 新请求写入唯一 claim：`(launch_reference, redeem_attempt_id, operation)`，状态
   `AUTHORIZED`，`claim_expires_at = min(now + redeem_claim_ttl_seconds, expires_at)`。

成功响应（200）固定为：

```json
{
  "authorization_id":"<UUID>",
  "lease_id":"<UUID>",
  "launch_reference":"remote-launch:<UUID>",
  "operation":"INITIAL_REDEEM",
  "lease_status":"LEASED",
  "expires_at":"2026-08-02T01:02:03Z",
  "claim_expires_at":"2026-08-02T01:02:33Z"
}
```

不返回 connection ID、密码、Guacamole Token、浏览器 ticket 或原始数据库响应。
缺失或错误 `X-Guacamole-Control-Key` 返回 401 `GUACAMOLE_CONTROL_UNAUTHORIZED`；
reference/lease 不匹配返回 409 `GUACAMOLE_SESSION_CONFLICT`；过期、已撤销或 claim
失效返回 409 `GUACAMOLE_LAUNCH_EXPIRED`。以上响应不泄露 reference 是否存在。

#### 4.2.2 提交 endpoint

Gateway 本地原子创建 browser session/ticket 后，必须提交 claim；未提交的 ticket 不得
返回给浏览器：

```http
POST /api/v1/guacamole/launch-authorizations/{authorization_id}/commit HTTP/1.1
X-Guacamole-Control-Key: <同一运行时 Secret>
Content-Type: application/json

{
  "lease_id": "<UUID>",
  "launch_reference": "remote-launch:<UUID>",
  "browser_session_digest": "<SHA-256 hex>"
}
```

API 再次按 `lease → launch_intent → redeem_claim` 加锁，确认 claim 未过期/未撤销、
租约仍处于允许状态，状态改为 `COMMITTED`。响应固定为：

```json
{
  "authorization_id":"<UUID>",
  "lease_id":"<UUID>",
  "launch_reference":"remote-launch:<UUID>",
  "status":"COMMITTED",
  "expires_at":"2026-08-02T01:02:03Z"
}
```

相同 authorization、相同 `browser_session_digest` 的 commit 重试返回同一 200；
不同 digest、不同租约或已提交 claim 被复用时返回 409 `GUACAMOLE_SESSION_CONFLICT`。
API 释放事务若先取得锁，会把 claim 标为 `CANCELLED`/intent 标为 `EXPIRED`，commit
返回 409 `GUACAMOLE_LAUNCH_EXPIRED`；commit 若先取得锁，普通 release 必须看到
`AUTHORIZED/COMMITTED` claim 并返回 `LEASE_STATE_CONFLICT`，不得释放实例，直到
claim 被消费、取消或过期。管理员 force-release 可以取消 claim、标记 intent 过期并
排入 revoke outbox。

#### 4.2.3 API→Gateway revoke 与释放竞态

- API 在同一释放/过期事务内先锁定 lease 和 claim，标记待兑换 claim 取消、intent
  过期，并写唯一撤销 outbox `(lease_id, launch_reference, REVOKE)`；事务提交后再
  由 worker 调用 `/v1/launches/revoke`，禁止在未提交事务中做网络调用。
- Gateway authorize/commit 失败或 API 不可用时，Gateway 不创建/不暴露票据；Gateway
  只依赖 API 的实时授权结果，不以本地 `ISSUED`/`REDEEMED` 缓存绕过释放。
- 竞态验收必须覆盖：authorize 与普通 release、commit 与普通 release、authorize
  与 force-release、revoke 重试与 redeem 重试。结果只能是“claim 成功提交且租约
  未释放”或“释放/撤销成功且 commit/redeem 为过期”，不能出现释放后仍可跳转。

### 4.3 浏览器一次性入口、票据消费和跳转

浏览器入口使用固定路径，由边缘路由转发至 Gateway；入口不接受自定义目标 URL、
connection ID 或 API key。初次兑换流程如下：

1. 用户调用 API launch，前端得到 `launch_reference` 和 `expires_at`。
2. 前端生成不可预测的 `redeem_attempt_id`，向 Gateway 发起：

   ```http
   POST /v1/browser/redeem
   Origin: <受控平台 Origin>
   Content-Type: application/json

   {"launch_reference":"remote-launch:<UUID>","redeem_attempt_id":"<UUIDv4>"}
   ```

3. Gateway 调用 4.2.1 authorize；成功后在本地事务中创建随机
   `browser_session_id`（只存摘要）和 `browser_ticket`（只存摘要），把本地 launch
   置为 `REDEEM_PENDING`，再调用 4.2.2 commit。commit 成功后将 ticket 置为 `READY`，
   以 `Secure; HttpOnly; SameSite=Strict` Cookie 分别绑定逻辑 browser session 和短期
   ticket，并返回：

   ```http
   303 See Other
   Location: /v1/browser/handoff
   Cache-Control: no-store
   ```

   ticket 不得出现在响应 body、日志、URL、redirect path 或 fragment；commit之前更不得
   产生或写入浏览器可用 ticket。

4. 浏览器 `GET /v1/browser/handoff`。Gateway 从两个 HttpOnly Cookie 查找逻辑 session
   和 ticket，在固定锁内把 `READY` ticket 原子标记为 `CONSUMED`，然后跳转到固定
   allowlist 的 Guacamole 浏览器入口。
   消费时机是“已通过 API commit 且 Gateway 首次决定交给 Guacamole 时”；不会因浏览器
   尚未收到 303 响应而重新生成连接。`CONSUMED` 记录必须保留 browser session 绑定和
   固定 handoff 结果摘要，以支持同 Cookie 的 GET 恢复。

5. 如果 GET 响应丢失，持有相同 HttpOnly session/ticket Cookie 的同一浏览器重试
   固定 handoff path，在 ticket TTL 内可重放**同一个固定跳转**；该重放不创建第二个
   browser session 或 tunnel。无 Cookie、不同 Cookie 均返回
   `GUACAMOLE_SESSION_CONFLICT`，不泄露 ticket 是否存在。

`browser_ticket` 是 Gateway 生成的短期 handoff bearer，不等同于 Guacamole 管理
Token；其 TTL 使用 4.1 的配置值且不超过剩余 launch TTL。Guacamole 1.6.0 的具体
路径、fragment/参数位置和声明格式由 P2-003B 决定，见第 8 节。

### 4.4 redeem 重放、断线宽限重连和回收

断线重连使用固定的浏览器入口，不把 launch/reference 放入 URL：

```http
POST /v1/browser/sessions/reconnect HTTP/1.1
Cookie: remote_ops_browser_session=<opaque>
Content-Type: application/json

{"reconnect_attempt_id":"<UUIDv4>"}
```

Gateway 由 Cookie 查找逻辑 browser session，生成新的 `operation=RECONNECT` claim，
并按 authorize→本地 ticket→commit 顺序把新短期 ticket 写入 HttpOnly Cookie，再返回
固定 `Location: /v1/browser/handoff`。相同 Cookie + 相同
`reconnect_attempt_id` 重试返回同一 redirect；不同 attempt、缺 Cookie 或 Cookie
已过期均不创建新 launch。

| 场景 | 处理 | 稳定结果 |
|---|---|---|
| 首次 reference + 新 attempt | authorize→commit→创建一个逻辑 browser session | 303；仅一个初始 ticket |
| 同 reference + 同 attempt 重试（POST 响应丢失） | 返回原 authorization/更新同一 ticket Cookie并固定redirect，不新建claim/session | 303；安全恢复 |
| 同 reference + 不同 attempt | 不再发新 ticket，不触发第二个 tunnel | 409 `GUACAMOLE_SESSION_CONFLICT` |
| 固定 handoff 首次成功 | `READY→CONSUMED`，交给固定 Guacamole入口 | 仅一次逻辑handoff |
| handoff 响应丢失 | 同 Cookie重放原固定redirect | 200/303；不新建tunnel |
| ticket 过期、claim 过期或 API 已撤销 | 不创建/不返回 ticket | 409 `GUACAMOLE_LAUNCH_EXPIRED` |
| redeem/handoff来源不在allowlist或含redirect参数 | 拒绝并审计 | 403 `BROWSER_ORIGIN_FORBIDDEN` |
| connect 后断开，仍在 P2-001 grace 内 | **同一 launch_reference、同一逻辑 browser session**；生成新的短期 reconnect ticket 和新的 Guacamole tunnel/session ID，不再调用 INITIAL_REDEEM | 由 API `operation=RECONNECT` 授权；租约 `DISCONNECTED→IN_USE` |
| 断线 grace 内浏览器 Cookie 丢失 | 不接受新 attempt，不把 launch 当成新入口 | 409 `GUACAMOLE_SESSION_CONFLICT`；按受控释放/重新获取处理 |
| grace 或 launch TTL 已过 | 不允许 reconnect；不延长 launch/reference | 409 `GUACAMOLE_LAUNCH_EXPIRED` |

断线重连不是新 lease，也不是新的 `launch_reference`；它是同一逻辑 browser session 的
新 tunnel。原始 `browser_ticket` 不用于 reconnect，reconnect ticket 仍需 API
`operation=RECONNECT` claim/commit，并使用同一独立控制 key。若 Guacamole 1.6.0
扩展不能可靠保持该逻辑 session 绑定，P2-003B 必须证明降级为拒绝，而不能偷偷创建
第二个 launch。

## 5. Gateway→API 生命周期事件合同

### 5.1 端点、认证和字段

Gateway 只向下列内部端点发送事件，不能接受匿名公网 webhook，也不能用用户 Cookie
代替事件认证：

```http
POST /api/v1/guacamole/events/connect
POST /api/v1/guacamole/events/disconnect
Content-Type: application/json
X-Guacamole-Event-Key: <与 control/gateway key 不同的运行时 Secret>
```

API 使用常量时间比较校验 `X-Guacamole-Event-Key`；未配置、缺失或错误均返回
`401 REMOTE_EVENT_UNAUTHORIZED`，写入不含密钥和请求原文的审计。事件认证密钥缺失
时，应用不得启用能产生外部启动意图的 Gateway Provider；现有 Provider factory
只检查 Gateway URL/key 的缺口必须在 P2-003C 实现中补齐。

事件 body 是版本 1 的窄 schema，未知字段拒绝；Gateway 重试必须复用完全相同的
body，内部 `event_id` 不必暴露给 API：

| 事件 | 必填字段 | 约束 |
|---|---|---|
| connect | `lease_id: UUID`、`connection_id: string`、`launch_reference: string`、`guacamole_session_id: string` | 所有字符串 1～255 字符；connection ID 必须与实例映射一致；reference 必须是该租约的有效启动意图 |
| disconnect | `lease_id: UUID`、`guacamole_session_id: string`、`disconnect_reason: string\|null` | session ID 1～255 字符；reason 仅 `client`/`server`/`timeout`/`network`/`unknown`，其他值归一化为 `unknown` |

API 的事件响应只返回脱敏确认（含 `lease_id`、实例 ID、内部 `remote_session_id`、
状态和 expiry）；Gateway 不把该响应返回给浏览器。`remote_session_id` 不出现在
用户的 launch 响应中。

### 5.2 outbox 唯一键、约束和原子入队

Gateway 必须持久化 outbox；内存队列只能作为 worker 缓存，不能作为事实来源。每条
事件生成一次内部 UUID `event_id`，并保存 canonical body 的 SHA-256：

| 事件 | canonical `event_key`（唯一） | 业务约束 |
|---|---|---|
| connect | `connect|<lease_id>|<launch_reference>|<guacamole_session_id>` | 同一逻辑 tunnel 只能有一条 connect 事件 |
| disconnect | `disconnect|<lease_id>|<guacamole_session_id>` | 同一 tunnel 只能有一条 disconnect 事件 |

数据库必须有唯一约束 `event_key`，并约束 `event_id`、`event_key`、`body_sha256` 不为空；
同 key 但 body hash 不同是 `EVENT_PAYLOAD_CONFLICT`（终态告警），不得覆盖旧 body。
API/扩展事件接收、会话绑定和 outbox 插入必须在同一 Gateway 事务内完成；冲突插入
返回既有 event_id，不重复发送。网络 POST 只能在事务提交后执行。

事件顺序固定为同一 `launch_reference`/逻辑 browser session 内：

`connect(generation=n) → disconnect(generation=n) → connect(generation=n+1) → ...`

disconnect 只有在对应 connect 已 `DELIVERED` 或 API 已返回可证明的幂等确认后才能发送；
不同租约、不同 launch/reference 之间不保证全局顺序。Gateway 不能因为本地 tunnel
先断开而跳过未送达的 connect；connect 最终失败时必须关闭/失效未被 API 确认的
browser session，并告警，不得留下 API 不知情的可用 tunnel。

### 5.3 worker lease、重试、崩溃恢复和终态

建议的持久化字段（字段名可在 P2-003C 实现时等价映射）为：
`event_id`、`event_key`、`event_type`、`lease_id`、`launch_reference`、`session_id`、
`body_sha256`、`body`、`status`、`attempts`、`next_attempt_at`、`lease_owner`、
`lease_expires_at`、`last_error_class`、`created_at`、`delivered_at`。

- 状态只能沿 `READY → IN_FLIGHT → DELIVERED`，或
  `IN_FLIGHT → RETRYABLE → IN_FLIGHT`，最终进入 `DEAD_LETTER`/`CANCELLED`；
  `DELIVERED`、`DEAD_LETTER` 和 `CANCELLED` 是终态，不得重置 attempts。
- worker 以数据库原子 claim（等价于 `SELECT ... FOR UPDATE SKIP LOCKED`）取得
  `READY/RETRYABLE` 行，写入 `lease_owner` 和 `lease_expires_at`；lease 过期的
  `IN_FLIGHT` 行可被另一个 worker 抢回。单个事件同时最多一个有效 worker lease。
- HTTP POST 使用同一 `event_id`、同一 body 和同一事件 key；worker 在收到 2xx 前
  不标记 delivered。worker 在收到 2xx 后崩溃造成的重复发送由 API 的业务去重键吸收。
- 网络/TLS/timeout、429、5xx 属于 retryable；401/403、schema/映射 4xx、body hash
  冲突和非预期响应进入 `DEAD_LETTER` 并告警。立即退避默认 1/2/4/8/15 秒，次数和
  `event_retry_deadline_seconds` 可按 4.1 配置，不由事件请求覆盖。
- deadline 到达后进入 `DEAD_LETTER`，产生不含 body/Secret 的
  `EVENT_DELIVERY_EXPIRED` 告警。connect dead-letter 必须关闭/失效未确认 tunnel；
  disconnect dead-letter 不得伪造释放，API 仍由 P2-001 的超时/宽限规则兜底。
- Gateway 重启时先回收过期 worker lease，再按 `next_attempt_at` 恢复；不得生成新
  event_id 或改写已入队 body。停止/恢复演练必须证明重启不会丢事件、乱序或重复创建
  `RemoteSession`。

### 5.4 事件幂等和状态变化

- connect 去重键为 `(lease_id, launch_reference, guacamole_session_id)`；相同事件重放
  返回已有 `RemoteSession`，不创建第二行。相同 Guacamole session ID 指向不同租约
  时为 409 `GUACAMOLE_SESSION_CONFLICT`，不得修改任一租约。
- disconnect 去重键为 `guacamole_session_id`；已断开的同一 session 重放返回原结果，
  不重复推进状态。未知 session 或租约不匹配为 `REMOTE_SESSION_NOT_FOUND`，不得凭
  事件创建会话。
- API 不可用期间，租约仍由 MySQL 中的 P2-001 规则负责续用、断线宽限、过期和释放；
  Gateway 不得以本地内存状态代替 API 事实，也不得因事件未送达就释放实例。

## 6. 与租约/会话状态机的冻结映射

`GuacamoleLaunchIntentStatus` 的 `PENDING`/`CONNECTED`/`FAILED`/`EXPIRED` 与租约
状态是两套状态；`PENDING` **不等同** `IN_USE`。redeem claim 和 Gateway 本地状态
不能替代 MySQL 业务事实：

| 触发/阶段 | 启动意图 | claim/Gateway | `RemoteSession` | 租约状态 | 允许动作/禁止动作 |
|---|---|---|---|---|---|
| 已获取租约，尚未 launch | 无 | 无 | 无 | `LEASED` | 仅持有人可 launch；不能从 Gateway 事件直接创建会话 |
| API 已持久化并接受 launch | `PENDING` | 无/`ISSUED` | 无 | `LEASED` | 可用原 key/reference 重放或受限重试；不标 `IN_USE` |
| API 授权但未 commit | `PENDING` | `AUTHORIZED` | 无 | `LEASED`/`DISCONNECTED` | claim 未过期前普通 release 被锁序保护；commit 失败即取消 |
| commit成功、尚未handoff | `PENDING` | `COMMITTED`；ticket `READY`且仅在HttpOnly Cookie | 无 | `LEASED`/`DISCONNECTED` | ticket可一次handoff；释放必须取消/等待claim，不得释放后跳转 |
| 固定handoff首次GET | `PENDING` | ticket `CONSUMED` | 无 | `LEASED`/`DISCONNECTED` | 仅固定Guacamole入口；connect事件前不进入`IN_USE` |
| 认证 connect 首次到达 | `CONNECTED` | claim `CONSUMED` | 新建且未断开 | `IN_USE` | `mark_in_use` 同事务；活动会话阻止普通 release |
| 连接断开 | `CONNECTED` | 逻辑 browser session 保留 | 设置 `disconnected_at`/脱敏 reason | `DISCONNECTED` | 进入 P2-001 grace；同 reference 新 reconnect ticket 可重新 connect |
| 用户 release 且仍有活动会话 | `CONNECTED` | claim/session 保留 | 仍活动 | `RELEASING` | 等 disconnect；普通 release 不得删除活动会话 |
| disconnect 到达 `RELEASING` | `CONNECTED` | revoke outbox | 已断开 | `RELEASED`（强制流程则 `FORCE_RELEASED`） | `complete_release` 归还实例/槽位并写审计 |
| release 时无活动/无 claim | 不变或 `EXPIRED` | `REVOKED` | 无活动 | `RELEASED`/`FORCE_RELEASED` | 释放是幂等终态；迟到浏览器/事件不改状态 |
| provider 失败 | `FAILED` | 无 | 无 | 保持原租约状态（通常 `LEASED`） | 原 key 且未过期/未达 `guacamole_launch_max_attempts` 才能重试 |
| 意图对应租约先被释放或过期 | `EXPIRED` | `CANCELLED`/`REVOKED` | 无 | `RELEASED`/`EXPIRED`/`FORCE_RELEASED` | 授权/commit/redeem 必须拒绝，不得复活租约 |

connect 必须校验当前租约对应的环境/实例映射；disconnect 可在环境已进入
`MAINTENANCE`/`DISABLED` 时完成清理（不允许借此启动）。`IN_USE`、`DISCONNECTED`、
`RELEASING` 的推进只能调用现有 `mark_in_use`、`mark_disconnected`、`complete_release`
边界，不得由 Gateway 直接更新 `WorkspaceInstance.status` 或 Proxmox 快照。

## 7. 错误码和兼容边界

### 7.1 409 统一规则

为兼容当前 `HttpGuacamoleGatewayProvider`，`/v1/launches` 的 HTTP 409 只表示
`GUACAMOLE_SESSION_CONFLICT`；Provider 不读取外部错误 body，也不会把 Gateway 专用
错误码透传给用户。其余内部控制、浏览器和业务 API 使用以下统一规则：

| Code | HTTP | 适用端点/触发 | 是否可重试 |
|---|---:|---|---|
| `GUACAMOLE_LAUNCH_EXPIRED` | 409 | launch reference、授权 claim、browser/reconnect ticket 已过期或被 API 撤销 | 否；须按租约流程重新获取 |
| `GUACAMOLE_SESSION_CONFLICT` | 409 | reference/lease/connection/session 不一致；不同 attempt 重放；ticket Cookie 不匹配；重复 commit digest 不同 | 否，人工审查或新租约 |
| `GUACAMOLE_IDEMPOTENCY_KEY_REUSED` | 409 | API 同 key 请求指纹变化 | 否，使用原请求 |
| `GUACAMOLE_RETRY_REQUIRED` | 409 | 新 key 试图绕过可重试失败意图 | 使用原 key |
| `GUACAMOLE_RETRY_LIMIT` | 409 | 达到 provider 最大尝试次数 | 否 |
| `LEASE_NOT_ACTIVE` | 409 | 租约为终止态 | 否 |
| `LEASE_STATE_CONFLICT` | 409 | 普通 release 与未消费授权 claim/提交票据竞态 | 等 claim 消费/取消/过期后再试 |
| `GUACAMOLE_CONTROL_UNAUTHORIZED` | 401 | `/launch-authorizations` control key 缺失/错误 | 否；先修复内部认证 |

不再使用 `GUACAMOLE_BROWSER_TICKET_EXPIRED` 或 `GUACAMOLE_LAUNCH_ALREADY_REDEEMED`
作为另一套 409 语义：前者统一为 `GUACAMOLE_LAUNCH_EXPIRED`，后者统一为
`GUACAMOLE_SESSION_CONFLICT`。`GUACAMOLE_NOT_CONFIGURED`（503）、
`GUACAMOLE_UNAVAILABLE`（503）、`REMOTE_EVENT_UNAUTHORIZED`（401）、
`REMOTE_SESSION_NOT_FOUND`（404）等非 409 码保持现有 API 语义。

### 7.2 统一错误 envelope 和安全约束

所有 Gateway/API 错误使用：

```json
{"error":{"code":"GUACAMOLE_SESSION_CONFLICT","message":"Guacamole session conflicts","details":null}}
```

`message` 只能是稳定的非敏感文案；不得把上游响应、异常文本或 Secret 放入
`details`。用户响应、审计和日志不得包含 Token、密码、验证码、完整 URL、VM/IP、
医院名称、密钥、请求原文或 Gateway/Guacamole 上游异常文本。

其他必须约束：

- 浏览器只访问 allowlist Origin/path；不得接受任意 redirect、任意 URL/method、管理
  API、Guacamole MySQL 或 guacd 网络连接。
- launch/revoke、control、event 三类方向使用三把互不相同的 Secret（launch 与 revoke 共用 Gateway key），使用常量时间比较；事件 key
  缺失时 Provider 入口 fail-closed。
- browser session Cookie 使用 `Secure; HttpOnly; SameSite=Strict`，票据和响应
  `no-store`；日志只允许哈希/错误分类，不记录 bearer 值。
- API 用户授权、lease/reference/session 映射和 MySQL 行锁是唯一业务授权事实；Fake
  provider、内存缓存、SQLite 或 P0 Guacamole 结果不能替代现场证据。

## 8. P2-003B 必须先证明、不得在本任务臆测的 Guacamole 1.6.0 细节

P2-003A 只要求扩展能在下列抽象边界产出事件；不预设类名、参数名或认证机制。P2-003B
必须以脱敏 POC 和版本/checksum 证据决定：

1. 自定义认证模块如何校验 Gateway 生成的短期声明，并把它绑定到唯一的
   `connection_id`/`launch_reference`；不得默认共享管理员/service account。
2. `TunnelConnectEvent`/`TunnelCloseEvent` 在 Guacamole 1.6.0 中可取得的 tunnel UUID、
   connection ID、launch reference 及断开原因映射；若某字段只能从其他事件获得，必须
   记录降级和拒绝策略。
3. `browser_ticket`、reconnect ticket 和逻辑 browser session 如何传入 Guacamole，
   具体路径、fragment/参数位置、消费时机和扩展重启后的恢复；不能把管理 Token 当作
   替代实现。
4. 扩展重启、重复 connect、同 reference 断线重连、不同租约复用同一 connection ID、
   Listener 发送失败时，如何保留本合同的事件 outbox 顺序和去重语义。
5. 扩展 JAR 与确切 Guacamole 1.6.0 版本绑定、checksum、回滚到 P0 只读形态的方法。

在上述结论冻结前，P2-003C 只能使用 fake/contract adapter 做离线测试；不得把猜测的
Guacamole 私有 API、HTTP 管理端点或 Token 字段写入生产代码或交付包。

## 9. 可验收矩阵（实现后补证据；本任务不创建测试/脚本）

下列 ID 和路径是 P2-003C/后续 QA 的验收索引。不存在的文件标为“计划”，不得在本
任务把计划写成通过。

| ID | 行为 | 计划测试/脚本/现场命令 | 预期证据 |
|---|---|---|---|
| P2-003A-API-001 | `/v1/launches` 四字段请求、单字段响应、禁止任意 URL/method | 计划 `backend/tests/test_p2_003a_contract.py::test_launch_wire_schema`; 现有 `backend/tests/test_guacamole_provider.py` | 200 只回显同一 reference；provider 409 仅映射 conflict |
| P2-003A-IDEM-001 | API 同 key 重放、指纹冲突、失败重试 | 计划 `backend/tests/test_p2_003a_contract.py::test_launch_idempotency`; 现有 `backend/tests/test_guacamole_adapter.py` | 一个 intent/reference；无第二个外部入口或会话 |
| P2-003A-AUTH-001 | control key 缺失/错误、authorize 字段和响应 | 计划 `gateway/tests/test_launch_authorization.py::test_control_auth`; 本地 `tools/p2-003a-contract-check.ps1`（计划） | 401 `GUACAMOLE_CONTROL_UNAUTHORIZED`；无 claim |
| P2-003A-RACE-001 | authorize/commit 与普通 release、force-release、过期并发 | 计划 `gateway/tests/test_launch_authorization_races.py`; 计划 MySQL 双连接脚本 `tools/p2-003a-mysql-concurrency.ps1` | 锁序一致；只出现“commit 成功未释放”或“释放成功且 commit 过期” |
| P2-003A-REDEEM-001 | 首次 redeem、不同 attempt、重复 POST | 计划 `gateway/tests/test_browser_redeem.py::test_single_redeem`; 计划 `tools/p2-003a-contract-check.ps1` | 一个 claim/session/ticket；409 统一为 conflict |
| P2-003A-GET-001 | 固定 handoff 首次 GET 消费、响应丢失后同 Cookie 重放 | 计划 `gateway/tests/test_browser_ticket_recovery.py`; 计划 `curl -i` 固定 handoff端点 | `READY→CONSUMED` 一次；重放同 redirect，不新建 tunnel |
| P2-003A-RECONNECT-001 | `DISCONNECTED` grace 内同逻辑 session 重连 | 计划 `gateway/tests/test_browser_reconnect.py`; 现有 `docs/development/P2-003-Guacamole-controlled-runbook.md` 第 3 节 | 新 reconnect ticket/tunnel/session ID；同 launch/reference；租约回 `IN_USE` |
| P2-003A-RECONNECT-002 | grace/launch TTL 后重连、Cookie 丢失 | 计划 `gateway/tests/test_browser_reconnect.py` | 409 统一为 `GUACAMOLE_LAUNCH_EXPIRED` 或 conflict；不产生新 launch |
| P2-003A-OUTBOX-001 | 唯一 event key、同 key body hash 冲突、原子入队 | 计划 `gateway/tests/test_event_outbox.py::test_unique_event_key`; 计划 MySQL schema/约束脚本 | 一个 event_id；body 冲突进入 dead-letter/告警 |
| P2-003A-OUTBOX-002 | worker lease、超时抢回、重启恢复、重复 2xx | 计划 `gateway/tests/test_event_outbox_recovery.py`; 计划 `docker compose restart gateway` 后 `docker compose logs --since ...` | 不丢事件、不生成新 event_id；API 业务去重生效 |
| P2-003A-OUTBOX-003 | connect→disconnect 顺序、deadline、dead-letter | 计划 `gateway/tests/test_event_outbox_order.py`; 受控 runbook Gate C | disconnect 不越过未确认 connect；终态有脱敏告警 |
| P2-003A-EVENT-001 | connect/disconnect 字段、独立事件 key、重复/跨租约 session | 现有 `backend/tests/test_guacamole_adapter.py`; 计划 `backend/tests/test_p2_003a_events.py` | 首次建/断会话；重复 2xx；冲突/未授权不改状态 |
| P2-003A-STATE-001 | `PENDING→IN_USE→DISCONNECTED→RELEASING→RELEASED` | 现有 `backend/tests/test_workspace_leases.py`；`docs/development/P2-CONTROLLED-VALIDATION-PLAN.md` Gate C | MySQL 状态、占用槽位、审计和回滚一致 |
| P2-003A-SEC-001 | 敏感回显、网络隔离、Secret fail-closed | 计划 `tools/p2-003a-contract-check.ps1`; 现场 `docker compose config`/`docker compose logs` 脱敏检查 | 无 token/password/IP/任意 proxy；无 `guac-backend` 网络 |
| P2-003A-FIELD-001 | 公司真实浏览器兑换和连接闭环 | `docs/development/P2-003-Guacamole-controlled-runbook.md` 第 3～4 节；`docs/development/P2-CONTROLLED-VALIDATION-PLAN.md` Gate C | 仅脱敏版本、状态码、数量和时间；现场证据前保持 `PENDING` |

个人电脑只执行计划测试的脱敏/Fake路径；公司命令必须在受控 Ubuntu 执行并回传脱敏
结果。不存在的计划测试、脚本和现场命令在实现前不能作为验收证据。

## 10. 回滚、交付和未决项

- 停止 Gateway 并移除应用 Gateway 配置后，Provider 必须回到 fail-closed；保留租约、
  启动意图、会话、claim 和审计，不删除业务数据。扩展回滚不得改写 P2-001/P2-002 状态机。
- 本任务不生成 ZIP。P2-003A～D 的代码、测试、配置模板、Manifest/SHA 和手册全部
  冻结后，才允许按 `RELEASE-CHECKLIST.md` 生成唯一 P2-003 总 ZIP；P2-003E 的公司
  脱敏证据缺失时保持 `FOLLOW_UP`。
- P2-003C 仍需实现授权/提交/撤销握手、claim 存储、Gateway 票据、逻辑 browser session、
  event outbox、错误 envelope、配置门禁和对应契约测试；本任务不指定其数据库/队列技术，
  但必须满足本合同的唯一键、锁序和恢复不变量。
- P2-003D 仍需冻结浏览器的受控 Origin、TLS/CA 挂载、三类 Secret 和 `remote-ops-control`
  网络规则；真实 Secret 和地址只在公司环境创建。
- P2-003E 仍需在公司 Ubuntu/Guacamole 取得一次真实 redeem、connect、disconnect、
  断线重连、重复事件、租约释放和失败重试证据；个人电脑 Fake 或离线测试不能替代现场 PASS。

## 11. 设计验证记录

- 已阅读并对齐：`AGENTS.md`、`docs/v0.2/README.md`、`docs/project/STATUS.md`、
  `docs/project/RELEASE-CHECKLIST.md`、ADR-0034、P2-003、P2-003B/C，以及现有
  `backend/app/guacamole/service.py`、`backend/app/api/workspaces.py` 和 P2-001 状态服务。
- 现有 Provider 的固定请求四字段/响应单字段、API 事件端点和错误边界已作为本合同
  基线；授权/提交/撤销为后续 P2-003C 新增内部边界，不改变现有 launch Provider。
- 本地镜像、项目台账和本任务已标明“设计合同冻结、实现/现场待完成”；飞书同步需按
  D-022 先写本地镜像，再由有权限的同步会话写入并回读确认，本任务未访问飞书。
- 设计验证仅为本地静态/文档一致性检查；Gateway、Guacamole 1.6.0 扩展、公司 Ubuntu、
  Proxmox 和医院网络均未访问，现场门禁保持 `PENDING`。

## 允许修改目录

- `docs/tasks/P2-003A*`
- `docs/adr/`（如需追加 ADR）
- `docs/project/`（仅必要台账）
- `docs/knowledge-base/`（本地镜像；同步后必须回读飞书）
