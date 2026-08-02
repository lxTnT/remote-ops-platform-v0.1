# ADR-0036：P2-003B Guacamole 扩展受控控制网络与票据 Cookie

状态：`ACCEPTED`
日期：2026-08-03
适用范围：P2-003B 生产扩展、P2-003D Compose、P2-003E 现场闭环

## 背景

P2-003B 的本地 POC 已证明 Guacamole 1.6.0 可读取认证请求细节并接收
`TunnelConnectEvent`/`TunnelCloseEvent`，但尚未形成生产 handoff。浏览器必须把
短期 Gateway ticket 交给扩展，扩展还必须能通过受控内部接口兑换唯一的
`connection_id` 并上报生命周期事件。

不能让 Gateway 访问 Guacamole MySQL/guacd，也不能把 ticket、connection ID 或
长期目标信息放进浏览器 URL。Guacamole 扩展需要一条独立、内部、最小权限的控制面。

## 提议决策

1. Gateway 与 Guacamole 仅通过新的 internal `guac-extension-control` 网络通信。
   该网络只允许 `gateway` 和 `guacamole` 两个服务加入；`guacd`、Guacamole MySQL、
   API 和 worker 不加入。
2. Guacamole 扩展从 `HttpOnly; Secure; SameSite=Strict` 的
   `remote_ops_guacamole_ticket` Cookie 读取 ticket；浏览器 URL 不携带 ticket、
   connection ID、launch reference 或目标 URL。
3. 扩展使用独立的 `X-Guacamole-Extension-Key` 调用 Gateway：
   - `POST /v1/extension/redeem`：提交 ticket 和 browser-session Cookie，返回唯一
     connection/lease/launch 映射，不返回目标地址、密码或 Guacamole Token；
   - `POST /v1/extension/events`：提交 ticket、browser-session Cookie、事件类型和
     tunnel UUID；Gateway 验证映射后写入自己的持久 outbox。
4. `extension_key` 与 launch、control、event 三把既有密钥分别生成、分别挂载，
   不进入浏览器或日志。
5. Guacamole 扩展读取公司受控运行时 connection catalog；catalog 不进入 Git、
   镜像或 ZIP，扩展只暴露 Gateway 返回的一个 connection ID 对应配置。

## 安全与验收影响

- Gateway 继续不加入 `guac-backend`/`rdp-egress`，不访问 Guacamole DB/guacd。
- 生产扩展必须在缺少 ticket、Cookie、extension key、Gateway 响应或 catalog 映射时
  fail-closed。
- P2-003D 静态/运行时门禁必须验证 `guac-extension-control` 网络集合恰为
  `gateway` + `guacamole`，并验证逐服务 Secret allowlist。
- P2-003E 必须取得真实 redeem、connect、disconnect、重复事件、重启重试和释放证据。

## 接受记录

2026-08-03 项目经理完成规格审查并接受。本 ADR 冻结的是生产扩展控制面、Cookie、
独立密钥和 catalog 边界；真实 JAR 加载、浏览器连接和生命周期证据仍属于 P2-003E，
未因本 ADR 接受而提前通过现场验收。
