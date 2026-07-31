# DEV-001-PKG：Phase 1 单一总交付包

## 状态与目标

- 状态：修复后的唯一总包已完成个人环境构建与校验；旧包已在公司 Ubuntu 完成真实 MySQL 8.4 验收（使用一次性 profile workaround），修复后精确总包仍待按默认命令复验。
- 目标：将 DEV-001 代码、离线镜像 TAR、部署说明、Manifest、SHA-256 和源码绑定组装为公司侧唯一总 ZIP。
- 依据：D-028（公司侧每阶段只接收一个总交付 ZIP）及 `docs/delivery/DELIVERY-TO-COMPANY.md`。

## 交付边界

- 公司工作机只接收一个总 ZIP，可附带一个外层 `.sha256` 文件。
- 代码 ZIP 和镜像 ZIP仅作为本机构建中间物料，不进入最终总包，也不放入最终 handoff 目录。
- 总包内直接包含代码目录、Ubuntu 执行目录、镜像 TAR、镜像 Manifest/SHA/SOURCE-COMMIT、交付说明和总包逐文件 Manifest。
- 总包内的 `deploy/dev/scripts/ubuntu-deploy.sh` 是公司侧统一部署入口，负责前置检查、`.env` 检查、镜像校验/导入、Compose 配置和 MySQL 启动。
- 镜像仅包括 `mysql:8.4` 与 `remote-ops/backend-validator:0.1.0-r4`，目标平台为 `linux/amd64`。
- 不包含独立 `python:3.12-slim`、前端运行时、Guacamole、guacd、P0 MySQL 8.0、真实 `.env` 或任何 Secret。

## 构建前置

1. 当前 Git 工作树无已跟踪改动。
2. 代码 r4 ZIP 和镜像 r4 ZIP 已分别由既有脚本生成并校验。
3. 两个中间 ZIP 的源码 HEAD、镜像 `org.opencontainers.image.revision` 和当前 Git HEAD 一致。
4. Docker Desktop 使用 WSL2/Linux containers，构建目标固定为 `linux/amd64`。

## 构建命令

在仓库根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\build-dev001-consolidated-package.ps1 -Version 0.1.0-r4
```

脚本必须拒绝脏工作树、输入 ZIP 源码提交不一致、输入 ZIP 校验失败或缺少必要镜像 TAR 的情况。

## 总包内容

```text
DEV-001-Phase1-consolidated-v0.1.0-r4.zip
├── DELIVERY-README.md
├── MANIFEST-SHA256.txt
├── SOURCE-COMMIT.txt
├── docs/delivery/DELIVERY-TO-COMPANY.md
├── code/                         # 直接展开的代码和脚本，不含代码 ZIP
├── deploy/                       # 根级 Compose、Ubuntu 手册和执行脚本
└── images/                       # mysql-8.4.tar、backend-validator TAR、镜像清单/SHA
```

公司 Ubuntu 仍只执行外层校验、解包、内层 Manifest 校验、`docker load` 和运行验收；个人 Docker 构建通过不等于 Ubuntu 验收通过。

## 当前门禁

- 个人 Docker 构建、镜像导出、平台/revision/SHA 校验：已完成。
- 单一总 ZIP 构建和校验：已完成；最终总包内无代码 ZIP或镜像 ZIP嵌套物料。
- 公司 Ubuntu 旧包离线导入、Compose 启动、真实 MySQL 8.4 空库迁移/回滚/备份恢复：执行人员报告 PASS，但 `deploy` 使用过一次性 `COMPOSE_PROFILES=validation` workaround。
- 修复后的唯一总包默认 `deploy` 命令：个人环境完成 profile 检查和打包校验，仍需公司 Ubuntu 按精确新包复验；不得沿用旧包结果冒充新包 PASS。
