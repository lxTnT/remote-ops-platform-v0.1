# FE-012-19D r6 业务验收 RED 记录

验证日期：2026-09-10。适用环境：公司 Windows 控制端、现有 Ubuntu VM 与 Docker 29.1.3。
本文件是冻结后的非执行性验收记录，不修改 r6 包内容，不代表 FE-012-19 全阶段验收完成。

```text
TASK=FE-012-19D
R6_FREEZE_SHA=967f9074ae251ae2ad81a2b8329cd84425efb13d
R6_PACKAGE=FE-012-remote-ops-v0.9.0-r6.zip
R6_PACKAGE_SHA256=bb83c3f01c6b3de973fcac28147bd6d6c7f174dbcd27d8defd7d3c24e5113afe
RDP_FRESH_REPLAY_COUNT=2
RDPDR_NEGOTIATION=PASS
RDP_TUNNEL=FAIL
GUACAMOLE_ERROR=FILE_TRANSFER_STREAM_NOT_STARTED
DIAGNOSTIC_SEQUENCE=DOWNLOAD body stream=0 METADATA STARTED
DIAGNOSTIC_REJECTION=DOWNLOAD ack stream=0 FILE_TRANSFER_STREAM_NOT_STARTED
API_HEALTH=PASS
GATEWAY_HEALTH=PASS
R6_RUNNING_SERVICES=11
R6_JAR_SHA256=de35b8edd9e71843307b91f024aafe536ce628c0cc252f83c7a38f80c44dae84
TEMPORARY_DIAGNOSTIC_OVERRIDE=APPLIED_AND_REMOVED
LEASE_CLEANUP=PASS
FE012_14=BLOCKED_BY_RDP_RED
FE012_15=PENDING
HISTORICAL_TAIL=PENDING
CUMULATIVE_MATRIX=FAIL
ROLLBACK_REDEPLOY=PENDING
OVERALL_RESULT=BLOCKED
```

## 脱敏证据

- 第一次 fresh rdp-01 租约：浏览器进入 Guacamole 后立即显示内部错误；页面没有形成可交互的 RDP 会话。
- 第二次 fresh rdp-01 租约：在临时打开有界诊断后，同一位置再次复现；结构化事件先记录
  `DOWNLOAD / body / stream=0 / METADATA / STARTED`，随后记录
  `DOWNLOAD / ack / stream=0 / FILE_TRANSFER_STREAM_NOT_STARTED / REJECTED`。
- guacd 同期记录 RDPDR 1.13 已连接，随后内部 RDP 客户端断开；没有出现 RDP 凭据、协议协商或
  VM 不可达错误。因此本 RED 位于 Guacamole 文件流解释器，不是 API、Docker daemon 或 RDPDR 建链。
- 当前生产解释器的可疑路径是：server-side metadata body 注册为 `SERVER/DOWNLOAD`，随后同一
  stream 的 server-side ACK 进入同向 ACK 保护并抛出 `FILE_TRANSFER_STREAM_NOT_STARTED`。
  对应代码路径为 `LeaseTransferInterpreter` 的 server ACK 分支和同向 metadata ACK guard；本轮只
  记录证据，没有在冻结源码上猜测性修改。
- 诊断结束后已用基础 Compose 单独重建 Guacamole；诊断开关为关闭、JAR SHA 与 r6 身份一致，
  API/Gateway healthy、Guacamole running、guacd healthy，登录入口返回 200。两条失败租约均按页面
  流程释放为 `RELEASED`。

## 门禁结论

19D 的 RDP/RDPDR 前置失败，后续真实上传、四策略、到期复用、长尾观察和累计矩阵不能继续执行，
也不能把历史 18A/18B/18D 证据代签 r6。当前 r6 应保留为已部署但业务验收阻断的现场状态；不得进入
19E 回滚再部署或 19F 发布登记。

下一步必须建立独立 RED 修复任务：先用真实 Guacamole/guacd 方向序列写确定性 RED，再做最小生产
修复和回归。任何生产代码、测试、Compose、验收合同或交付文档变化都必须重新完成审查、冻结，
重建 JAR、八项镜像、sidecar 和 r6 包，并从 19D 首项重新开始；本轮不生成新包。
