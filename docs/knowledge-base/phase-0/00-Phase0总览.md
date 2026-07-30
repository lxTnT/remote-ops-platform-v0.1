> 状态：PASS WITH FOLLOW-UP（已退出）
> 最后同步：2026-07-30

## 目标

Phase 0 用最小环境验证“公司浏览器 → Guacamole → Windows VM → 医院 VPN → 医院 Web 堡垒机”的关键技术和网络假设，不开发完整业务平台。

## 已完成

- Proxmox 物理机、Ubuntu 24.04 管理 VM 和 10 台 Windows 工作空间 VM 已准备。
- Guacamole、guacd 和 MySQL 离线部署通过。
- 两台 Windows 浏览器 RDP 与普通用户权限隔离通过。
- 分辨率、键盘、中文输入、文本剪贴板、断线重连和会话保持通过。
- 文件传输全关闭、仅上传、仅下载和双向四种策略通过。
- 每连接随机目录隔离以及测试授权、文件和目录清理通过。
- PVE、Ubuntu和Windows持续时间同步、24小时、重启、暂停恢复和完整预检通过。
- 至少一家代表性医院 VPN → Web 堡垒机链路通过。

## FOLLOW-UP

- 热点医院及正式上架网络准入。
- 正式上架换IP后的端到端复验。
- 医院链路30分钟、2小时和8小时稳定性验证。
- 完整10家兼容矩阵和全量Windows授权盘点。

## 特别说明

D-021历史时间豁免已被D-023取代，R-015关闭。D-024中的FOLLOW-UP不阻断Phase 1本地基础开发，但阻断正式医院联调和生产化。

## 权威来源

- `docs/project/STATUS.md`
- `docs/tasks/P0-001-基础设施与网络POC.md`
- `docs/reports/guacamole-windows-poc.md`
- `docs/adr/ADR-0021-Phase0时间同步临时豁免.md`
- `docs/adr/ADR-0024-Phase0以PASS-WITH-FOLLOW-UP退出.md`
