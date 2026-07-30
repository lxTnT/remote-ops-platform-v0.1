# DEV-001：Ubuntu 24.04 VM 执行手册

适用范围：公司 Proxmox 上的 Ubuntu 24.04 管理/应用 VM。本文档用于公司执行端，不适用于个人电脑本地开发，也不连接医院网络或 P0 Guacamole 数据库。

## 1. 交付边界

个人电脑只生成并审查版本化 ZIP、Manifest 和 SHA-256；公司工作机先校验 ZIP，再传输到 Ubuntu VM。真实 `.env`、数据库密码、Token、医院地址和运行证据只在公司环境创建。

本包是 Phase 1 基础工程和 MySQL 8.4 验收包，不包含 Docker 镜像、真实凭据或医院配置。网络权限不足时，MySQL 8.4 和 `python:3.12-slim` 镜像必须提前准备为公司批准的离线物料；不得把未下载成功报告为部署成功。

## 2. 安装 Ubuntu 基础组件

以下命令适用于 Ubuntu 24.04、`amd64`，在公司批准的外网窗口执行。先确认架构：

```bash
dpkg --print-architecture
```

安装系统基础包、Docker、Compose 和 Proxmox Guest Agent：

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

sudo systemctl enable --now docker
sudo systemctl enable --now ssh
sudo systemctl enable --now qemu-guest-agent
sudo systemctl enable --now systemd-timesyncd
```

不要安装原生 `mysql-server`、MariaDB、Guacamole 或 guacd；MySQL 8.4 通过 Compose 容器运行，Guacamole 使用 P0 的独立 Compose 项目。

### 2.1 宿主机不安装 Python/Node

Python、Node.js、npm 以及前端/后端构建工具属于应用构建环境，不加入 Ubuntu 宿主机基线。后端验收由 `backend-validator` 容器执行；正式前端和后端镜像在后续任务中构建后离线交付。

### 2.2 预拉取 MySQL 8.4 镜像

当前网络可用时提前拉取并记录镜像信息；后续网络收紧时可通过受控镜像包恢复：

```bash
sudo docker pull mysql:8.4
sudo docker pull python:3.12-slim
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
sudo docker image inspect python:3.12-slim --format '{{.RepoTags}} {{.Id}}'
sudo docker save --output /var/tmp/phase1-runtime-images.tar mysql:8.4 python:3.12-slim
sha256sum /var/tmp/phase1-runtime-images.tar
```

离线恢复时：

```bash
sudo docker load --input /var/tmp/phase1-runtime-images.tar
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
```

不要把镜像 TAR 或真实运行数据提交 Git；交付时单独使用版本、Manifest 和 SHA-256 管理。

## 3. Ubuntu 前置条件

在 Ubuntu VM 上由执行人员确认：

```bash
cat /etc/os-release
docker --version
docker compose version
sha256sum --version
```

必须具备 Ubuntu 24.04、Docker Engine/Compose、`unzip` 和 `sha256sum`。若缺少依赖，先按公司批准的 Ubuntu 基线或离线物料安装，不在本手册中临时切换未知软件源。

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

## 6. 应用验证方式

Ubuntu 宿主机不创建 Python 虚拟环境，也不执行 `npm ci`。`ubuntu-validate.sh` 会使用 Compose 的 `backend-validator` 服务构建一次性 Python 验证镜像，并在容器内执行 Alembic 和后端测试。构建依赖由 `python:3.12-slim` 镜像提供；网络收紧时必须提前保存并校验该镜像。

## 7. 运行自动化验收

先执行前置检查：

```bash
bash deploy/dev/scripts/ubuntu-preflight.sh
```

执行 MySQL 8.4 运行时验收：

```bash
bash deploy/dev/scripts/ubuntu-validate.sh
```

脚本会验证 Compose 配置、MySQL 版本/引擎/字符集/时区、Alembic 升级→回滚→再升级、mysqldump 备份恢复和后端测试。脚本只操作 `remote-ops-dev` Compose 项目的业务开发库，不操作 P0 Guacamole MySQL 8.0。

脚本输出必须保存为脱敏执行记录，并包含最终 `RESULT: PASS` 或具体失败项。不要手工修改结果为 PASS。

## 8. 运行服务边界

DEV-001 只提供 MySQL 8.4 开发容器和一次性后端验证容器，不在 Ubuntu 宿主机直接启动 Python API 或执行 npm 构建。V1 正式前端/后端镜像、反向代理、TLS、身份认证和开机自启须由后续任务单明确规定后实施。

## 9. 停止与回滚

```bash
cd /opt/remote-ops-platform/phase1
docker compose --env-file .env -f deploy/dev/docker-compose.yml down
```

`down` 默认保留 `mysql84-data` 卷。删除数据库卷、恢复快照或覆盖安装前，必须由项目经理确认备份和回滚证据已保存。P0 Guacamole 使用独立 Compose 项目和数据卷，禁止在本任务中操作。
