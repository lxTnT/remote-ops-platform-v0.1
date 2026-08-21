# FE-007D Guacamole 监听器可达性与跨平台交付修复

状态：`LOCAL_GATES_PASS / COMPANY_PENDING`
来源：FE-005 r9 公司回传 `SESSION_STATUS_REQUESTS=FAIL`、`SERVER_TUNNEL_CLOSE=FAIL`。

## 1. 背景与根因边界

r9 的部署、镜像、扩展 JAR 加载和前端体验项通过，但公司在完整连接窗口内观测到：

- Gateway `/v1/extension/session-status` 请求数为 0；force-release 的 revoke outbox 已成功，
  实际 Guacamole tunnel 未关闭，租约保持 `RELEASING`，直到用户手动关闭 RDP 标签产生 witness。
- “扩展已加载”只证明 Guacamole 读到了 JAR/Manifest，不能证明 `TunnelConnectEvent` 已送达生产
  `ProductionTunnelEventListener`，也不能证明 listener 已成功读取运行时输入并启动轮询。
- r9 ZIP 在 Windows 创建的部分条目使用反斜杠；VM 的 Info-ZIP 跳过了 41 个 `docs/*` 条目，
  现场不得依靠 Python 补齐文档才能执行。

本任务不把公司现场的旧 JAR、旧挂载或日志缺失直接当作代码事实；通过固定启动、事件、轮询日志和
JAR SHA 证据区分“未注册/未收到事件/运行时配置失败/实际轮询失败”。

## 2. 目标与不变规则

1. 生产 listener 以固定脱敏日志报告 `REGISTERED`、事件收到/接受、轮询启动、session-status
   请求和 REVOKED/EXPIRED 后的 tunnel close；日志不得包含 ticket、browser session、Cookie、
   tunnel UUID、端点或医院数据。
2. TunnelConnectEvent 的当前事件凭据为空时，只允许从同一已认证用户上下文取得同样的 HttpOnly
   CookieClaims；仍缺少两枚 Cookie 时必须拒绝并保持现有 fail-closed，不放宽任何 409。
3. session-status 请求失败继续保持当前 tunnel/租约状态；只有 Gateway 明确返回 REVOKED/EXPIRED
   才调用 `tunnel.close()`，随后仍等待 disconnect witness。
4. 发布器使用 ZIP 条目正斜杠，Windows PowerShell 5.1、Ubuntu Info-ZIP 和 Python 三端均无需
   修复或重命名包内路径即可完整解压。
5. r9 失败物料立即失效；本任务完成后只允许从最新冻结完整 SHA 生成唯一
   `FE-005-remote-ops-v0.5.0-r10.zip`。

## 3. 实现范围

- `gateway/guacamole-extension/production/src/main/java`：listener 运行时诊断、事件凭据边界、
  session-status 轮询可观测性。
- `gateway/guacamole-extension/production/src/test/java`：Manifest/Listener 可加载边界、
  TunnelConnectEvent 凭据来源、立即轮询和 tunnel close 回归。
- `tools/P2PackagePublish.psm1`、`tools/test-p2-003-package-ps51.ps1`：跨平台 ZIP 条目和
  Windows PowerShell 5.1 负/正向门禁。
- `docs/adr/ADR-0056*`、本任务、公司补验手册、验收矩阵、项目台账和知识库镜像。

排除：不放宽旧票据/旧幂等键/跨租约 409，不绕过 Gateway 事件或 disconnect witness，不把前端
关闭标签当作服务端事实，不写入公司 evidence 原始文件，不把本机 Docker/JAR 测试写成公司通过。

## 4. 验收矩阵

| 编号 | 验收项 | 本机门禁 | 公司门禁 |
| --- | --- | --- | --- |
| FE007D-01 | Manifest 声明 listener/provider，生产 JAR 可由 Guacamole 1.6.0 读取 | Java Manifest/load seam + Maven | Guacamole 启动日志 `REGISTERED=READY` |
| FE007D-02 | connect 事件收到并立即启动 session-status；REVOKED/EXPIRED 关闭 tunnel | Java red/green + Maven | 日志字段与 Gateway 请求数 `>0` |
| FE007D-03 | force-release 后服务端关闭实际 tunnel，disconnect witness 和最终状态落地 | 既有 Gateway/Backend + Java 回归 | Compose 当前 JAR、真实 RDP tunnel、RELEASING→终态 |
| FE007D-04 | 事件凭据为空时同一认证用户上下文可安全取 Cookie；缺失仍拒绝 | Java red/green | 首次 connect/断开真实浏览器 |
| FE007D-05 | ZIP 使用正斜杠；Info-ZIP 不跳过 docs，安装不需 Python 补文件 | PS5.1 portable ZIP red/green | Ubuntu `unzip -t`、文档存在性 |
| FE007D-06 | r8/r9 核心修复、409、CROSS_LEASE/NO_SESSION、rollback/redeploy 不回归 | 全量本机门禁 | 公司补验与脱敏回传 |

## 5. 交付边界

FE-007C/r9 因公司 `SESSION_STATUS_REQUESTS=0` 和 `SERVER_TUNNEL_CLOSE=FAIL` 仅保留历史证据，
不得继续执行。FE-007D 完成本机门禁后，冻结提交、镜像、Manifest、JAR、SOURCE-COMMIT、外层
SHA 和唯一 r10 ZIP；公司现场结果在脱敏回传前保持 `COMPANY_PENDING`。
