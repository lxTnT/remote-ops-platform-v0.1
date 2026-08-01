# 本地 MySQL 8.4 LTS 开发环境

- `mysql` 是 DEV-002 新建业务数据库的隔离开发服务，使用 MySQL 8.4 LTS 版本系列。
- 默认 Compose 项目为 `remote-ops-dev002`，数据库为 `remote_ops_dev002`，卷为 `dev002-mysql84-data`；不发布宿主机端口，验证器通过 Compose 网络访问 MySQL。
- 服务显式使用 InnoDB、`utf8mb4` 和 UTC，并拒绝复用 P1 的 `remote-ops-dev`、`mysql84-data` 或 `remote_ops`。
- 密码只从未跟踪的仓库根目录 `.env` 注入；项目名和数据库名可显式设置，但不能指向 P1 或 Guacamole POC。若旧的 DEV-002 Compose 项目仍在运行，应先在 `.env` 设置新的 `COMPOSE_PROJECT_NAME`，避免复用旧容器和卷。
- 本配置不连接、升级或备份 P0 Guacamole 的隔离 MySQL 8.0 实例。

## 公司 Ubuntu 统一入口

公司执行人员在总 ZIP 解包后的根目录执行：

```bash
bash deploy/dev002/scripts/ubuntu-deploy.sh help
bash deploy/dev002/scripts/ubuntu-deploy.sh deploy
```

`deploy` 会按固定顺序执行 Ubuntu 24.04 前置检查、`.env` 权限/示例密码检查、离线镜像 Manifest/SHA 校验、两个镜像 `docker load`、Compose 配置检查、MySQL 8.4 启动和健康检查。Compose 检查会在脚本内部显式展开 `validation` profile，以确认一次性后端验证镜像配置；正式命令不需要设置 `COMPOSE_PROFILES`。启动命令仍明确指定 `mysql`，不会在 `deploy` 阶段启动 `backend-validator`。它不下载或构建镜像，也不执行数据库迁移、回滚、删除或备份恢复。

需要执行真实数据库验收时，显式运行：

```bash
bash deploy/dev002/scripts/ubuntu-deploy.sh validate
```

`validate` 才调用 `ubuntu-validate.sh`，其中包含迁移往返和备份恢复等有状态操作。查看状态和停止服务：

```bash
bash deploy/dev002/scripts/ubuntu-deploy.sh status
bash deploy/dev002/scripts/ubuntu-deploy.sh down
```

`down` 默认保留 `dev002-mysql84-data` 数据卷。所有子命令失败均输出 `RESULT: FAIL` 与 `REASON`；成功输出 `RESULT: PASS`。公司 Ubuntu 不执行 `docker pull` 或 `docker build`。

运行时探针还会读取 9 张核心表的实际 InnoDB/utf8mb4 元数据，检查关键外键和索引，验证 `CURRENT_TIMESTAMP(6)` 与 session UTC 行为，并使用两个独立 SQLAlchemy 连接/事务竞争同一租约槽位；这些检查均在公司 Ubuntu 执行后才可标记为现场通过。
