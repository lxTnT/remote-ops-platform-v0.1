> 状态：CONDITIONAL PASS（尚未关闭）  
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

## 尚未完成

- 统一可信时间源及全链路同步。
- 代表性医院 VPN 和堡垒机链路验证。
- 30 分钟、2 小时和 8 小时稳定性验证。
- 最终兼容矩阵、网络放行清单和 Phase 1 准入评审。

## 特别说明

时间同步为 `WAIVED（仅限 Phase 0 隔离 POC）`，技术状态仍为 `PENDING`，不得表述为通过。由于豁免不适用于医院网络，医院链路执行必须等待时间门槛关闭。

## 权威来源

- `docs/project/STATUS.md`
- `docs/tasks/P0-001-基础设施与网络POC.md`
- `docs/reports/guacamole-windows-poc.md`
- `docs/adr/ADR-0021-Phase0时间同步临时豁免.md`
