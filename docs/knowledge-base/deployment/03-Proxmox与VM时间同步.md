# 03 Proxmox与VM时间同步

最后验证：2026-07-30

状态：已验证

## 时间链路

```text
公司批准的可信上游时间源
        ↓
PVE chrony
       ↙ ↘
Ubuntu systemd-timesyncd   Windows W32Time
```

PVE负责向上游同步，Ubuntu和Windows从PVE获得持续时间。QEMU Guest Agent和虚拟RTC只辅助状态交换或恢复，不能替代操作系统的时间同步服务。

## 已完成验证

- PVE上游源和chrony状态。
- Ubuntu实际Server指向PVE，`NTPSynchronized=yes`。
- Windows工作空间的W32Time来源指向PVE且状态已同步。
- T0、24小时连续观察、Ubuntu/Windows重启恢复、暂停/恢复后重新同步。
- Ubuntu preflight取得完整`RESULT: PASS`。

## 换服务器时复用

新环境必须重新确认PVE上游、UDP/123、防火墙、Ubuntu实际NTP Server、Windows对等端和重启/暂停恢复。旧环境的时间证据不能直接外推。

## 经验

时间同步不是一次性把时钟调准，而是验证持续源、偏差、重启和恢复。日志审计、证书、Token和后续认证都依赖可靠时间。

## 权威入口

`docs/adr/ADR-0023-PVE作为虚拟机内部时间入口.md`和`docs/tasks/P0-003-统一可信时间同步实施与验收.md`。
