# DEV-001：Ubuntu 24.04 VM 执行手册

适用范围：公司 Proxmox 上的 Ubuntu 24.04 管理/应用 VM。本文档用于公司执行端，不适用于个人电脑本地开发，也不连接医院网络或 P0 Guacamole 数据库。

## 1. 交付边界

个人电脑只生成并审查版本化 ZIP、Manifest 和 SHA-256；公司工作机先校验 ZIP，再传输到 Ubuntu VM。真实 `.env`、数据库密码、Token、医院地址和运行证据只在公司环境创建。

本包是 Phase 1 基础工程和 MySQL 8.4 验收包，不包含 Docker 镜像、真实凭据或医院配置。网络权限不足时，Python/npm 依赖和 MySQL 8.4 镜像必须提前准备为公司批准的离线物料；不得把未下载成功报告为部署成功。

## 2. 安装 Ubuntu 基础组件

以下命令适用于 Ubuntu 24.04、`amd64`，在公司批准的外网窗口执行。先确认架构：

```bash
dpkg --print-architecture
```

安装系统基础包、Docker、Compose、Python 虚拟环境和 Proxmox Guest Agent：

```bash
sudo apt update
sudo apt install -y --no-install-recommends \
  docker.io \
  docker-compose-v2 \
  openssh-server \
  ca-certificates \
  curl \
  gnupg \
  openssl \
  unzip \
  zip \
  rsync \
  jq \
  netcat-openbsd \
  qemu-guest-agent \
  systemd-timesyncd \
  python3 \
  python3-venv \
  python3-pip \
  python3-dev \
  build-essential

sudo systemctl enable --now docker
sudo systemctl enable --now ssh
sudo systemctl enable --now qemu-guest-agent
sudo systemctl enable --now systemd-timesyncd
```

不要安装原生 `mysql-server`、MariaDB、Guacamole 或 guacd；MySQL 8.4 通过 Compose 容器运行，Guacamole 使用 P0 的独立 Compose 项目。

### 2.1 安装 Node.js 22（需要构建前端）

项目要求 Node.js `>=20.19.0`。如果公司已有批准的 Node.js 22 离线包，优先使用离线包；外网窗口可按以下方式配置 NodeSource 的签名仓库：

```bash
sudo install -d -m 0755 /usr/share/keyrings
curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key \
  | sudo gpg --dearmor --yes -o /usr/share/keyrings/nodesource.gpg
sudo chmod 0644 /usr/share/keyrings/nodesource.gpg

sudo tee /etc/apt/sources.list.d/nodesource.sources >/dev/null <<'EOF'
Types: deb
URIs: https://deb.nodesource.com/node_22.x
Suites: nodistro
Components: main
Architectures: amd64
Signed-By: /usr/share/keyrings/nodesource.gpg
EOF

sudo apt update
sudo apt install -y nodejs
node --version
npm --version
```

若无法访问外网，不要执行上述下载命令；改用已审批的 `.deb` 或 Node.js 二进制离线物料，并记录版本及 SHA-256。

### 2.2 预拉取 MySQL 8.4 镜像

当前网络可用时提前拉取并记录镜像信息；后续网络收紧时可通过受控镜像包恢复：

```bash
sudo docker pull mysql:8.4
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
sudo docker save --output /var/tmp/mysql-8.4.tar mysql:8.4
sha256sum /var/tmp/mysql-8.4.tar
```

离线恢复时：

```bash
sudo docker load --input /var/tmp/mysql-8.4.tar
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
```

不要把镜像 TAR 或真实运行数据提交 Git；交付时单独使用版本、Manifest 和 SHA-256 管理。

## 3. Ubuntu 前置条件

在 Ubuntu VM 上由执行人员确认：

```bash
cat /etc/os-release
docker --version
docker compose version
python3 --version
node --version
npm --version
sha256sum --version
```

必须具备 Ubuntu 24.04、Docker Engine/Compose、Python 3.10+、Node.js 20.19+、npm 和 `sha256sum`。若缺少依赖，先按公司批准的 Ubuntu 基线或离线物料安装，不在本手册中临时切换未知软件源。

## 4. 解包与完整性校验

假设执行包已传到 `/srv/transfer`，文件名以实际交付版本为准：

```bash
cd /srv/transfer
sha256sum -c DEV-001-Phase1-foundation-v0.1.0-r4.zip.sha256
mkdir -p /opt/remote-ops-platform/phase1
unzip -q DEV-001-Phase1-foundation-v0.1.0-r4.zip -d /opt/remote-ops-platform/phase1
cd /opt/remote-ops-platform/phase1
sha256sum -c DEV-001-Phase1-foundation-v0.1.0-r4.manifest.sha256
```

校验失败立即停止，不解包、不启动服务，并将脱敏错误信息回传。

## 5. 创建公司环境配置

```bash
cd /opt/remote-ops-platform/phase1
install -m 600 /dev/null .env
${EDITOR:-vi} .env
chmod 600 .env
```

`.env` 必须至少包含以下变量，并替换所有示例密码：

```dotenv
APP_DATABASE_URL=mysql+pymysql://remote_ops:<业务库密码>@127.0.0.1:3306/remote_ops?charset=utf8mb4
MYSQL_DATABASE=remote_ops
MYSQL_USER=remote_ops
MYSQL_PASSWORD=<业务库密码>
MYSQL_ROOT_PASSWORD=<根密码>
```

不得保留 `local-development-only` 或 `local-root-development-only`。不要把 `.env` 复制回个人电脑或提交 Git。

## 6. 准备应用依赖

在 Ubuntu 当前具备公司批准外网或已准备离线依赖物料时执行：

```bash
cd /opt/remote-ops-platform/phase1
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install --upgrade pip
backend/.venv/bin/python -m pip install -e 'backend[dev]'
npm --prefix frontend ci
```

如果网络权限不足，必须使用已审批的 Python wheelhouse、npm 缓存或离线依赖包替代上面的下载步骤，并在执行记录中写明物料版本和校验值。依赖未准备完成时不得继续报告 DEV-001-DB 通过。

## 7. 运行自动化验收

先执行前置检查：

```bash
bash deploy/dev/scripts/ubuntu-preflight.sh
```

完成 Python/npm 依赖准备后，执行 MySQL 8.4 运行时验收：

```bash
bash deploy/dev/scripts/ubuntu-validate.sh
```

脚本会验证 Compose 配置、MySQL 版本/引擎/字符集/时区、Alembic 升级→回滚→再升级、mysqldump 备份恢复和后端测试。脚本只操作 `remote-ops-dev` Compose 项目的业务开发库，不操作 P0 Guacamole MySQL 8.0。

脚本输出必须保存为脱敏执行记录，并包含最终 `RESULT: PASS` 或具体失败项。不要手工修改结果为 PASS。

## 8. 可选启动开发服务

验收通过后，如需在 Ubuntu VM 上启动 Phase 1 开发服务：

```bash
cd /opt/remote-ops-platform/phase1
docker compose --env-file .env -f deploy/dev/docker-compose.yml up -d mysql
backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

前端生产构建产物位于 `frontend/dist`。V1 正式门户的反向代理、TLS、身份认证和开机自启不属于 DEV-001，须由后续任务单明确规定后实施。

## 9. 停止与回滚

```bash
cd /opt/remote-ops-platform/phase1
docker compose --env-file .env -f deploy/dev/docker-compose.yml down
```

`down` 默认保留 `mysql84-data` 卷。删除数据库卷、恢复快照或覆盖安装前，必须由项目经理确认备份和回滚证据已保存。P0 Guacamole 使用独立 Compose 项目和数据卷，禁止在本任务中操作。
