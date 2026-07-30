# Guacamole 与 Windows 工作空间 POC 报告

状态：PASS（P0-002 技术执行项；Phase 0 最终阶段状态待项目经理按 D-024 裁决，详见 [phase-0-poc-result.md](phase-0-poc-result.md)）
报告日期：2026-07-30
任务：P0-002

## 执行方式

由于 Codex 位于个人家庭网络、公司工作机不能运行 Codex，本 POC 拆分为：

1. 个人电脑编写无秘密、可复现的部署和验收材料；
2. 公司工作机通过 SSH 和浏览器在公司内网人工执行；
3. 仅将人工复核后的脱敏证据带回仓库形成结论。

当前没有开放公网管理端口，也没有将真实 IP、账号、密码、Token、密钥或医院信息写入 Git。

## 已完成

- 完整阅读 V0.2 架构、安全、验收基线及 P0-001/P0-002 任务书。
- 明确个人电脑与公司内网之间的安全执行边界。
- 确认 Proxmox 物理机是虚拟化宿主机，Ubuntu 24.04 是管理 VM，Windows 10 是工作空间 VM；Ubuntu 管理 VM 已与组件安装基线对齐。
- 提供 Guacamole 1.6.0、guacd 1.6.0、MySQL 8.0 的 Compose 模板。
- 默认仅监听 Ubuntu `127.0.0.1`；MySQL 和 guacd 不发布主机端口。
- 提供只读预检、准备、部署、验证、脱敏取证和显式回滚脚本。
- 提供 Ubuntu、Proxmox 和 Windows 的脱敏只读盘点脚本。
- 提供两台 Windows、普通用户隔离及上传/下载独立开关的人工测试矩阵。
- 按 D-018 提供版本化 ZIP 白名单打包脚本、`MANIFEST.md`、`SHA256SUMS.txt` 和公司工作机 `Get-FileHash` 校验说明。
- 已制作独立 `linux/amd64` 离线镜像包，包含 Guacamole 1.6.0、guacd 1.6.0 和 MySQL 8.0；脚本 ZIP 与镜像 ZIP 分离。
- 明确 MySQL 8.0 只用于 Guacamole POC；V1 业务数据库版本将在后续单独验证 MySQL 8.4 LTS。
- 公司环境首次启动发现 MySQL 无权读取只读挂载的初始化 SQL；`v0.1.1` 已改为按镜像内 MySQL 组 ID 授予目录遍历和文件只读权限，未放宽为全局可写。
- 公司环境发现 Guacamole 仅连接 `internal` 后端网络时 Docker 未实际建立回环端口发布；`v0.1.2` 增加独立入口 bridge，仅 Guacamole 接入该网络，MySQL 和 guacd 继续留在内部后端网络。
- 公司环境发现 Compose 文件型 Secret 保留源文件 `0600 root` 权限，导致非 root Guacamole 进程无法读取数据库密码；`v0.1.3` 改为仅向 Guacamole 镜像实际组 ID 授予该文件组只读权限，MySQL root 密码继续保持 root-only。
- 公司环境进一步发现原 Secret 生成命令留下末尾换行；MySQL 入口脚本的 Shell 读取会去除该换行，而 Guacamole 文件属性读取保留文件内容，导致认证密码不一致。`v0.1.4` 改为生成无行终止符的固定 64 字节十六进制 Secret，并增加长度校验。

## 个人电脑静态验证

| 检查 | 结果 |
|---|---|
| Bash 脚本语法 | PASS |
| PowerShell 5.1 脚本语法 | PASS |
| Compose YAML 解析 | PASS |
| Guacamole 回环绑定、MySQL/guacd 无发布端口 | PASS（静态配置） |
| 数据库密码仅使用 Secret 文件 | PASS（静态配置） |
| ZIP 固定白名单与禁入目录 | PASS |
| ZIP SHA-256 与 `SHA256SUMS.txt` 一致 | PASS |
| ZIP 文本敏感内容防护扫描 | PASS |
| 三个镜像 TAR 格式与平台验证 | PASS |
| 三个镜像 TAR 逐文件 SHA-256 | PASS |
| 离线镜像 ZIP 五项固定白名单与整包 SHA-256 | PASS |

当前脚本包版本为 `0.1.4`，包含 23 个无秘密文件。个人电脑静态验证不包含真实 Docker 启动或公司网络验证；公司环境运行结果单独记录如下。

离线镜像包文件为 `remote-ops-guacamole-poc-images-v0.1.0-linux-amd64.zip`，大小 `776145868` 字节，整包 SHA-256 为 `3e2431322c0db12899af59ffaf290a53aa57e3fad2147e0affe7536114d67d17`。镜像包只有三个 Docker TAR、内部 Manifest 和逐镜像校验文件，不含环境配置或执行结果。

## 公司内网验证结果

| 验收项 | 状态 | 脱敏证据 |
|---|---|---|
| Ubuntu 部署预检 | PASS | 现场重新执行取得完整 `RESULT: PASS` |
| 时间同步 | PASS | PVE 上游、Ubuntu/Windows 持续时间源、T0/24h/重启/暂停恢复均通过 |
| Guacamole 服务启动与回环绑定 | PASS | 操作员回传 `deploy.sh` 健康、`verify.sh` 全项 PASS；三服务运行，MySQL healthy，Guacamole 仅 IPv4 回环发布，MySQL/guacd 无主机端口 |
| Windows VM-1 浏览器 RDP | PASS（POC 条件） | 操作员确认浏览器进入 VM-1；因现有 RDP 证书无法通过校验，仅对该已核对目标的 POC 连接启用忽略证书 |
| Windows VM-2 浏览器 RDP | PASS | 操作员确认浏览器进入 VM-2 且目标未串用 |
| 分辨率、键盘和中文输入 | PASS | 操作员确认功能验证通过 |
| 文本剪贴板双向传输 | PASS | 操作员使用无敏感测试文本确认双向通过 |
| 断线重连与会话保持 | PASS | 操作员确认验证通过 |
| 普通用户无法进入管理后台 | PASS | 操作员确认最小权限验证通过 |
| 上传关闭、下载关闭及分别授权 | PASS | 操作员确认文件传输方向开关及独立授权按预期通过 |
| 不同连接目录隔离 | PASS | 操作员确认各连接使用独立随机目录且隔离验证通过 |
| 测试文件与目录清理 | PASS | 操作员确认临时授权、测试文件和随机目录已完成清理 |

## Windows 10 执行前检查

操作员确认两台 Windows 10 工作空间 VM 的 Edition、Build、RDP Host 能力、厂商支持状态和授权合规检查均已完成并通过。脱敏报告不记录真实资产标识；仍不得以笼统的“Windows 10”名称或系统显示已激活替代版本支持与授权证明。

VM-1 当前依赖 Guacamole 连接级“忽略服务器证书”才能建立 RDP。该设置仅作为已人工核对目标的 Phase 0 POC 例外，不代表生产验收通过；正式使用前必须部署受信任的 RDP 证书或形成可审计的证书校验方案，避免目标冒充风险。

## D-015 验证口径

POC 仅使用无敏感测试文件，在工程师公司工作机与 Windows VM 之间验证。测试期间不得连接医院 VPN，也不得向医院资产传输。

Phase 0 验证 Guacamole 原生虚拟磁盘和上传/下载方向开关。租约级动态目录、大小/类型/配额、病毒扫描、业务审计和自动清理尚未实现，不纳入“已通过”结论。

## 回滚

- `rollback.sh --stop`：移除 POC 容器和网络，保留数据库卷。
- `rollback.sh --remove-data`：需要显式确认，仅在批准后删除 POC 数据卷。
- Windows 临时账号、Guacamole 普通用户权限和测试目录需由公司内网操作员单独撤销/清理。

## 当前结论

公司内网的 Guacamole 部署、两台 Windows 浏览器 RDP、交互体验、会话持续性、最小权限、D-015 文件传输方向控制和目录隔离均已由操作员确认通过，临时测试材料也已清理。时间同步已完成 PVE 上游、Ubuntu/Windows 持续时间源、T0/24h/重启/暂停恢复验证，Ubuntu 预检取得完整 `RESULT: PASS`。P0-002 技术执行项为 `PASS`；Phase 0 最终阶段状态由项目经理按 D-024 裁决，执行会话建议为 `PASS WITH FOLLOW-UP`。

历史上需手机热点的医院链路尚未在当前测试网段验证，R-001 保持 OPEN。正式上架换 IP 后的网络权限、医院端到端链路和 30 分钟/2 小时/8 小时稳定性采样均为 FOLLOW-UP，必须重新核对 NTP、RDP、Guacamole 连接、VPN/堡垒机链路和网络权限。RDP 证书忽略仍为 POC 例外，不能作为生产配置接受。

建议项目经理持续跟踪“个人电脑开发与公司内网人工执行之间的交接错误”风险；本执行包通过白名单打包、SHA-256、逐 Gate 手册和脱敏模板降低该风险，但不能消除人工执行依赖。
