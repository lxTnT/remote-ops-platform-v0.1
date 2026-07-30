# ADR-0024：Phase 0 以 PASS WITH FOLLOW-UP 退出

状态：ACCEPTED
日期：2026-07-30

## 决策

Phase 0 核心技术 POC、时间同步及至少一家代表性医院 VPN → Web 堡垒机链路已经通过。项目以 `PASS WITH FOLLOW-UP` 退出 Phase 0，并允许启动 Phase 1 本地基础开发。

## FOLLOW-UP

以下事项不阻断 Phase 1 本地前后端基础开发，但在正式医院联调、预生产或生产前必须完成：

1. 正式上架换 IP 后重新验证 NTP、RDP、Guacamole、路由、ACL 和代表性医院链路；
2. 完成历史上需要手机热点医院的网络准入和端到端验证，R-001 保持 `OPEN`；
3. 补充医院链路 30 分钟、2 小时和 8 小时稳定性证据；
4. 补齐 10 家试点医院兼容矩阵和正式网络放行清单；
5. 完成全部目标 Windows 工作空间的 Edition、Build、生命周期和授权盘点，R-014 保持 `OPEN`；
6. 正式使用前取消 RDP 忽略证书例外，并完成基础设施加固、日志轮转、备份和黄金模板。

## 依据

- `docs/reports/phase-0-poc-result.md`
- `EV-GUAC-001`、`EV-D015-001`、`EV-TIME-001`、`EV-STAB-001`、`EV-HOSP-001`
- 用户对现场结果和代表性医院链路的确认

原始证据保存在公司环境，不进入 Git。

