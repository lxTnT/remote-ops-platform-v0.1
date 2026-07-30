# Phase 1 离线镜像包

公司 Ubuntu 不能访问镜像仓库，因此镜像包必须在独立的 Docker-enabled 构建环境生成，再通过公司工作机传输。

实施和验收范围见 `docs/tasks/DEV-001-IMG-Phase1-offline-images.md`。

## 当前镜像清单与责任边界

| 镜像 | 类型 | 用途 | 是否交付到 Ubuntu |
|---|---|---|---|
| `mysql:8.4` | 官方运行时镜像 | Phase 1 MySQL 8.4 数据库 | 是，导入 `mysql-8.4.tar` |
| `python:3.12-slim` | 官方构建基础镜像 | 构建后端验证镜像的 `FROM` 层 | 否，不单独运行或导入 |
| `remote-ops/backend-validator:<version>` | 项目自研镜像 | 在容器内执行 Alembic/Pytest 验证 | 是，导入对应 `backend-validator-<version>.tar` |

当前 `deploy/dev/docker-compose.yml` 没有前端运行时镜像；Vue 前端仍属于本地开发/验证范围。Guacamole、guacd 及其 MySQL 8.0 镜像属于 Phase 0 独立交付物，不与本 Phase 1 镜像包混用。

`python:3.12-slim` 和 Python 依赖会在在线构建环境构建 `backend-validator` 时被吸收到自研镜像层中。Ubuntu 执行端不需要访问 Docker Hub、PyPI，也不需要安装 Python。

## 构建环境要求

- Windows PowerShell 5.1 或更高版本、Git 和 Docker Engine/CLI 可用。
- 能访问 Docker Hub 和 PyPI（后端镜像构建需要安装锁定的 Python 依赖）。
- 构建平台可生成 `linux/amd64` 镜像。
- 至少预留 4 GiB 内存和 10 GiB 可用磁盘空间。
- 已检出与代码 ZIP 相同的 Git 提交，且不存在未提交的已跟踪文件改动。

首选方案是在个人 Windows 电脑安装 Docker Desktop，启用 WSL2 后端并切换到 Linux containers；只使用脱敏代码和测试数据，不连接公司内网，也不保存真实凭据或医院配置。构建显式固定为 `linux/amd64`。Docker Desktop 只是个人电脑上的构建工具，不是 Ubuntu 交付组件。

若个人电脑受策略或资源限制无法安装 Docker Desktop，应使用公司批准的独立在线 Docker 构建机；不得把构建过程改到离线 Ubuntu 上。

在仓库根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\dev\build-offline-images.ps1 -Version 0.1.0-r4
```

脚本会生成并校验：

- `mysql:8.4`
- `remote-ops/backend-validator:0.1.0-r4`

输出目录：

```text
deploy/dev/offline-images/dist/
├── remote-ops-platform-phase1-images-v0.1.0-r4-linux-amd64.zip
├── IMAGE-BUNDLE-MANIFEST.md
├── IMAGE-BUNDLE-SHA256SUMS.txt
└── IMAGE-BUNDLE-SOURCE-COMMIT.txt
```

脚本会在构建环境中完成以下动作：

1. 下载官方 `mysql:8.4`（固定为 `linux/amd64`）。
2. 下载 `python:3.12-slim` 及构建所需依赖。
3. 使用仓库中的 `backend/Dockerfile` 构建自研验证镜像，并写入 `org.opencontainers.image.revision` 源码提交标签。
4. 对两个最终运行时镜像执行 `docker save`、平台检查、源码提交标签检查和 SHA-256 校验。

镜像包必须与代码 ZIP 独立传输。不得把镜像 TAR、`.env`、Secret、日志或运行数据提交 Git。

## Ubuntu 导入

在 Ubuntu 上只校验和导入，不执行 `docker pull`：

```bash
cd /srv/transfer/phase1-images
sha256sum -c IMAGE-BUNDLE-SHA256SUMS.txt
cat IMAGE-BUNDLE-SOURCE-COMMIT.txt
unzip -q remote-ops-platform-phase1-images-v0.1.0-r4-linux-amd64.zip -d /tmp/phase1-images
cd /tmp/phase1-images
sha256sum -c IMAGE-BUNDLE-SHA256SUMS.txt
cmp IMAGE-BUNDLE-SOURCE-COMMIT.txt /srv/transfer/phase1-images/IMAGE-BUNDLE-SOURCE-COMMIT.txt
sudo docker load --input /tmp/phase1-images/mysql-8.4.tar
sudo docker load --input /tmp/phase1-images/backend-validator-0.1.0-r4.tar
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
sudo docker image inspect remote-ops/backend-validator:0.1.0-r4 --format '{{.RepoTags}} {{.Id}}'
sudo docker image inspect remote-ops/backend-validator:0.1.0-r4 --format '{{ index .Config.Labels "org.opencontainers.image.revision" }}'
```

校验失败、平台不是 `linux/amd64`、镜像标签不一致，或 revision 标签与代码 ZIP 的 `.head.txt` 不一致时立即停止。镜像导入成功后，才执行代码 ZIP 中的 `ubuntu-validate.sh`。
