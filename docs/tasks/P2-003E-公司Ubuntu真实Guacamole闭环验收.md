# P2-003E：公司 Ubuntu 真实 Guacamole 闭环验收

状态：`TODO`
负责人：公司执行会话/项目经理

## 范围

- 在公司 Ubuntu 24.04、Proxmox、Guacamole 1.6.0 和脱敏测试工作空间上执行。
- 验证真实浏览器连接、断开、重复事件、租约释放、失败重试和回滚。
- 记录脱敏版本、状态码、时间、数量、错误类别、SHA 和回滚结果。

## 非范围

- 不把个人电脑测试当作现场通过。
- 不回传真实 IP、域名、医院名称、VPN、账号、密码、Token、CA 或业务数据。
- 不验证医院资产级 SSH/RDP 代理。

## 前置门禁

- P2-003A～D 已完成并冻结。
- P2-002 Proxmox CA/TLS 现场证据已满足本阶段依赖。
- 最终单一 ZIP 已通过发布清单和 SHA 校验。

## 验收矩阵

1. API→Gateway 固定 POST 与原样 launch reference。
2. 浏览器一次性入口进入目标 Guacamole 连接。
3. connect/disconnect 事件到达 API，状态为 `PENDING → IN_USE → DISCONNECTED → RELEASED`。
4. 重复事件、错误密钥、错误租约、错误连接映射均稳定拒绝。
5. Gateway 超时/TLS/重启后不创建孤立会话，原租约可按规则重试。
6. 普通释放、强制释放、断线宽限和审计记录均符合 P2-001/P2-003。

## 退出条件

所有必测项有脱敏证据且无阻断风险后，P2-003 才能关闭；否则保持 `FOLLOW_UP`。
