# Phase 2 受控环境验证安排

状态：`PLANNED`

适用环境：公司工作机、公司 Ubuntu 24.04 VM、Proxmox 物理机及受控 Guacamole 环境。

个人电脑只负责构建/复核交付包和本地自动化验证，不连接公司内网、Proxmox、Guacamole 或医院网络。

## 1. 验证范围

本轮同时推进三个独立门禁，但每项单独记录结果。P2 应用运行时交付包是一个独立 ZIP；P2-001 的 MySQL 专用验收继续使用单独冻结的 DEV-002 验收包/目录，两个 Compose 项目和两个 `.env` 不得混用。

| 任务 | 验证目标 | 现场结论 |
|---|---|---|
| P2-001 | MySQL 8.4 迁移、约束和双连接租约竞争 | `PASS`（2026-08-01；用户回传 DEV-002 v0.3.0-r2 `validate` 与 `status` 均 PASS） |
| P2-002 | Proxmox 只读状态、快照新鲜度和 fail-closed 分配 | `PENDING`，取得脱敏证据后更新 |
| P2-003 | Guacamole 连接、断开、重复事件、租约释放和失败重试 | `PENDING`；需要受控 gateway provider 才能做真实连接 |

本轮不验证医院 VPN 自动登录、MFA/验证码、医院堡垒机替代或 V1 资产级 SSH/RDP 代理。

## 2. 执行前置条件

1. 由个人电脑生成一个绑定最新冻结提交的 P2 应用运行时单一交付 ZIP；包内包含当前 `app-runtime`、P2-002/P2-003 手册、验证计划和 Manifest/SHA。若公司 Ubuntu 尚无与当前源码提交匹配的 DEV-002 验收包，先停止并补齐该独立包，不得把两个 Compose 项目硬塞进同一个 `.env`。
2. 公司工作机校验外层 SHA-256、ZIP 内 Manifest 和 `SOURCE-COMMIT.txt`，确认三者指向同一冻结提交。
3. 公司 Ubuntu 已具备 Docker Engine、Compose v2、`curl`、`jq`、`openssl`、`unzip` 和受控目录权限。
4. 现场 `.env` 只在公司 Ubuntu 创建，权限为 `0600`；不得回传或提交完整内容。
5. 已完成数据库备份并确认回滚包、回滚目标和停止/恢复步骤。
6. P2-002 使用具备单 VM 只读权限的 Proxmox API Token，HTTPS 证书校验必须开启。
7. P2-003 如要验证真实连接，必须先确认受控 gateway provider 的接入方式、版本、测试连接映射和内部事件密钥；当前默认 provider 未配置时应保持 fail-closed，不得为了通过验收临时写入真实凭据。

## 3. 推荐执行顺序

### Gate A：交付包、运行时和数据库

1. 在公司工作机校验包和传输完整性。
2. 在 Ubuntu 的隔离目录执行应用部署入口，确认 Compose 项目、数据库卷和 P1/P0 项目隔离。
3. 在已校验的 DEV-002 独立目录执行 MySQL 8.4 专用验证入口，覆盖版本、InnoDB、utf8mb4、Alembic 升级/回滚/再升级、备份恢复和双连接租约竞争；不得从 P2 应用运行时目录直接复用 DEV-002 `.env`。
4. 保存脱敏 `RESULT`、迁移 head、MySQL 版本、测试摘要和失败原因。

### Gate B：P2-002 Proxmox 状态门禁

1. 配置受控 Proxmox 只读 Token 和 HTTPS API 地址。
2. 执行 `app-runtime` validate，确认配置不会回显 Token 或完整地址。
3. 对一个脱敏工作空间实例执行单 VM 刷新，确认最近 `RUNNING` 快照、同步时间和管理员审计。
4. 注入或观察一次超时/证书失败，确认保留最近成功快照，且不改变租约、占用槽位或业务状态。
5. 在无快照、过期快照、`STOPPED`/`UNKNOWN` 和刷新失败时尝试新租约，确认稳定返回 `VM_EXTERNAL_STATUS_UNSAFE`。

### Gate C：P2-003 Guacamole 会话闭环

1. 先确认 P2-002 有近期安全外部快照，再创建脱敏工作空间租约。
2. 调用 `POST /api/v1/leases/{id}/launch`，确认启动响应只包含平台内部短期引用，不包含 Token、密码、原始 URL 或 `remote_session_id`。
3. 在受控 gateway 触发一次合法 connect 事件和一次重复 connect 事件，确认只有一条活动 `RemoteSession`，租约进入 `IN_USE`。
4. 触发 disconnect 事件，确认会话记录脱敏原因、租约进入 `DISCONNECTED`；活动会话存在时普通释放必须被阻止，断开后释放才完成。
5. 注入 provider 超时/不可用，确认返回 `GUACAMOLE_UNAVAILABLE`，不创建会话、不进入 `IN_USE`、不释放实例且允许按原幂等引用重试。
6. 使用错误事件密钥、错误租约、错误连接映射和不同租约复用 session ID，确认稳定拒绝、状态不变并写入脱敏审计。

若受控 gateway provider 尚未准备，本 Gate 只能执行默认 fail-closed、事件授权拒绝和无配置路径，结论保持 `PENDING`，不得写成真实 Guacamole 连接通过。

## 4. 证据回传格式

只回传以下脱敏信息：

- 交付包文件名、外层 SHA-256、源码提交短 SHA；
- Ubuntu/Docker/Compose/MySQL/Proxmox/Guacamole 版本；
- 执行时间（以现场统一时间源为准）；
- 每个 Gate 的 `PASS`、`PENDING` 或 `FAIL`；
- 数量、耗时、稳定错误码和错误类别；
- 回滚是否演练、是否成功。

禁止回传真实 IP、域名、医院名称、VPN 地址、账号、密码、Token、密钥、验证码、手机号、连接 URL、原始响应和业务数据。

## 5. 退出标准

- 每个任务的原始验收项均有独立证据；不得用本地 Fake、SQLite 或 `app-runtime validate` 替代 MySQL/Proxmox/Guacamole 现场证据。
- P2-001 已取得用户回传的脱敏 PASS 结论并关闭；P2-002、P2-003 在各自现场证据审查前保持 `FOLLOW_UP`。
- 只有现场结果、回滚检查、风险关闭条件和项目台账同步完成后，项目经理才可关闭对应任务。
- 公司环境执行期间如主线产生新提交，当前交付包立即失效，必须重新冻结、重打包和复核。

## 6. 回滚原则

- 先保留数据库备份、脱敏日志和失败原因，再停止当前应用服务。
- 使用上一份已校验交付包和明确迁移目标回滚；不得直接删除业务卷或覆盖 P0 Guacamole 数据库。
- P2-003 provider 停止后保持默认 fail-closed，不删除租约、会话或审计历史。
