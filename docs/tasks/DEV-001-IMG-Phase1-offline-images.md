# DEV-001-IMG：Phase 1 离线镜像包

## 状态与目标

- 状态：构建交付已完成；公司 Ubuntu 导入和运行验证待执行。
- 目标：在公司批准的独立在线 Docker 构建环境生成可供 Ubuntu 24.04 `linux/amd64` 执行端离线导入的 Phase 1 镜像包。
- 执行边界：公司 Ubuntu 只校验、`docker load` 和运行验证，不执行 `docker pull`、`docker build`、Python 或 Node.js 安装。

开始前读取 `AGENTS.md`、`docs/v0.2/README.md` 及其引用文档、项目台账、DEV-001 任务书、`deploy/dev/OFFLINE-IMAGES.md` 和 `deploy/dev/UBUNTU-24.04-RUNBOOK.md`。

## 交付范围

| 物料 | 是否单独交付 | 说明 |
|---|---|---|
| `mysql:8.4` | 是 | 保存为 `mysql-8.4.tar`，V1 业务数据库基线。 |
| `remote-ops/backend-validator:0.1.0-r4` | 是 | 使用当前仓库源码和 `backend/Dockerfile` 构建，保存为 `backend-validator-0.1.0-r4.tar`。 |
| `python:3.12-slim` | 否 | 仅为后端镜像构建基础层，随自研镜像层包含。 |
| 前端运行时镜像 | 否 | 当前 Phase 1 Compose 不包含前端运行时。 |
| Guacamole、guacd、P0 MySQL 8.0 | 否 | 属于 Phase 0 独立交付，不得混入或升级。 |

不得包含真实 `.env`、Secret、日志、运行数据或医院敏感信息；镜像 TAR、ZIP 和校验文件不得提交 Git。

## 构建环境要求

- Windows PowerShell 5.1 或更高版本、Git、Docker Engine 和 Docker CLI。
- 可访问 Docker Hub 和 PyPI；Docker daemon 能拉取和构建 `linux/amd64` 镜像。
- 建议至少 4 GiB 可用内存和 10 GiB 可用磁盘空间。
- 使用完整仓库检出；源码提交必须与待交付代码 ZIP 的 `.head.txt` 一致。
- 已跟踪文件必须无未提交改动。脚本会在联网或构建前检查并拒绝脏工作树。

首选在个人 Windows 电脑安装 Docker Desktop，启用 WSL2 后端并使用 Linux containers。该环境仅处理脱敏代码和测试数据，不连接公司内网、不存放真实凭据或医院配置。Docker Desktop 只属于构建环境，不是 Ubuntu 的交付或安装组件。

若个人电脑受策略或资源限制无法安装 Docker Desktop，改用公司批准的独立在线 Docker 构建机。不得在公司离线 Ubuntu 上 pull、build 或安装 Python/Node 来替代镜像交付。

## 构建命令

在仓库根目录执行：

```powershell
git status --short
git rev-parse HEAD
docker info
powershell -ExecutionPolicy Bypass -File .\deploy\dev\build-offline-images.ps1 -Version 0.1.0-r4
```

脚本输出 `BUNDLE`、`SHA256` 和 `SOURCE_COMMIT`。构建日志需要脱敏保存；任何步骤失败均不得标记为通过。

## 交付清单

外层传输目录：

```text
deploy/dev/offline-images/dist/
├── remote-ops-platform-phase1-images-v0.1.0-r4-linux-amd64.zip
├── IMAGE-BUNDLE-MANIFEST.md
├── IMAGE-BUNDLE-SHA256SUMS.txt
└── IMAGE-BUNDLE-SOURCE-COMMIT.txt
```

ZIP 内部：

```text
mysql-8.4.tar
backend-validator-0.1.0-r4.tar
IMAGE-BUNDLE-MANIFEST.md
IMAGE-BUNDLE-SHA256SUMS.txt
IMAGE-BUNDLE-SOURCE-COMMIT.txt
```

## 验收条件

1. 外层 ZIP SHA-256 校验通过，内层两个 TAR 的逐文件 SHA-256 校验通过。
2. 两个最终镜像均为 `linux/amd64`，标签与 Manifest 一致。
3. 自研镜像 `org.opencontainers.image.revision` 标签等于 `IMAGE-BUNDLE-SOURCE-COMMIT.txt`，并等于代码 ZIP 的 `.head.txt`。
4. Ubuntu 仅使用离线物料完成 `docker load`，不发生 pull/build 或宿主机 Python/Node 安装。
5. `ubuntu-validate.sh` 在真实 MySQL 8.4 上完成迁移升级、回滚、再升级、备份恢复和后端测试并输出真实结果。

个人 Docker 构建、镜像导出、Manifest/SHA 和平台/revision 校验已完成。Ubuntu 导入和真实 MySQL 8.4 空库迁移、回滚、备份恢复仍是未执行的验收门禁，不得伪造 PASS。
