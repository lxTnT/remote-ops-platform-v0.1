# ADR-0052 受控断开与浏览器 Cookie 轮换

状态：`PROPOSED / FE-007 实现前冻结`  
适用范围：RemoteOps 浏览器 handoff、Gateway、Guacamole extension、Lease 生命周期

## 决策背景

公司 FE-005/r5v2 现场对照确认：旧浏览器 ticket 为 `REVOKED` 时，同标签页的 Lease-B extension event 返回 `409 REVOKED_EVENT_ORDER`；新无痕窗口返回 `200`。现有前端“断开连接”按钮还依赖内存 Window 引用，并误走释放租约流程。

## 决策

1. Cookie 是 Gateway 的 HttpOnly 受控凭据。初始 redeem/handoff 由服务端以固定同源 Cookie 策略轮换当前 browser session/ticket；前端不得读取或清除 Cookie。
2. 旧 ticket、旧 browser session、replay 和 cross-lease 事件继续 fail-closed。任何兼容处理都必须以新 ticket/session 的服务端绑定为前提，不接受“只要有新 handoff 就放行”的旁路。
3. 用户断开是独立控制命令：关闭 Guacamole tunnel，保留租约，最终由 disconnect witness 进入 `DISCONNECTED`。用户释放和管理员 force-release 仍走现有释放状态机。
4. 断开命令必须幂等、可重试、可观测但不泄露秘密；浏览器刷新后状态来自服务端事实，不来自前端 Window 引用。
5. 连接失败必须在发起页提供稳定脱敏恢复动作；重试复用原 lease/operation key，不重复 acquire。

## 拒绝的方案

- 不使用 `document.cookie` 清除 HttpOnly Cookie。
- 不把用户“断开”实现为“释放租约”。
- 不把无 disconnect witness 视为已断开，也不因现场 409 而放宽 ticket/session/cross-lease 校验。
- 不以本机 mock、jsdom 或单独 API 200 代替真实浏览器和 Compose/Guacamole 现场证据。

## 回滚

若 FE-007 任何门禁失败，回滚到上一批准包目录；保留当前包和脱敏证据，不在现场修改数据库结构、Cookie、Gateway 或 extension 源码。
