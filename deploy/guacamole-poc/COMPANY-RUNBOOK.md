# 公司工作机执行手册

本手册在公司网络执行。Proxmox 物理机是虚拟化宿主机，Ubuntu 24.04 是其上的管理 VM，Windows 10 是工作空间 VM。公司工作机只需要 OpenSSH 客户端和浏览器。

## Gate 0：授权与材料

执行前确认：

- 处于批准的变更窗口；
- Ubuntu、Proxmox 和两台 Windows 均属于 POC 范围；
- Windows 使用临时低权限账号，RDP Host 与授权状态已经 IT 确认；
- 不连接医院 VPN，不使用医院凭据或数据；
- 没有把公司管理端口映射到公网；
- 已按 `PACKAGE-TRANSFER.md` 校验 ZIP 的 SHA-256。

任一项不满足：停止，不运行写操作。

Windows 10 工作空间 VM 进入 RDP 配置前必须分别确认 Edition、Build、RDP Host 能力、厂商支持状态和授权合规。不能仅凭“Windows 10”名称推断仍受支持；任一项未知时保持 `PENDING`，不得判定验收通过。

## Gate 0.5：Ubuntu 24.04 管理 VM 组件

仅使用公司批准的 Ubuntu 软件仓库安装以下基线，不添加第三方 Docker APT 源：

```bash
sudo apt update
sudo apt install -y --no-install-recommends \
  docker.io \
  docker-compose-v2 \
  openssh-server \
  ca-certificates \
  curl \
  openssl \
  unzip \
  zip \
  rsync \
  jq \
  netcat-openbsd \
  qemu-guest-agent \
  systemd-timesyncd

sudo systemctl enable --now docker ssh systemd-timesyncd qemu-guest-agent
sudo docker version
sudo docker compose version
systemctl is-active docker ssh systemd-timesyncd qemu-guest-agent
```

预期：Docker Engine 和 Compose v2 能显示版本，四个服务均为 `active`。若 `qemu-guest-agent` 未启动，先确认 Proxmox 中该 Ubuntu 管理 VM 已启用 Guest Agent 设备，不得自行修改其他 VM。不要在 Ubuntu 管理 VM 直接安装 Java、Tomcat、MySQL 或 FreeRDP；Guacamole、guacd 和 MySQL 使用离线镜像。

失败分支：APT 无候选版本或无法访问软件源时停止，由 IT 提供公司镜像源或经校验的 Ubuntu 24.04 离线 DEB 集合；不得混用 Ubuntu `docker.io` 与 Docker CE 包，不运行 `curl | sh` 安装脚本。

## Gate 1：把执行包放到 Ubuntu

公司工作机 PowerShell：

```powershell
scp -r .\guacamole-poc company-guacamole-poc:/tmp/guacamole-poc
ssh company-guacamole-poc
```

Ubuntu：

```bash
if [ -e /opt/guacamole-poc ]; then echo 'STOP: target exists'; exit 1; fi
sudo install -d -m 0750 /opt/guacamole-poc
sudo cp -a /tmp/guacamole-poc/. /opt/guacamole-poc/
sudo chown -R "$USER":"$USER" /opt/guacamole-poc
cd /opt/guacamole-poc
chmod 0750 scripts/*.sh
```

预期：目录中不存在 `.env`、`runtime/`、日志、真实目标文件或执行结果。

失败分支：

- SSH/SCP 不可达：由公司 IT 修复公司内网访问，不开放公网端口。
- 目标目录已存在：停止并确认是否为现有环境，禁止覆盖。
- 当前账号无授权 sudo：停止，由 IT 配置受控权限。

## Gate 2：只读预检

先生成脱敏盘点输出：

```bash
# 在 Ubuntu VM 执行
sudo ./scripts/ubuntu-inventory.sh | tee /tmp/ubuntu-inventory-sanitized.txt

# 仅在授权的 Proxmox shell 执行；要求 jq，不含任何写命令
./scripts/proxmox-inventory.sh | tee /tmp/proxmox-inventory-sanitized.txt
```

在两台 Windows VM 的 PowerShell 中分别执行 `windows-readonly-inventory.ps1`。预期只输出版本、资源、RDP/NLA、时间服务、语言和显示信息，不输出主机名、地址、用户或软件清单。脚本异常时停止并人工检查，不要改注册表或防火墙。

然后在 Ubuntu 执行部署条件预检：

```bash
sudo install -d -m 0700 /etc/remote-ops-poc
sudo install -m 0600 targets.conf.example /etc/remote-ops-poc/targets.conf
sudoedit /etc/remote-ops-poc/targets.conf
sudo ./scripts/preflight.sh /etc/remote-ops-poc/targets.conf | tee /tmp/guacamole-preflight.txt
```

预期：两台 Windows 都报告 TCP/3389 可达。时间尚未同步时允许末行显示 `RESULT: PASS WITH PENDING (1 checks)` 并继续隔离 POC；除此之外应为 `RESULT: PASS`。任何 `FAIL` 仍须按失败分支处理。若项目经理接受 ADR-0021，前一种结果只能支持 Phase 0 `CONDITIONAL PASS`，时间同步必须记录为 `WAIVED / PENDING`，不得写为 `PASS`。

失败分支：

- 缺少 Docker/Compose/curl/openssl：停止，由 IT 按公司软件源安装；脚本不自动修改系统软件源。
- 时间不同步：本轮技术状态记为 `PENDING`，不阻止隔离 POC 的 Guacamole 和 RDP 功能验证；按 ADR-0021 获批后可记为 `WAIVED（仅限 Phase 0 POC）` 并形成 `CONDITIONAL PASS`。进入 Phase 1、医院网络或生产前必须配置公司批准的可靠时间源，完成 PVE/Ubuntu/Windows 同步并重跑预检取得完整 `PASS`；不得把 Ubuntu 管理 VM 自身配置成自己的时间源。
- 8080 已占用：识别现有服务，批准后在 `.env` 选择其他本机端口；不可停止未知服务。
- Windows 3389 不可达：检查 Windows 版本、RDP、防火墙、VLAN/ACL；不可扫描网段。
- 磁盘不足：扩容或选择批准的专用存储；不得删除未知文件。

## Gate 3：生成 Secret 并部署

```bash
cp .env.example .env
chmod 0600 .env
sudo ./scripts/prepare.sh
sudo ./scripts/deploy.sh
sudo ./scripts/verify.sh
```

预期：

- `prepare.sh` 生成数据库 schema 和两个 Secret 文件，不在终端显示 Secret；
- `deploy.sh` 报告登录端点健康；
- `verify.sh` 末行是 `RESULT: PASS`；
- Guacamole 只发布在 `127.0.0.1`，MySQL 和 guacd 无主机发布端口。

失败分支：

- 镜像拉取失败：使用已校验的独立离线镜像包，按 `OFFLINE-IMAGES.md` 导入并设置 `OFFLINE_MODE=true`；不把代理密码写入 `.env`。
- MySQL 不健康：只在公司环境查看 `docker compose logs mysql`，不得回传未审查原始日志。若出现 `/docker-entrypoint-initdb.d/: Permission denied`，使用 `v0.1.1` 或更新执行包；该版本会按镜像内 MySQL 组 ID 为初始化 SQL 配置最小只读权限，不要把目录改成全局可写。
- Guacamole 不健康：本地查看 `docker compose logs guacamole guacd`；仅回传脱敏错误类别。
- Guacamole 报 `/run/secrets/mysql_password (Permission denied)`：使用 `v0.1.3` 或更新执行包；该版本只按 Guacamole 镜像实际组 ID 授予数据库密码文件组只读权限，MySQL root 密码仍保持 `0600`，不得将 Secret 改成全局可读。
- Guacamole 可读取 Secret 但 MySQL 报 `Access denied`，且 Secret 文件长度为 65 字节：使用 `v0.1.4` 或更新执行包；该版本生成无末尾换行的 64 字节十六进制 Secret，避免 MySQL Shell 读取与 Guacamole 文件读取产生不同密码。
- `HostConfig.PortBindings` 有 `127.0.0.1:8080`、但 `NetworkSettings.Ports` 为 `null`：使用 `v0.1.2` 或更新执行包重新创建 Guacamole；该版本使用独立入口 bridge 承载回环端口发布，同时保持 MySQL 和 guacd 后端网络为 `internal`。
- 非回环监听或意外发布端口：立即执行 `./scripts/rollback.sh --stop`，修复后重试。

## Gate 4：SSH 隧道与首次登录

公司工作机新开 PowerShell：

```powershell
ssh -N -L 18080:127.0.0.1:8080 company-guacamole-poc
```

浏览器打开 `http://127.0.0.1:18080/guacamole/`。

预期：显示 Guacamole 登录页。首次登录后立即修改初始化管理员密码，创建专用 POC 管理员和无管理权限普通用户。

失败分支：

- 本机 18080 被占用：选择另一个大于 1024 的本机端口，仅修改隧道左侧端口。
- 登录页不可见：先在 Ubuntu 执行 `curl -I http://127.0.0.1:8080/guacamole/`，区分服务与隧道问题。
- 默认管理员密码未修改：不得继续创建 Windows 连接。

## Gate 5：两台 Windows 和权限验证

按 `TEST-MATRIX.md` 创建连接。Windows 地址和临时账号只在公司内网录入。

预期：普通用户只能看到获授权连接，不能进入管理界面；两台 Windows 分别进入且不会串用。

失败分支：

- NLA/证书错误：核对 Windows NLA、证书信任和临时账号；不要关闭全局安全控制来绕过。
- Windows 10 Home 或 RDP Host 不可用：停止该 VM 验收，由 IT 提供合规版本。
- 键盘/中文输入异常：记录浏览器、输入法和 keyboard layout 的脱敏组合。
- 重连进入错误桌面：标记 `FAIL`，撤销该连接授权，保留脱敏时间线。

## Gate 6：D-015 文件传输

仅使用虚构纯文本文件，验证全关闭、仅上传、仅下载和双向四种组合。测试期间 Windows 不连接医院 VPN。

预期：被关闭方向无入口或明确拒绝；启用方向成功；连接之间不能看到对方目录。

失败分支：

- 被关闭方向仍可传输：立即撤销普通用户连接权限，标记高风险 `FAIL`。
- 跨目录可见：停止全部文件传输测试，撤销权限并清理测试目录。
- 无法清理：停止复用该目录，保留在公司环境内并通知负责人，不把文件带回个人电脑。

## Gate 7：脱敏取证与回传

```bash
sudo ./scripts/export-evidence.sh
```

填写 `templates/operator-result.template.md` 的副本。回传前逐行检查；只允许回传版本、PASS/FAIL、UTC 时间、连接代号、错误类别和无敏感测试文本。

禁止回传真实 IP/主机名、账号、Token、密钥、医院标识、原始容器日志、Windows 业务截图或测试文件。

## Gate 8：结束与回滚

先撤销普通用户连接授权、删除临时 Windows 账号并清理测试目录。需要停止容器时：

```bash
sudo ./scripts/rollback.sh --stop
```

只有负责人明确批准永久删除 POC 数据时才执行：

```bash
sudo env CONFIRM_REMOVE_POC_DATA=REMOVE-GUACAMOLE-POC-DATA ./scripts/rollback.sh --remove-data
```
