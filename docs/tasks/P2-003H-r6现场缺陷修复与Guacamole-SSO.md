# P2-003H：r6 现场缺陷修复与 Guacamole SSO 完整闭环

## 状态

`LOCAL PASS / COMPANY PENDING`

本任务基于公司回传的 `P2-003-COMPANY-VALIDATION-REPORT-r6`，用于统一修复并重新验证 r6 之后仍影响 P2-003E 完成的事项。当前不生成中间 ZIP；全部实现、测试、审查、文档和项目台账完成后，只生成一个新的最终交付包。

## 版本边界

- 当前基线：以主线最新完整提交为准；r6 交付包仅作为现场报告绑定证据。
- 公司现场临时修改不得直接回写为正式修复；必须在个人电脑主线实现、测试、审查后重包。
- 真实凭据、公司地址、医院信息、证书内容和现场原始日志不进入 Git。

## 缺陷分类

### A. 纳入本任务的确认修复

1. **Proxmox API 出口默认路由不确定**：API 虽加入独立 `proxmox-egress`，但多网络连接时默认路由可能落到 internal 控制网。Compose、运行时门禁和现场证据必须保证到受控 PVE HTTPS 出口的路由确定且可审计。
2. **Proxmox 基础 URL 配置不完整**：应用要求包含 `/api2/json` 前缀；模板、手册、preflight 和配置校验必须一致，并 fail closed 拒绝缺少前缀的值。
3. **Guacamole 数据库 Secret 处理**：Guacamole 1.6.0 官方镜像支持 `MYSQL_PASSWORD_FILE`；本任务不替换或绕过该合同。由于 Compose 本地 Secret bind mount 在现场可能以 root-only 权限呈现，增加受控启动包装器，仅在容器临时目录复制四个必要 Secret、设置 `guacamole` 用户只读权限并再降权启动官方 entrypoint。密码不得写入 Git、镜像层、日志或普通环境模板。
4. **Guacamole Secret 文件权限**：启动包装器必须在不放宽 Secret 边界的前提下读取数据库密码及扩展运行时输入；补充实际容器用户/权限门禁和负向测试。
5. **Gateway revoke 合同**：`RevokeRequest` 已包含受控 `reason`，服务层和 HTTP 路由必须完整透传并测试 `LEASE_RELEASED`、`LEASE_EXPIRED`、`FORCE_RELEASED`。
6. **ticket cookie TTL**：自动 SSO 不能因默认 60 秒在受控浏览器操作期间过期。统一设置可配置且不超过 launch 合同的 TTL，补充响应头、过期和重连测试。
7. **PVE URL 及运行时 helper 现场门禁**：增加容器内可执行 helper、实际运行镜像 revision、PVE URL 规范和 API 到 PVE 的只读 GET 证据，避免宿主机通过而容器未通过。

### B. 不直接作为代码缺陷，先补证据/核对

1. **`remote-ops-runtime-env` 与 `remote-ops-app-entrypoint`**：前者是 sync-worker 一次性任务专用 helper，后者是 API 进程 entrypoint；两者并非同一职责。需在公司镜像内确认 helper 存在、可执行并能加载受控运行时环境。若缺失才回到镜像构建链修复。
2. **Nginx `/api/` 与 `/p2-003e/` location**：当前主线模板已包含这两个 location。需核对公司实际安装的 Nginx 配置是否来自最新包；若模板 hash 正确而现场配置过期，按运行手册重新安装，不把现场漂移误记为源码缺陷。

## 明确不在本任务范围

- 不绕过医院 VPN、堡垒机、MFA 或验证码。
- 不把 Guacamole 或 Gateway 改造成新的医院堡垒机。
- 不把真实 Proxmox/医院地址写入模板或测试。
- 不在公司 Ubuntu 在线构建或拉取业务镜像。
- 不在修复未冻结前生成正式交付包。

## 验收门禁

### 本机

- Backend/Gateway 定向和全量测试通过；新增 revoke、cookie TTL、PVE URL、Secret wrapper 测试通过。
- Compose 静态、PowerShell 5.1、Bash、镜像 provenance、离线重建和敏感扫描通过。
- `tools/test-p2-003h-guacamole-runtime.ps1` 在本机 Docker/Guacamole 1.6.0 中验证 root 与非 root 缺失 Secret 均以安全错误退出；公司现场仍由 `ubuntu-validate.sh` 执行正向用户/权限门禁。
- 负向测试覆盖：缺少 `/api2/json`、错误默认路由/网络成员、Secret 不可读、明文密码、revoke reason 丢失、ticket 过期。
- 当前源码、镜像、JAR、Manifest、SOURCE-COMMIT 和唯一 ZIP 绑定同一最终 SHA。

### 公司 Ubuntu

- 以新唯一 ZIP 重新执行 `preflight/load-images/deploy/status/validate`。
- 容器内 PVE HTTPS 只读刷新成功并取得脱敏证据。
- sync-now 使用 helper 成功，未依赖现场手工绕行。
- Nginx 实际配置来自新包，HTTPS 同源 API/Gateway/Guacamole 路径可用。
- Guacamole 自动 SSO 完成，不能停留在登录界面；随后完成断开、重连、释放和拒绝路径。
- 任何临时修改、`PARTIAL` 或 `PENDING` 均不得标记 P2-003E 完成。

## 交付与回滚

- 修复期间产生的 TAR、Manifest、镜像和 ZIP 仅存放临时构建目录并标注候选。
- 全部门禁通过后才生成一个最终 ZIP；若主线再提交，旧包立即失效。
- 公司侧失败时保留现场用于只读诊断，不删除卷或数据库；回滚使用包内正式 rollback 手册。
