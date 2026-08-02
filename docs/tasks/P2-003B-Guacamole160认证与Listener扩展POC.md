# P2-003B：Guacamole 1.6.0 认证与 Listener 扩展 POC

状态：`IN_PROGRESS`（生产扩展和离线契约已实现；公司闭环待验证）
负责人：后端/Guacamole 扩展开发

## 范围

- 验证 Guacamole 1.6.0 自定义认证扩展能把短期受控声明绑定到一条已有连接。
- 验证 `TunnelConnectEvent`、`TunnelCloseEvent` 能稳定取得 tunnel UUID、
  connection ID 和 launch reference。
- 验证事件认证、重复事件、扩展重启和事件发送失败行为；将已验证的公共 API
  形态固化为生产扩展实现。

## 非范围

- 不引入共享管理员/service account 作为默认方案。
- 不访问医院网络或真实凭据。
- 不实现医院资产级代理。

## 依赖

- P2-003A 已冻结的浏览器入口合同。
- Guacamole/guacd 1.6.0 P0 镜像和脱敏测试连接。
- 已接受 ADR-0036 定义的 `guac-extension-control` 网络、ticket Cookie、extension key
  和受控 connection catalog。

## 验收

- 连接、断开、重复连接、错误连接映射和不同租约复用均有可重复证据。
- 扩展 JAR 与 Guacamole 1.6.0 版本绑定并通过 checksum 校验。
- 不记录 Token、密码、医院地址或 VM/IP。
- 生产扩展在缺少 ticket/Cookie/key/catalog/Gateway 响应时 fail-closed。

## 当前实现基线（个人电脑；不等同公司现场通过）

- `gateway/guacamole-extension/production/` 提供 Guacamole 1.6.0 生产扩展源代码、
  Maven 构建文件和固定 manifest；构建产物通过 Docker Maven `mvn package`。
- `ProductionAuthenticationProvider` 只从 HttpOnly ticket/session Cookie 取得两个
  opaque bearer，调用固定 HTTPS Gateway `/v1/extension/redeem`，只接受
  `connection_id`、`lease_id`、`launch_reference`、`operation`、`expires_at` 五个响应键，
  再从公司侧只读 connection catalog 取一条配置；缺配置、错误 key、TLS/Gateway 响应
  或连接映射时返回 fail-closed。
- `ProductionTunnelEventListener` 只处理 Guacamole 1.6.0 的 connect/close 事件，向
  `/v1/extension/events` 发送固定字段和独立扩展 key；Gateway 负责 durable outbox、
  唯一键和重复事件幂等。Guacamole 扩展不接收数据库、Gateway 其他方向 key 或
  Guacamole 管理 Token。
- Gateway 新增 `/v1/extension/redeem`、`/v1/extension/events`，浏览器 ticket GET
  设置 `remote_ops_guacamole_ticket` 的 `Secure; HttpOnly; SameSite=Strict` Cookie；
  Gateway/Guacamole 之间使用 `guac-extension-control` internal 网络。
- 个人电脑自动证据：Gateway 27 项测试通过；Java 扩展 Docker Maven 测试/打包通过；
  未访问公司 Ubuntu、PVE、医院网络，真实浏览器兑换、connect/disconnect、断线重连和
  释放仍为 `PENDING`。

## 受控运行时输入

生产 JAR 不写入 Git；最终 ZIP 由冻结提交生成时附带版本化 JAR 和 SHA。公司主机
必须单独创建 Gateway CA、扩展 key、只读 connection catalog，并在 preflight 通过
后才能启动。catalog 只允许 `connection.<id>.protocol` 和必要的
`connection.<id>.parameter.*`，不得包含医院名称、真实地址或凭据明文。

## 现场门禁/回滚

- 先在个人电脑脱敏 POC，再在公司 Ubuntu 受控环境验证。
- 扩展失败时回滚到 P0 只读验证形态，不删除业务数据库和审计。

## 允许修改目录

- `gateway/guacamole-extension/`（新增）
- `deploy/guacamole-poc/`（仅兼容性配置）
- `docs/`
- `backend/tests/`
