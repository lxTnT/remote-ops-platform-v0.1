# ADR-0060：FE-009 租约到期扫描与 RELEASING 安全收口

状态：`ACCEPTED / LOCAL_IMPLEMENTATION_COMPLETE / PACKAGE_BUILDER_READY / COMPANY_PENDING`

适用边界：本 ADR 在 FE-009A `v0.7.0-r2` 包内保留为历史/基础说明；重连后撤销代际和受控恢复以 ADR-0061 为当前入口。

日期：2026-08-19

## 背景

公司 FE-008-DEF-01 回传指出：一条超过租约期限的 `DISCONNECTED` 记录没有取得
`LEASE_EXPIRED`/worker 扫描证据，另一条已进入 `RELEASING` 的记录在 force-release 后
长期占用实例。源码核对确认 `expire_due_leases` 原先只把 `LEASED` 和 `DISCONNECTED`
放入 worklist，且扫描没有固定计数日志；但 `RELEASING` 也不能因为“过期”就无条件终态，
否则可能把仍可操作的外部 RDP 会话释放给下一位使用人。

## 决策

1. `revoke-worker` 继续是唯一到期扫描调度器。每个扫描周期记录候选数、`EXPIRED` 数、
   安全收口的 `RELEASING` 数和被阻断的 `RELEASING` 数；日志不含租约 UUID、Ticket、
   Cookie、医院、连接或凭据。
2. `LEASED`/`DISCONNECTED` 保持原有 expected-end、断开宽限、活动 RemoteSession、
   CONNECTED/已提交 handoff 事实和审计门禁；任一门禁不满足就不终态释放。
3. `RELEASING` 只在以下条件同时成立时允许无 disconnect witness 兜底：已到 expected-end、
   release 计时超过 `APP_GUACAMOLE_DISCONNECT_ALERT_SECONDS`、所有该租约 revoke outbox
   均为 `SUCCEEDED`、无活动 RemoteSession、无 CONNECTED 或已提交 handoff 事实。普通请求
   回到 `RELEASED`，force 请求回到 `FORCE_RELEASED`，并沿用 `LEASE_NO_SESSION_RELEASED`
   审计；否则保持 `RELEASING`。
4. revoke-worker 必须收到与 API 一致的断开宽限、无会话告警窗口和扫描周期配置；Compose
   静态测试锁定这些变量确实注入 worker，避免现场只修改 API 容器而 worker 静默采用默认值。
5. 现场仍必须回传真实 worker 扫描日志、`LEASE_EXPIRED`/安全收口审计、实例可再分配和
   活动会话阻断证据。个人电脑红绿测试不能替代公司 MySQL、Gateway、Guacamole 和 RDP 证据。

## 非目标与回滚

- 不为活动 RemoteSession、CONNECTED/已提交事实、revoke 失败或人造 RemoteSession 增加
  宽泛超时旁路；这些情况继续 fail-closed 并保留 `RELEASING`。
- 回滚只切换到上一批准包并按其 `status/validate` 运行，不手工改库、不删除审计和不执行
  PVE/Guacamole 外部清理。

## FE-009 独立试点交付边界（2026-08-19）

本 ADR 的本机实现和回归纳入 `FE-009 v0.7.0-r1` 独立受控试点包准备；本轮只验证
builder、validator、PS5.1 合同和本机门禁，不生成正式 ZIP。公司 worker、MySQL 8.4、Gateway、
Guacamole、POOL、Proxmox 和浏览器证据保持 `PENDING`。FE-010 因 Guacamole 同连接 join/控制
交接 POC 架构阻断而 `deferred / POC_BLOCKED`，不进入 FE-009 包；历史“联合包”文字不再作为当前执行口径。
