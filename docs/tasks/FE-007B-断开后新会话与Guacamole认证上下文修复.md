# FE-007B 断开后新会话与 Guacamole 认证上下文修复

状态：`LOCAL_GATES_PASS / COMPANY_PENDING`
来源：FE-005 r7 公司回传 `LEASE_B_CONNECT=FAIL`、`RECONNECT_FRESH_TICKET=FAIL`、DEF-13/DEF-14。

## 1. 背景与根因

r7 的部署、源码绑定和基础安全门禁通过，但同一浏览器在已见断开见证后再次进入工作空间仍失败：

- DEF-13：前端已经请求新的 launch/redeem，但后端把断开租约上的新幂等键重放为旧的已连接 intent；随后 `INITIAL_REDEEM` 与 `DISCONNECTED` 状态冲突，返回 409。
- DEF-14：Guacamole SPA 在同源 `localStorage` 保留 `GUAC_AUTH_TOKEN`。仅改变窗口名或轮换 HttpOnly cookie 不能清除该 origin 级 token，SPA 会继续使用已撤销 ticket 的认证上下文。

## 2. 目标与不变规则

1. 已取得 disconnect witness 的 `DISCONNECTED` 租约再次进入时，必须创建新的 pending launch intent；旧 launch、旧 claim、旧 browser ticket 先失效，旧 ticket/replay/cross-lease/revoked event 仍固定 409。
2. 新 intent 的 `INITIAL_REDEEM` 只允许在 `PENDING + (LEASED 或 DISCONNECTED)` 的受控状态组合中授权；旧 intent 不是 `PENDING` 时不得被放宽。
3. 前端 handoff 前只清理 Guacamole 明确使用的 `localStorage.GUAC_AUTH_TOKEN`；不得读取、写入或删除 `document.cookie`，HttpOnly cookie 仍由 Gateway 管理。
4. 新 handoff 必须在同一受控浏览器中可完成首次 connect=200，不依赖无痕窗口、手工清理 localStorage、包外脚本或人工放宽 409。
5. 释放、断开、revoke、无 witness 安全收口和旧 session reaper 的 fail-closed 规则不改变。

补充边界：旧 API intent/claim 在事务提交后立即不可授权；Gateway browser ticket 的物理撤销经受控
outbox worker 完成。公司补验必须记录 revoke worker 消费后再执行旧票据负向探针，不得把异步撤销
窗口误判为旧票据可用。

## 3. 实现范围

- `backend/app/guacamole/service.py`：断开后新 intent、旧事实失效、`INITIAL_REDEEM` 状态守门。
- `backend/tests/test_guacamole_adapter.py`：同租约断开→新 launch→新 initial redeem→新 session，以及旧 intent 拒绝回归。
- `gateway/app/service.py`、`gateway/tests`：接受 API 对新 pending intent 返回的 `DISCONNECTED` initial-redeem 状态，仍拒绝其他 operation/status 组合。
- `frontend/src/api/platform.ts`、对应测试：handoff 前清除 Guacamole SPA token，保持 popup 回退和 opener 隔离。
- 对应 ADR、验收矩阵、公司补验手册、包合同、项目台账和知识库镜像。

排除：真实公司环境/evidence 原始文件、凭据/医院数据、`document.cookie`、放宽 409、绕过 Gateway/Guacamole 事件或改变 RDP 证书例外范围。

## 4. 验收矩阵

| 编号 | 验收项 | 本机门禁 | 公司门禁 |
| --- | --- | --- | --- |
| FE007B-01 | `DISCONNECTED` 后 fresh launch/reference 与旧 reference 不同，fresh `INITIAL_REDEEM` 与 connect=200 | Backend red/green + 全量回归 | 同浏览器二次进入 |
| FE007B-02 | 旧 launch/ticket/replay/cross-lease/revoked event 仍 409/拒绝；旧幂等键在 DISCONNECTED 后返回 `GUACAMOLE_NEW_INTENT_REQUIRED` | 负向回归 | 旧票据重放矩阵 |
| FE007B-03 | handoff 前清理 `GUAC_AUTH_TOKEN`，不触碰 `document.cookie` | 前端 red/green + API 门禁 | 同标签页不手工清理仍首次 connect=200 |
| FE007B-04 | 既有释放、disconnect witness、reaper、无会话安全收口不回归 | Backend/Gateway/Frontend 全量门禁 | Lease-A→Lease-B 完整顺序 |
| FE007B-05 | 迁移、脚本、敏感扫描、阶段路径、Manifest/JAR/SOURCE/ZIP/SHA 绑定 | 冻结提交后复跑 | 包校验、rollback/redeploy |

## 5. 交付边界

代码、任务书、ADR、报告、公司手册、台账和知识库镜像全部冻结后，才允许从同一完整 SHA
生成唯一 `FE-005-remote-ops-v0.5.0-r8.zip`。r7 因 DEF-13/DEF-14 失败而不得继续执行；
公司浏览器、Compose、Guacamole、MySQL 和 JAR 证据保持 `COMPANY_PENDING`，不能用本机测试替代。
