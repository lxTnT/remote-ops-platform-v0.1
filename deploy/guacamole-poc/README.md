# Apache Guacamole Windows POC 离线执行包

适用场景：代码和材料在个人电脑编写，真实部署与验收由公司内网 Windows 工作机上的操作员执行。公司工作机无需安装 Codex。

个人电脑与公司工作机之间按 D-018 使用版本化 ZIP 和 SHA-256 校验。先阅读 `PACKAGE-TRANSFER.md`，公司内网执行时以 `COMPANY-RUNBOOK.md` 为准。

## 安全边界

- Proxmox、Ubuntu SSH、Guacamole 和 Windows RDP 不得暴露公网。
- Git 中只保存模板；`.env`、`runtime/`、`evidence/` 和真实目标文件均已忽略。
- 真实凭据只在公司网络录入。建议使用临时低权限 Windows POC 账号和 Proxmox `PVEAuditor` Token。
- 本 POC 不连接医院 VPN，不向医院资产传输文件。
- Guacamole 只绑定 Ubuntu 的 `127.0.0.1`，公司工作机通过 SSH 隧道访问。
- Proxmox 物理机是虚拟化宿主机；Ubuntu 24.04 是 Proxmox 上的管理 VM；Windows 10 是工作空间 VM。
- Ubuntu 管理 VM 组件只从公司批准的 Ubuntu 软件仓库安装。
- 默认通过 `sudo` 执行 Docker 操作，不要求把普通账号加入等同 root 权限的 `docker` 组。

## 文件清单

- `docker-compose.yml`：Guacamole、guacd、MySQL 8.0 最小部署。
- `build-package.ps1`：使用固定白名单生成版本化 ZIP、Manifest 和 SHA-256。
- `build-offline-image-bundle.ps1`：固定镜像摘要和 `linux/amd64` 平台，生成独立离线镜像包。
- `PACKAGE-TRANSFER.md`：公司 Windows 工作机的完整性校验说明。
- `OFFLINE-IMAGES.md`：独立离线镜像包的校验、导入和离线模式说明。
- `COMPANY-RUNBOOK.md`：逐步命令、预期结果和失败分支。
- `.env.example`：无秘密配置模板。
- `targets.conf.example`：两台 Windows 目标模板，仅供 Ubuntu 本机生成 root-only 文件。
- `scripts/*-inventory.*`：Ubuntu、Proxmox 和 Windows 的脱敏只读盘点。
- `scripts/preflight.sh`：部署前只读检查。
- `scripts/prepare.sh`：生成官方数据库初始化 SQL。
- `scripts/deploy.sh`：拉取镜像并部署。
- `scripts/verify.sh`：验证服务和端口暴露。
- `scripts/export-evidence.sh`：生成脱敏技术证据。
- `scripts/rollback.sh`：显式回滚；默认仅显示说明。
- `scripts/import-offline-images.sh`：在 Ubuntu 校验逐镜像 SHA-256、导入并核验平台。
- `TEST-MATRIX.md`：浏览器 RDP、权限和文件传输人工验收矩阵。
- `templates/operator-result.template.md`：脱敏回传模板。

## 公司工作机执行流程

### 1. 获取材料并核对

按 `PACKAGE-TRANSFER.md` 从批准渠道获取并校验版本化 ZIP。不得把任何公司地址或密码反向提交到 Git。

在 Ubuntu 24.04 管理 VM 上选择公司批准的安装目录，例如 `/opt/guacamole-poc`，复制本目录内容。管理 VM 安装基线为 `docker.io`、`docker-compose-v2`、`openssh-server`、`ca-certificates`、`curl`、`openssl`、`unzip`、`zip`、`rsync`、`jq`、`netcat-openbsd`、`qemu-guest-agent` 和 `systemd-timesyncd`；Guacamole、guacd、MySQL 不在管理 VM 直接安装，通过离线镜像运行。

当前 MySQL 8.0 容器只作为 Guacamole POC 的内部认证和连接配置数据库，不代表 V1 业务数据库版本决策。V1 将另行验证 MySQL 8.4 LTS。

ZIP 在 Windows 上生成，不保留 Unix 可执行位；复制到 Ubuntu 后先执行 `chmod 0750 scripts/*.sh`。

### 2. 只读预检

在 Ubuntu 控制台创建目标文件：

```bash
sudo install -d -m 0700 /etc/remote-ops-poc
sudo install -m 0600 targets.conf.example /etc/remote-ops-poc/targets.conf
sudoedit /etc/remote-ops-poc/targets.conf
sudo ./scripts/preflight.sh /etc/remote-ops-poc/targets.conf
```

只有全部检查为 `PASS` 才进入部署。预检不修改 Windows、Proxmox 或网络配置。

### 3. 创建本地配置

```bash
cp .env.example .env
chmod 0600 .env
```

`.env` 不含密码。`prepare.sh` 会把两个不同的随机数据库密码写入被 Git 忽略的 `runtime/secrets/`，文件权限为 `0600`。不要在终端录屏、工单或聊天中复制这些值。

若公司 Ubuntu 不能访问 Docker Hub，先按 `OFFLINE-IMAGES.md` 导入独立镜像包，并将 `.env` 的 `OFFLINE_MODE` 改为 `true`。

### 4. 准备与部署

```bash
sudo ./scripts/prepare.sh
sudo ./scripts/deploy.sh
sudo ./scripts/verify.sh
```

部署会访问官方容器仓库。若公司网络要求镜像代理，由 IT 在 Docker daemon 层配置，不在仓库中写入代理凭据。

首次登录使用 Guacamole 初始化账号。必须立即修改默认管理员密码，然后创建：

- 一个专用 POC 管理员；
- 一个无管理权限的普通测试用户；
- `TEST-MATRIX.md` 中的连接配置。

连接配置中的 Windows 地址、账号、密码仅在公司网络的 Guacamole 管理界面录入。

### 5. 从公司工作机访问

在公司工作机 PowerShell 启动隧道，其中 SSH 目标使用公司配置的别名：

```powershell
ssh -N -L 18080:127.0.0.1:8080 company-guacamole-poc
```

浏览器打开 `http://127.0.0.1:18080/guacamole/`。不要为方便测试修改 Compose 的回环绑定。

### 6. 验收与取证

按 `TEST-MATRIX.md` 完成两台 Windows 的人工验收。测试文件必须是虚构内容，且测试期间不连接医院 VPN。

```bash
sudo ./scripts/export-evidence.sh
```

将 `evidence/technical-evidence.txt` 人工复核后带回开发环境。人工矩阵只记录连接代号、PASS/FAIL、UTC 时间和脱敏说明。

### 7. 回滚

先查看说明，不执行变更：

```bash
sudo ./scripts/rollback.sh
```

停止并移除容器但保留 MySQL 数据卷：

```bash
sudo ./scripts/rollback.sh --stop
```

删除数据卷是不可逆操作，只能在验收证据已导出且负责人批准后执行：

```bash
sudo env CONFIRM_REMOVE_POC_DATA=REMOVE-GUACAMOLE-POC-DATA ./scripts/rollback.sh --remove-data
```

移除 POC 前应先撤销临时账号和普通用户的连接授权，并清理 `runtime/transfer/` 中的测试目录。

## 验收限制

离线编写只能验证文件结构、配置语法和安全默认值。两台 Windows RDP、中文输入、剪贴板、会话保持、普通用户权限及文件传输方向开关必须由公司内网操作员实际执行后才能判定通过。
