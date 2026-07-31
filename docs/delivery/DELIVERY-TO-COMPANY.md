# 公司环境交付包使用说明

本文档随每个阶段的唯一总交付 ZIP 一起提供。公司工作机只需要接收这一个 ZIP；不得把代码 ZIP、镜像 ZIP 或其他压缩包拆成多个交付物传输。

## 1. 个人电脑生成

个人电脑在脱敏代码和测试数据范围内生成总交付包。总包应包含：

- 本阶段代码和执行脚本；
- 所需的离线镜像 TAR 或其他离线物料；
- 部署、校验、回滚和结果回传说明；
- 内层文件清单、版本信息和 SHA-256 校验文件。

个人电脑不连接公司或医院网络，不放入真实 `.env`、Secret、医院地址、账号、Token 或运行证据。

## 2. 拷贝到公司工作机

1. 仅拷贝唯一总 ZIP 和对应的外层 `.sha256` 文件到公司工作机受控目录。
2. 在公司工作机执行外层 ZIP SHA-256 校验；校验失败立即停止。
3. 解压到新的版本目录，不覆盖旧版本和旧执行结果。
4. 按总包内的 `MANIFEST` 再次校验全部文件。
5. 阅读总包内本阶段的 Ubuntu 执行手册，确认目标 VM、依赖、权限和回滚点。

## 3. 传输到 Ubuntu VM

1. 从公司工作机将总包解包到新的版本目录，不覆盖旧版本和旧执行结果。
2. 在 Ubuntu 上按总包 `MANIFEST-SHA256.txt` 再次校验全部文件。
3. 进入总包根目录直接执行 `bash deploy/dev002/scripts/ubuntu-deploy.sh deploy`，不设置 `COMPOSE_PROFILES`；入口会在配置检查时显式展开 `validation` profile，但启动目标仍只有 MySQL。
4. 需要执行迁移、回滚、备份恢复时，再显式执行 `bash deploy/dev002/scripts/ubuntu-deploy.sh validate`。
5. 查看状态或停止服务使用 `status`/`down`；`down` 默认保留数据卷。
6. 将脱敏的命令结果、版本、状态和失败信息保存到公司执行结果目录。

DEV-002 的默认 Compose 项目、卷和数据库分别为 `remote-ops-dev002`、`dev002-mysql84-data` 和 `remote_ops_dev002`。入口脚本拒绝显式复用 P1 的 `remote-ops-dev`、`mysql84-data` 或 `remote_ops`，也不得连接 Guacamole POC 数据库。

## 4. 交付门禁

- 个人构建通过不等于公司 Ubuntu 验收通过。
- 未在 Ubuntu 执行的项目必须标记为“待验证”。
- 真实凭据和医院环境数据只在公司环境创建和保存，不回传个人电脑或 Git。
- 总 ZIP、外层校验值、版本和源码提交必须一一绑定。
- 统一入口禁止 `docker pull`、`docker build`，且不会自动执行破坏性数据库操作。
