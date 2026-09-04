# ADR-0067：FE-012 到期 worker 只读 PVE 接线与预算

状态：`ACCEPTED / FE012-15_LOCAL_IMPLEMENTED_REVIEW_PASS / COMPANY_PENDING`

日期：2026-09-05

## 背景

ADR-0043/D-046 原先只为 P2-003 API 配置 `proxmox-egress`。FE-012 到期收口由
`revoke-worker` 创建 `HttpProxmoxProvider` 执行 PVE 检查，但公司现场出现到期后
`not_configured`、实例停在 `MAINTENANCE/CLEANUP_REQUIRED` 的证据，表明 worker 的运行时
地址、Secret、CA 和出口没有闭环。FE-012-15 因此扩展原 API-only 网络决策的适用范围；不改变
PVE 只读、最小权限和公司现场证据要求。

## 决策

1. 在 FE-012 运行栈中，`api` 与 `revoke-worker` 均可加入独立的非 internal
   `proxmox-egress` bridge；网络显式启用 masquerade、关闭 ICC，并为到 PVE 的出口设置确定的
   优先级。`sync-worker`、Gateway、Guacamole/guacd、数据库和前端不得加入该网络。
2. `revoke-worker` 使用与 API 一致的 PVE URL（HTTPS `/api2/json`）、只读 Token、运行时 CA、
   timeout、snapshot freshness 和共享 refresh deadline。Token 只从受控 Secret 挂载读取；入口可
   写入 root-only、非敏感 presence marker，验证器只检查固定状态码/布尔事实，不读取或打印 Token。
3. 到期收口仍必须依次满足撤销、会话/断开见证、文件清理、PVE 实时状态和当前绑定代次门禁，
   全部成功才允许 `READY`/再次申请。缺配置、错误 CA、401、超时、离线、非 RUNNING、活动
   tunnel、缺 witness 或清理失败继续 fail-closed，历史 `CLEANUP_REQUIRED` 不批量洗回 READY。
4. API-only 的原始网络限制仅在 FE-012-15 之前的 P2-003 基线范围内有效；本 ADR supersede
   其“仅 API 成员”部分，保留 ADR-0043 的网络属性、IT/主机防火墙证据和不跨功能复用出口要求。
5. 本机受控 TLS PVE stub、Compose/入口门禁和 worker 生命周期测试只证明代码边界；真实专属/共享
   池到期、复用、PVE/VM 和 rollback 必须由公司以冻结候选包验证。

## 安全与运维后果

- worker 获得的只是批准的 PVE 出口和只读输入，不获得 Docker socket、host network、PVE 写权限、
  Guacamole 数据库/guacd 网络或无关 Secret。
- worker 与 API 共用配置语义但拥有独立容器成员，网络最小权限和默认路由可由静态、preflight、
  runtime validator 及现场证据分别复核。
- refresh deadline 贯穿获取、到期收口和最终 PVE 检查，超时或异常不得把实例标为可复用。

## 验证与回滚

FE-012-15 的本机实现提交、双轴审查、受影响 Backend/Compose/Bash/PowerShell/Ruff 门禁已通过；
本机仍有既有文件传输磁盘阈值测试和 mypy 基线失败，不能写成公司通过。公司验证必须覆盖
DEDICATED/POOL 到期→释放→复用及错误配置负向。回滚只撤销本 ADR 对应的 Compose/入口/worker
配置，保留租约、卷、审计和 outbox；当前没有批准的旧包回滚目标，`ROLLBACK_TARGET=BLOCKED`。

## 关联

- supersedes：ADR-0043 的“仅 API 加入 proxmox-egress”成员范围
- 更新：D-046、R-038、R-117
- 实施任务：[FE-012-15](../tasks/FE-012-15-到期收口worker的PVE配置闭环.md)
