# DEV-001：Ubuntu 24.04 VM 执行手册

适用范围：公司 Proxmox 上的 Ubuntu 24.04 管理/应用 VM。本文档用于公司执行端，不适用于个人电脑本地开发，也不连接医院网络或 P0 Guacamole 数据库。

## 1. 交付边界

个人电脑只生成并审查版本化 ZIP、Manifest 和 SHA-256；公司工作机先校验 ZIP，再传输到 Ubuntu VM。真实 `.env`、数据库密码、Token、医院地址和运行证据只在公司环境创建。

本包是 Phase 1 基础工程和 MySQL 8.4 验收包，不包含 Docker 镜像、真实凭据或医院配置。公司 Ubuntu 不执行镜像下载；`mysql:8.4` 和 `remote-ops/backend-validator:0.1.0-r4` 必须由独立 Docker 构建环境制作离线镜像包后传入。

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

### 2.2 导入 Phase 1 离线镜像包

不要在 Ubuntu 执行 `docker pull`。先由 `DEV-001-IMG` 在有 Docker 和外网的独立构建环境制作镜像包，再通过公司工作机传输到 Ubuntu。导入命令以实际镜像包中的 `IMAGE-BUNDLE-MANIFEST.md` 和 `IMAGE-BUNDLE-SHA256SUMS.txt` 为准，基本流程如下：

```bash
cd /srv/transfer/phase1-images
sha256sum -c IMAGE-BUNDLE-SHA256SUMS.txt
cat IMAGE-BUNDLE-SOURCE-COMMIT.txt
unzip -q remote-ops-platform-phase1-images-v<版本>-linux-amd64.zip -d /tmp/phase1-images
cd /tmp/phase1-images
sha256sum -c IMAGE-BUNDLE-SHA256SUMS.txt
cmp IMAGE-BUNDLE-SOURCE-COMMIT.txt /srv/transfer/phase1-images/IMAGE-BUNDLE-SOURCE-COMMIT.txt
sudo docker load --input /tmp/phase1-images/mysql-8.4.tar
sudo docker load --input /tmp/phase1-images/backend-validator-0.1.0-r4.tar
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
sudo docker image inspect remote-ops/backend-validator:0.1.0-r4 --format '{{.RepoTags}} {{.Id}}'
sudo docker image inspect remote-ops/backend-validator:0.1.0-r4 --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}'
```

SHA 校验失败、镜像标签或平台不符合 Manifest，或 revision 标签与代码包 `.head.txt` 不一致时立即停止。镜像 TAR 不提交 Git，也不与代码 ZIP 混合交付。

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
BACKEND_VALIDATOR_IMAGE=remote-ops/backend-validator:0.1.0-r4
```

不得保留 `local-development-only` 或 `local-root-development-only`。不要把 `.env` 复制回个人电脑或提交 Git。

## 6. 应用验证方式

Ubuntu 宿主机不创建 Python 虚拟环境，也不执行 `npm ci`。`ubuntu-validate.sh` 会使用已导入的 `backend-validator` 镜像，在容器内执行 Alembic 和后端测试。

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
