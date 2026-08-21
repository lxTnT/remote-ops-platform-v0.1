# ADR-0056 FE-007D Guacamole 监听器可达性与跨平台交付

状态：`ACCEPTED（本机门禁通过；公司待验证）`

## 决策

1. 生产 `ProductionTunnelEventListener` 必须输出固定、脱敏的注册、事件、轮询和关闭阶段日志，
   以区分“JAR 已加载”与“listener 已收到 TunnelConnectEvent”。日志不输出任何 bearer、Cookie、
   tunnel UUID、端点或业务数据。
2. listener 优先使用 TunnelConnectEvent/TunnelCloseEvent 自带的 `Credentials`；若其不含两枚
   受控 Cookie，则尝试同一 `AuthenticatedUser` 的 Credentials。两者都缺失时仍拒绝事件，不得
   猜测 URL、localStorage 或浏览器凭据。
3. session-status 查询失败继续 fail-closed；只有 `REVOKED`/`EXPIRED` 才关闭实际 tunnel，关闭
   后仍等待 Gateway disconnect witness，不能本地伪造终态租约。
4. Windows 发布器不再使用会生成反斜杠条目的 `Compress-Archive` 路径；以
   `System.IO.Compression.ZipArchive` 明确写入 `/` 分隔符，并由 PowerShell 5.1 回归断言。
5. r9 现场失败后，r9 包全部作废；r10 必须绑定最新完整冻结 SHA，包内 README/任务/ADR/手册只
   指向 FE-007D 当前入口。

## 拒绝方案

- 不因公司 `session-status=0` 放宽 extension 409、旧 ticket、跨租约或 disconnect witness 门禁。
- 不仅凭“extension loaded”日志关闭缺陷；必须有事件收到、轮询请求和实际 tunnel close 证据。
- 不在 Ubuntu 现场用 Python/手工改名修复 ZIP；发布器和包内路径必须一次性正确。

## 回滚

若 r10 任一现场门禁失败，保留脱敏日志和计数，停止新版本操作，切换上一批准目录并执行其
rollback/redeploy/status/validate；不得修改包内文件、挂载补丁或把现场补丁回传为源码证据。
