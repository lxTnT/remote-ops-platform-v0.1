# ADR-0023：PVE 作为虚拟机内部时间入口

状态：ACCEPTED（待公司环境实施与验收）
日期：2026-07-30

## 背景

Phase 0 隔离 POC 尚未建立统一可信时间体系。Ubuntu 与 Windows 虚拟机需要使用一致、可审计的时间源，但 QEMU Guest Agent 和虚拟 RTC 只能辅助启动或恢复后的时钟校正，不能替代操作系统内持续运行的 NTP 客户端。

## 决策

采用以下时间链路：

```text
公司批准的可信上游 NTP
  → PVE chronyd
  → Ubuntu systemd-timesyncd
  → Windows W32Time
```

- PVE 是 VM 网段的内部 NTP 入口，并通过 `allow <VM管理网段>` 和防火墙限制 UDP/123 的访问范围。
- Ubuntu 24.04 明确配置 PVE 为 NTP 源。
- 非域 Windows VM 明确配置 PVE 为 W32Time 手工对等端；未来加入 AD 域时改用域时间层次。
- QEMU Guest Agent 继续启用，但只作为启动、暂停恢复或迁移后的辅助校时机制。
- PVE 必须同步到公司批准的可信上游。仅使用 PVE 本地 RTC 或 chrony `local` 模式只能证明内部一致，不能证明真实时间可信。

## 验收门槛

在下列条件全部满足前，不关闭 D-021 和 R-015：

1. IT 书面确认 PVE 的可信上游、责任人和 UDP/123 放行范围；
2. PVE、Ubuntu 与全部纳入范围的 Windows VM 均显示预期时间源和已同步状态；
3. 所有节点相对 PVE 的偏差绝对值持续小于 1 秒；
4. 保存首次、24 小时后、重启及暂停恢复后的脱敏证据；
5. Ubuntu 预检重新取得完整 `RESULT: PASS`；
6. 项目经理审核证据并更新项目状态。

## 影响

- D-021 临时豁免继续有效且范围不扩大；
- 医院网络、Phase 1、预生产和生产仍受时间同步门禁约束；
- Windows 版本生命周期和授权风险不因时间同步方案而关闭。
