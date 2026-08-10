# P2-003E：公司 Ubuntu 真实 Guacamole 闭环验收

状态：`DONE / COMPANY_ACCEPTED_WITH_CONTROLLED_CERTIFICATE_FOLLOW_UP`
负责人：公司执行会话/项目经理

## 范围

- 在公司 Ubuntu 24.04、Proxmox、Guacamole 1.6.0 和脱敏测试工作空间上执行。
- 验证真实浏览器连接、断开、重复事件、租约释放、失败重试和回滚。
- 记录脱敏版本、状态码、时间、数量、错误类别、SHA 和回滚结果。

## 非范围

- 不把个人电脑测试当作现场通过。
- 不回传真实 IP、域名、医院名称、VPN、账号、密码、Token、CA 或业务数据。
- 不验证医院资产级 SSH/RDP 代理。

## 历史阻断（已关闭）

P2-003F/P2-003H 的公司验证缺陷已在个人电脑完成本机修复，但 r7 公司回传又发现三项
P2-003I 交付包缺陷：Compose 零优先级渲染解析、Guacamole 密码子进程环境以及 Gateway
迟到/重复 extension event 处理。P2-003I 修复后的 r8 唯一交付物尚未完成公司复验；本任务仍等待按最新
冻结提交重新绑定的交付物、公司 IT/安全脱敏证据和真实 Guacamole 闭环。浏览器 origin 缺失、占位符、非 HTTPS、
带路径或三项漂移时，P2-003F/P2-003I preflight/config 必须先行失败，不得以现场临时修改后继续
作为本机通过证据。上述阻断已由 r10 公司报告和补验关闭。Windows 测试 VM 仍使用 D-054
允许的 `ignore-cert=true` 受控例外；医院、预生产和生产不适用，R-045/R-048继续跟踪
受信任证书部署和例外移除。

## 前置门禁

- P2-003A～D 已完成并冻结。
- P2-002 Proxmox CA/TLS 现场证据已满足本阶段依赖。
- 最终单一 ZIP 已通过发布清单和 SHA 校验。
- 当前 P2-003 Compose 项目的 `app-mysql` 已具有本阶段的**受控测试
  Fixture**。不得假设它与旧的 `app-runtime`、DEV-002 或 P2-002 Compose
  项目共享数据卷。
- 管理员已通过飞书同步将一个脱敏测试医院写入本项目数据库；医院主数据不能通过
  直接 MySQL 写入或从其他 Compose 数据卷复制。
- 管理员已通过平台 API 创建一个 `TEST` / `DEDICATED` / `ENABLED` 远程环境，
  一个 `AVAILABLE` 工作空间实例，以及一个已完成首次改密的受控 `OPERATOR`。
- 工作空间已在 PVE 中处于运行状态，并已从**当前 P2-003 app-mysql**写入近期、
  无新错误的 `RUNNING` 快照。
- 公司主机已创建 `runtime/p2-003e-fixture.env`，并执行：

  ```bash
  bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-precheck
  bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-record-readiness
  ```

  两步均必须为 `RESULT: PASS` 后才允许申请租约或执行浏览器 handoff。precheck 只读，
  gate-record 仅记录短时效审计证明；两者均不会创建医院、环境、实例、租约或目录映射。
- 公司工作机浏览器只通过 P2-003F 的 Nginx HTTPS 模板访问；API、Gateway 和
  Guacamole 容器端口仍为 loopback-only。浏览器必须完成本地 Cookie 登录、固定
  redeem、HttpOnly ticket cookie 和固定 `/guacamole/` handoff；不得直接访问 ticket
  或绕过 Gateway。

## 验收矩阵

1. API→Gateway 固定 POST 与原样 launch reference。
2. 浏览器一次性入口进入目标 Guacamole 连接。
3. connect/disconnect 事件到达 API，状态为 `PENDING → IN_USE → DISCONNECTED → RELEASED`。
4. 重复事件、错误密钥、错误租约、错误连接映射均稳定拒绝。
5. Gateway 超时/TLS/重启后不创建孤立会话，原租约可按规则重试。
6. 普通释放、强制释放、断线宽限和审计记录均符合 P2-001/P2-003。

## 退出条件（已满足）

所有必测项均有 r10 公司脱敏证据：部署门禁、同步、PVE/readiness、浏览器 handoff、SSO、
RDP、事件幂等/错误拒绝、普通/强制释放、Gateway 超时/TLS/重启重试、rollback/redeploy。
无包外修改；P2-003E/P2-003K关闭。仅证书例外后续风险保持 OPEN。

## 现场 Fixture 失败处理

- `FIXTURE_HOSPITAL_SYNCED=FAIL`：先完成本 Compose 项目的受控飞书同步；不要直接
  写入 `hospitals` 表，也不要从别的 MySQL 卷复制记录。
- `FIXTURE_ENVIRONMENT_ENABLED`、`FIXTURE_INSTANCE_READY` 或
  `FIXTURE_OPERATOR_READY=FAIL`：由管理员使用本地 HTTPS API/受控管理界面创建或
  修正相应测试对象；不得直接改库。
- `PROXMOX_SAFE_RUNNING_SNAPSHOT=FAIL`：确认只读 PVE Token、CA、节点/VMID，执行
  该实例的管理员刷新；快照再次安全后重新执行预检。
- `FIXTURE_CATALOG=FAIL`：由 Guacamole 受控配置负责人补全相同 opaque connection ID
  的 protocol 和必要参数，然后在无活动会话时重建 Guacamole 服务；不得在回传内容中
  写出目录参数。
