# ADR-0054 FE-007B 断开后新会话与 SPA 认证上下文

状态：`ACCEPTED（本机实现；公司待验证）`
适用范围：FE-005 r8 增量包、同源 Guacamole handoff、断开后的新 launch/redeem、旧票据拒绝。

## 决策

1. `DISCONNECTED` 租约的下一次进入是新会话，不复用旧的已连接 launch intent。API 在锁定租约后
   同步取消旧 claims/intents 并排入 revoke，再创建新的 pending intent；Gateway browser ticket 的
   物理撤销由受控 outbox worker 完成，旧 API intent/claim 在事务提交后立即不可授权，现场必须先
   观察 worker 消费和固定拒绝结果，不把异步撤销窗口当作旧票据可继续使用的许可。
2. `INITIAL_REDEEM` 允许 `PENDING` intent 绑定 `LEASED` 或 `DISCONNECTED` 租约；任何 `CONNECTED/EXPIRED/CANCELLED` 旧 intent 仍拒绝。这样只放行新 intent，不放宽旧票据 409。
3. Guacamole SPA 的 origin 级 `localStorage.GUAC_AUTH_TOKEN` 在每次同源 handoff 前由前端删除。前端不接触 `document.cookie`；HttpOnly cookie 路径轮换和票据签发仍由 Gateway 完成。
4. 连接顺序必须是：旧 session 见证断开 → 新 launch/reference → 新 initial redeem → 新 browser handoff → 新 connect。任何旧 reference、跨租约或撤销事件保持固定拒绝。
5. `DISCONNECTED` 后使用上一代已连接/失败/过期 intent 的旧幂等键固定返回
   `GUACAMOLE_NEW_INTENT_REQUIRED`（409）；只有新幂等键才能创建下一代 pending intent。

## 拒绝方案

- 不把 `DISCONNECTED` 加入旧 `CONNECTED` intent 的 `RECONNECT` 放行集合。
- 不仅改变窗口名，不清理 SPA token；窗口名不是 localStorage 隔离边界。
- 不让前端读取或篡改 HttpOnly cookie，也不允许手工清理浏览器状态作为验收步骤。
- 不将所有 409 改为 200，或因重连失败提前释放租约。

## 回滚

若 r8 任一公司现场门禁失败，切换上一份批准包目录并按其入口执行；不得在公司环境编辑前端、
Gateway、数据库或迁移。r8 代码提交或包绑定发生变化后，旧 ZIP 立即失效，必须重新绑定最新完整 SHA。
