# ADR-0021：Phase 0 隔离 POC 临时时间同步豁免

状态：ACCEPTED（项目经理已确认，仅限 Phase 0 隔离 POC）
日期：2026-07-30

## 背景

Phase 0 已在公司隔离环境完成 Guacamole 部署、两台 Windows 浏览器 RDP、最小权限、上传/下载方向控制、连接目录隔离、会话保持和测试材料清理。公司目前尚未确定覆盖 Proxmox、Ubuntu 管理 VM 和 Windows 工作空间 VM 的统一可信时间源，因此时间同步检查仍为 `PENDING`，不能记为 `PASS`。

## 决策

Phase 0 状态记为 `CONDITIONAL PASS`。时间同步要求临时记为 `WAIVED（仅限 Phase 0 隔离 POC）`，底层技术检查继续保持 `PENDING`；不得用豁免将其改写为 `PASS`。

豁免范围仅限不连接医院环境、无生产数据的 Phase 0 隔离 POC。豁免不适用于 Phase 1 联调、医院网络或任何生产部署。

风险责任人为项目经理；项目经理可书面转交基础设施负责人，但在完成转交前仍由项目经理负责跟踪。

## 已知风险

- PVE、Ubuntu、Windows 和公司工作机日志时间无法可靠关联；
- 审计时间戳不可信；
- 证书有效期判断可能受时钟偏差影响；
- 未来 AD/Kerberos、Token、Cookie 和会话有效期校验可能失败或产生错误结论。

本豁免不得用于关闭或降低相关风险的概率、影响或状态。

## 失效与关闭条件

以下任一条件发生前，豁免必须失效并恢复为阻断项：

- 进入 Phase 1 联调；
- 连接任何医院网络或资产；
- 进入预生产或生产部署。

关闭豁免必须同时满足：

1. 确定并批准统一可信时间源；
2. Proxmox 物理机、Ubuntu 管理 VM 和所有纳入范围的 Windows VM 均同步到可信时间体系；
3. 保存脱敏同步证据；
4. Ubuntu 预检重新取得完整 `RESULT: PASS`。

## 报告口径

- 时间同步：`WAIVED（仅限 Phase 0 POC）`；
- P0 状态：`CONDITIONAL PASS`；
- 不得写“时间同步通过”。
