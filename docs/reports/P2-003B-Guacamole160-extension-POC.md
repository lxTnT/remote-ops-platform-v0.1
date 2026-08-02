# P2-003B：Guacamole 1.6.0 认证与 Listener 扩展实施报告

状态：**本机生产扩展实现完成；公司现场闭环待验证**
适用环境：个人电脑 + Docker Desktop；未访问公司 Ubuntu、Proxmox、Guacamole、guacd、医院网络或真实凭据。
最后验证：2026-08-03

## 1. 结论

本报告保留原始 POC 证据，并记录在其基础上形成的生产扩展实现。原始 POC 证明了
Guacamole 1.6.0 的公开扩展 API 可以完成以下最小动作：

- `AuthenticationProvider` 可以从 `Credentials.getParameter(...)` 读取受控短声明，并仅向该声明暴露一个合成 RDP connection；错误租约或错误 connection 映射被拒绝。
- `Listener` 可以接收 `TunnelConnectEvent`/`TunnelCloseEvent`，从 `event.getTunnel().getUUID()` 取得稳定的 Guacamole tunnel UUID，并从事件携带的 `Credentials` 读取由认证提供方保留下来的声明。
- listener 可以把 connect 的幂等键组合为 `lease_id + launch_reference + tunnel_uuid`，把 disconnect 的幂等键组合为 `tunnel_uuid`；但持久化、重试和跨重启去重必须在外部 sink/Gateway/API 完成。

以下内容**没有被 Guacamole 1.6.0 公开 API 证明**：

- `TunnelConnectEvent` 或 `TunnelCloseEvent` 没有 connection ID、`launch_reference` 或 disconnect reason 字段；事件只有 `AuthenticatedUser`、`Credentials`、`GuacamoleTunnel`。
- `TunnelRequestService` 解析到的 `GUAC_ID` 只用于选择 `Connectable`，没有放入事件对象。标准实现传给事件的是 `authenticatedUser.getCredentials()`，不是包含当前 tunnel request 的对象。
- listener 没有 durable outbox。listener 抛出 `GuacamoleException` 会停止后续 listener；connect 会被 veto，close 会被 veto 并保持连接。因此“发送失败后的重试/关闭语义”不能凭扩展 API 推断，必须由 P2-003C 明确。
- 浏览器 ticket、一次性兑换、Guacamole Web 路径/fragment、真实 guacd/RDP 连接和公司现场部署未验证。

因此原始 POC 不能单独标记完整通过；生产实现通过受控 Cookie、Gateway redeem/event
协议和运行时 connection catalog 补齐了这些缺口，但仍不能把本机测试写成公司现场通过。

当前结论：

- Guacamole 1.6.0 生产扩展源码已在 `gateway/guacamole-extension/production/` 实现。
- Docker Maven `test` 和 `package` 已通过，产物为 `remote-ops-guacamole-extension-0.1.0.jar`。
- Gateway 端 `/v1/extension/redeem` 和 `/v1/extension/events`、HttpOnly ticket Cookie、
  独立扩展密钥、`guac-extension-control` internal 网络和只读 catalog 已形成配套合同。
- 生产扩展只接受固定 HTTPS Gateway origin、严格 TLS/CA、窄响应字段和固定 catalog；
  缺 Cookie、key、CA、catalog、映射或 Gateway 响应时 fail-closed。
- 真实 Guacamole 容器加载 JAR、浏览器 redeem、connect/disconnect、断线重连、租约释放、
  重试恢复和公司 Ubuntu 脱敏证据仍为 `PENDING`，因此 P2-003B/P2-003 仍不能关闭。

## 2. 版本、源码和校验值

| 项目 | 固定值/路径 |
| --- | --- |
| Guacamole 版本 | `1.6.0` |
| 官方 client 源码包 | `https://archive.apache.org/dist/guacamole/1.6.0/source/guacamole-client-1.6.0.tar.gz` |
| 官方 SHA-256 | `81f9fd5a7b4377fb0ee295d0d4fec92e9667f2aafaa3d0ed8937f535deabdee4` |
| 官方 Maven API 依赖 | `org.apache.guacamole:guacamole-ext:1.6.0`（`gateway/guacamole-extension/production/pom.xml`） |
| 历史 POC 源码 | `gateway/guacamole-extension/poc/src/main/java/org/apache/guacamole/p2_003b/` |
| 历史 POC 测试 | `gateway/guacamole-extension/poc/src/test/java/org/apache/guacamole/p2_003b/` |
| 生产扩展源码 | `gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/` |
| 生产扩展测试 | `gateway/guacamole-extension/production/src/test/java/org/apache/guacamole/remoteops/` |
| 生产 Manifest | `gateway/guacamole-extension/production/src/main/resources/guac-manifest.json` |
| 生产 JAR | 当前冻结候选 ZIP 的 `extensions/remote-ops-guacamole.jar`（待公司现场验收） |
| 源码探针 | `deploy/guacamole-poc/p2-003b-source-probe.ps1` |

Apache 1.6.0 source index 提供 `.sha256` 文件；本 POC 没有把不存在的官方 SHA-512 当作版本证据。Git tag 证据为 `1.6.0`（tag object `bb2af05a8286fe64de66ed9e762f7e66ec1ab178`，dereferenced source commit `0537c89cd783681b986ff8f8c4e0b97ec6873371`）。

官方源代码/Javadoc 证据：

- [AuthenticationProvider（1.6.0 Javadoc）](https://guacamole.apache.org/doc/guacamole-ext/org/apache/guacamole/net/auth/AuthenticationProvider.html)
- [TunnelConnectEvent（1.6.0 Javadoc）](https://guacamole.apache.org/doc/guacamole-ext/org/apache/guacamole/net/event/TunnelConnectEvent.html)
- [TunnelCloseEvent（1.6.0 Javadoc）](https://guacamole.apache.org/doc/guacamole-ext/org/apache/guacamole/net/event/TunnelCloseEvent.html)
- [Listener（1.6.0 Javadoc）](https://guacamole.apache.org/doc/guacamole-ext/org/apache/guacamole/net/event/listener/Listener.html)
- [GuacamoleTunnel（1.6.0 Javadoc）](https://guacamole.apache.org/doc/guacamole-common/org/apache/guacamole/net/GuacamoleTunnel.html)
- [1.6.0 `TunnelRequestService.java`](https://raw.githubusercontent.com/apache/guacamole-client/1.6.0/guacamole/src/main/java/org/apache/guacamole/tunnel/TunnelRequestService.java)
- [1.6.0 `TunnelConnectEvent.java`](https://raw.githubusercontent.com/apache/guacamole-client/1.6.0/guacamole-ext/src/main/java/org/apache/guacamole/net/event/TunnelConnectEvent.java)
- [1.6.0 `TunnelCloseEvent.java`](https://raw.githubusercontent.com/apache/guacamole-client/1.6.0/guacamole-ext/src/main/java/org/apache/guacamole/net/event/TunnelCloseEvent.java)

## 3. 可重复验证

### 3.1 固定官方源码并检查声明

在仓库根目录运行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\guacamole-poc\p2-003b-source-probe.ps1
```

预期结果包含：

```text
PASS Guacamole source version=1.6.0
PASS sha256=81f9fd5a7b4377fb0ee295d0d4fec92e9667f2aafaa3d0ed8937f535deabdee4
PASS public AuthenticationProvider/Credentials/Listener/event/tunnel paths present
PASS TunnelRequestService constructs connect and close events
```

源码会写入 `deploy/guacamole-poc/runtime/`，该目录被 Git 忽略；脚本不会写入凭据或连接目标。

### 3.2 编译并运行 POC 测试

宿主机没有安装 Java/Maven，因此使用已验证可工作的 Docker Desktop：

```powershell
docker run --rm --mount "type=bind,source=$((Get-Location).Path)\gateway\guacamole-extension\poc,target=/workspace" -w /workspace maven:3.9-eclipse-temurin-17 mvn -B -q test
```

结果：`Tests run: 7, Failures: 0, Errors: 0`。输出只有无 SLF4J provider 的提示，不影响测试；没有生成或安装 Guacamole JAR。

### 3.3 编译生产扩展

生产扩展使用 Java 8 兼容的 Guacamole 1.6.0 扩展 API。个人电脑通过 Docker Maven
执行：

```powershell
docker run --rm --mount "type=bind,source=$((Get-Location).Path)\gateway\guacamole-extension\production,target=/workspace" -w /workspace maven:3.9-eclipse-temurin-8 mvn -B -q test package
```

结果：`mvn test` 和 `mvn package` 均退出码 0；Java 单元测试通过，JAR 可构建。
该结果只证明源码、依赖和辅助组件可构建，不证明公司 Guacamole 容器已加载或真实浏览器
连接成功。当前生产 JAR 已由冻结提交对应的候选 P2-003 ZIP 构建并计算 SHA-256；公司现场仍需按 P2-003E 手册验证真实加载和连接闭环。

## 4. POC 行为和证据

### 4.1 认证和 connection 映射

`ControlledClaimAuthenticationProvider` 使用合成 allow-list（没有签名密钥、数据库或外部 HTTP）：

1. 读取 `remote_launch_reference`、`remote_lease_id`、`remote_connection_id`。
2. 仅当三者与本地合成 claim 完全匹配时返回配置。
3. 返回的 `SimpleAuthenticationProvider` context 只有一个 connection，主机名是保留测试域名 `synthetic.invalid`。
4. 未知 launch、错误租约和错误 connection 均返回未授权。

这证明的是“公开 API 能承载 claim → 单 connection 映射”，不是一次性、签名、TTL 或 Gateway 授权证明。真实实现仍需由 Gateway/API 负责 claim 生成、校验、过期和撤销。

### 4.2 connect/disconnect 事件

`ControlledTunnelEventListener` 只依赖公开接口：

- `TunnelConnectEvent`/`TunnelCloseEvent` → `CredentialEvent.getCredentials()`；
- `TunnelEvent.getTunnel()` → `GuacamoleTunnel.getUUID()`；
- `Credentials.getParameter(...)` → 认证阶段被保留的 launch/lease/connection claim。

测试覆盖：

- connect 与 close 均能得到固定合成 tunnel UUID；
- 同一 claim 的 connect/disconnect 字段正确映射；
- 新 listener 实例（模拟扩展重启）不持有去重状态；共享的幂等 sink 收到两次尝试但只保留一条；
- sink 发送失败会转换为 `GuacamoleException`；
- 缺少 credentials/claim 会 fail closed；
- close reason 只有在调用方额外注入 `remote_disconnect_reason` 时才会出现，缺省为 `null`。

### 4.3 官方源码关键事实

在固定的 `guacamole-client-1.6.0` 源树中：

- `guacamole-ext/.../TunnelConnectEvent.java` 和 `TunnelCloseEvent.java` 各只有 `authenticatedUser`、`credentials`、`tunnel` 字段和对应 getter（约 37–95 行）。没有 connection ID 或 reason getter。
- `guacamole-common/.../GuacamoleTunnel.java` 提供 `UUID getUUID()`（约 99 行），这是事件可直接取得的稳定 tunnel 标识。
- `guacamole/.../TunnelRequestService.java` 的 `createTunnel()` 先读取 `request.getIdentifier()`（`GUAC_ID`），再用 `createConnectedTunnel(...)` 选择目标，随后用 `authenticatedUser.getCredentials()` 构造 `TunnelConnectEvent`（约 330–359 行）。
- close 路径在真正 `super.close()` 之前构造 `TunnelCloseEvent`（约 270–291 行）；按公开 Javadoc，listener 抛异常会 veto close 并保持连接。

## 5. 对 P2-003A / P2-003C 的影响

下表的“需要 C 或后续任务明确”是原始 POC 完成时的设计约束；P2-003C 已在本机实现
对应的 Gateway/数据库边界，但公司运行时证据仍需 P2-003D/E 补齐。

| 合同/字段 | 当前证据 | 需要 C 或后续任务明确 |
| --- | --- | --- |
| `launch_reference` | 可作为认证阶段的自定义 `Credentials` 参数保留；POC 可读取 | Gateway 必须生成、签名/不可伪造、TTL、一次性兑换并决定参数/claim 传递方式；Guacamole 扩展不负责这些安全属性 |
| `connection_id` | 事件没有原生 getter；POC 只能从认证 claim 读取 | C 必须把授权后的 connection mapping 与 claim 绑定，并在事件体中填入 API 所需 connection ID；不得读取私有 socket 实现来猜测 |
| `guacamole_session_id` | `GuacamoleTunnel.getUUID()` 可稳定提供 tunnel UUID | A/C 应确认该字段是否就是 tunnel UUID；不能把 `ConfiguredGuacamoleSocket.getConnectionID()` 当成事件 API 保证 |
| `disconnect.reason` | 1.6.0 close event 没有 reason 字段 | A/C 必须选择 generic `client_closed`/`unknown` fallback，或另定义受控扩展来源；不能声称 Guacamole 原生提供断开原因 |
| 事件密钥 | 本 POC 没有真实 HTTP sink | C 必须注入独立 event key、TLS/CA、超时、重试和持久 outbox；事件密钥不能复用浏览器/API launch key |
| 去重/重启 | listener 无持久状态；共享 sink 可演示幂等 | C/API 负责 connect `(lease_id, launch_reference, session_id)`、disconnect `session_id` 去重、重启恢复和 24h retryable outbox |
| 失败策略 | listener 异常可 veto connect/close | C 必须冻结“发送失败时 connect 是否拒绝、close 是否 fail-open”的策略；若 close fail-open，必须有可靠外部 outbox，不能阻塞用户断开 |
| 重连 | V0.2 允许一个 lease 在宽限期内多次 disconnect/reconnect | 若 A 的“一个 launch_reference 只能一个 browser session”语义调整，需重新定义 launch/ref、ticket、tunnel UUID、lease grace 的关联和重复规则 |

## 6. 未解决问题、失败原因和下一步

1. **connection ID 不能从事件直接得到。** 原因是 `TunnelRequestService` 的 `GUAC_ID` 没有进入事件对象；当前只能由认证 claim 或 provider 自己的 server-side mapping 携带。下一步是 C 先冻结 claim/mapping 数据结构，再写 contract adapter 测试。
2. **disconnect reason 未被证明。** 原因是 `TunnelCloseEvent` 的公开构造器和字段没有 reason。下一步是 A/C 记录明确 fallback；如必须区分网络、用户关闭、管理员释放，需要另一个有证据的 hook，不得猜私有 API。
3. **重试/持久化未被扩展证明。** 原因是 Listener API 只有同步 `handleEvent(Object)`，且异常会停止事件链；POC 故意把 sink 设为外部边界。下一步是 C 用持久 outbox + 独立 event key 实现重试、重启恢复和去重。
4. **真实链路尚未执行。** ADR-0035/0036 已接受，A～D已冻结并生成唯一离线交付候选；随后由 P2-003E 在公司 Ubuntu 的 Guacamole/guacd 1.6.0 上验证浏览器、RDP connect/disconnect、重复事件、租约释放和回滚。

回滚边界：本 POC 只产生源码、测试和文档；删除/停用 POC 文件不会改变 P2-001/P2-002 数据。现场扩展回滚必须先停用受控 provider/Gateway 配置，再移除扩展，保留业务租约、会话和审计历史。
