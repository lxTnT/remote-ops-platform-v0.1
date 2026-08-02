# ADR-0034：受控 Guacamole Gateway 架构与一次性入口

状态：`ACCEPTED`
日期：2026-08-02
适用范围：P2-003 Guacamole 工作空间会话闭环

## 背景

P2-003 当前只完成了应用侧窄协议 Provider。Provider 可以向固定的
`HTTPS POST /v1/launches` 发送短期启动引用，但 P0 Guacamole Compose
没有 Gateway 控制面、浏览器入口兑换或生命周期事件回调能力。若直接把
Provider 作为完成结果，会形成“应用侧已完成、实际连接不可用”的半成品。

## 决策

1. 增加独立的受控 `remote-ops-guacamole-gateway` 服务。它不替代医院 VPN、
   医院堡垒机或 Guacamole 管理控制台。
2. Gateway 只加入独立的 `remote-ops-control` 网络，并通过受控的 Guacamole
   操作入口完成浏览器会话建立；不得加入 `guac-backend`、访问 Guacamole
   MySQL/guacd 或暴露管理 API。
3. 启动流程采用短期、一次性、不可伪造的浏览器入口兑换合同。业务 API 不返回
   Guacamole 管理 Token、密码或长期 URL；浏览器入口和兑换细节必须在
   P2-003A 中冻结并通过测试。
4. Guacamole 认证和生命周期事件采用与 Guacamole 1.6.0 兼容的自定义认证/
   Listener 扩展。不得默认采用一个覆盖多连接的共享 service account；若确需
   例外，必须单独安全批准并证明不会产生跨连接越权。
5. connect/disconnect 事件使用独立的内部认证密钥和短重试/可靠投递机制。
   未配置事件认证时，应用不得启用可产生外部启动意图的 Gateway Provider。
6. API、Gateway、sync-worker、MySQL 和 Guacamole 只接收各自必需的环境变量；
   CA、密钥和扩展配置采用运行时只读挂载，不进入 Git、镜像或日志。
7. P2-003 的最终验收必须覆盖：API→Gateway、Gateway→Guacamole、浏览器入口、
   connect/disconnect、租约状态和失败重试的完整闭环。所有范围冻结、代码/测试/
   文档/台账完成后，每阶段只生成一个最终 ZIP。

## 非目标

- 不实现 VPN 自动登录、验证码采集、MFA 绕过或医院网络穿透。
- 不绕过或替代医院 Web 堡垒机。
- 不实现医院资产级 SSH/RDP 代理、资产发现或批量命令。
- 不把 P0 的 Guacamole Web、MySQL 8.0 或 guacd 直接当作业务 Gateway。

## 回滚

停止 Gateway 并移除应用侧 Gateway 配置后，Provider 必须回到 fail-closed；
保留租约、启动意图、会话和审计历史，不删除业务数据。Guacamole 扩展回滚
不得改变 P2-001/P2-002 状态机或 Proxmox 快照。

## 关联任务

- `P2-003A`：浏览器入口与启动合同
- `P2-003B`：Guacamole 1.6.0 认证/Listener 扩展 POC
- `P2-003C`：Gateway 服务、幂等票据与事件可靠性
- `P2-003D`：Compose 网络、Secret 隔离、离线交付
- `P2-003E`：公司 Ubuntu 真实闭环验收
