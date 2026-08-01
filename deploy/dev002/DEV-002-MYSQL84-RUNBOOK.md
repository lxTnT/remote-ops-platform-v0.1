# DEV-002：MySQL 8.4 运行时验收手册

适用范围：公司 Ubuntu 24.04、`linux/amd64` Docker 环境。本文档随 DEV-002 单一公司交付 ZIP 使用；个人电脑只做本地/离线验证，不连接公司或医院环境。

## 交付边界

包内包含 DEV-002 后端源码、当前 Alembic head、MySQL 8.4 与后端验证镜像离线物料、Ubuntu 入口、运行时约束测试、备份恢复步骤、Manifest、SHA-256 和源码 revision 绑定。包内不含真实 `.env`、密码、Token、医院信息、公司 IP 或运行证据。

默认安全边界：Compose 项目为 `remote-ops-dev002`，逻辑卷为 `dev002-mysql84-data`，数据库为 `remote_ops_dev002`；项目名和数据库名可在 `.env` 显式设置，但入口会拒绝明显复用 P1 的 `remote-ops-dev`、`mysql84-data` 或 `remote_ops`。如果旧的 DEV-002 项目仍在运行，必须为本包设置新的 `COMPOSE_PROJECT_NAME`（例如 `remote-ops-dev002-v0.3.0-r1`）后再执行，避免复用旧容器和卷。本包不连接 P1 或 Guacamole 数据库。

本地 Docker MySQL 8.4、pytest、Ruff、mypy、SQLite 迁移往返和 MySQL 方言离线编译通过；真实公司 Ubuntu MySQL 8.4 运行时仍以公司脱敏结果为准，当前不得标记为已通过。

## 解包与校验

```bash
sha256sum -c DEV-002-MySQL84-runtime-v<PACKAGE_VERSION>.zip.sha256
mkdir -p /opt/remote-ops-platform/dev002-v<PACKAGE_VERSION>
unzip -q DEV-002-MySQL84-runtime-v<PACKAGE_VERSION>.zip -d /opt/remote-ops-platform/dev002-v<PACKAGE_VERSION>
cd /opt/remote-ops-platform/dev002-v<PACKAGE_VERSION>
sha256sum -c MANIFEST-SHA256.txt
```

校验失败立即停止，不启动容器，不修改数据库。

## 创建公司环境配置

```bash
install -m 600 /dev/null .env
${EDITOR:-vi} .env
chmod 600 .env
```

至少填写以下变量，并将示例值替换为公司环境真实值；`.env` 只留在公司工作机/Ubuntu：

```dotenv
COMPOSE_PROJECT_NAME=remote-ops-dev002-v<PACKAGE_VERSION>
MYSQL_DATABASE=remote_ops_dev002
MYSQL_USER=remote_ops_dev002
MYSQL_PASSWORD=<业务库密码>
MYSQL_ROOT_PASSWORD=<根密码>
BACKEND_VALIDATOR_IMAGE=remote-ops/backend-validator:<PACKAGE_VERSION>
```

## 运行时验收

```bash
bash deploy/dev002/scripts/ubuntu-deploy.sh deploy
bash deploy/dev002/scripts/ubuntu-deploy.sh validate
bash deploy/dev002/scripts/ubuntu-deploy.sh status
```

`deploy` 执行 Ubuntu/ Docker/离线镜像前置检查、镜像 SHA 校验、镜像导入、Compose 配置检查和 MySQL 8.4 健康启动；不执行迁移或破坏性操作。

`validate` 在隔离的 `remote_ops_dev002` 数据库中执行：

1. MySQL 版本、InnoDB、utf8mb4，并实际断言 session `time_zone` 为 `+00:00`；
2. 9 张核心表实际 `ENGINE=InnoDB`、`TABLE_COLLATION=utf8mb4_*`，关键外键拒绝非法引用，且模型声明的唯一/查询索引实际存在；
3. `CURRENT_TIMESTAMP(6)` server default、实际插入时间和连接 session UTC 行为检查；
4. `upgrade → downgrade → upgrade` 及 Alembic revision 检查；
5. live MySQL 固定绑定/资源池二选一 CHECK 约束测试；
6. 两个独立 SQLAlchemy 连接/事务并发争用同一 `workspace_instance_id`，证明租约槽位只有一个成功占用者；
7. `mysqldump` 备份、空库重建、恢复和 revision 检查；
8. 后端自动化测试和运行时约束探针。

脚本会删除并重建该隔离 Compose 数据库，不得指向 P1 `remote-ops-dev`、`mysql84-data`、`remote_ops` 或 Guacamole POC 数据库。保存脱敏 stdout/stderr 和最终 `RESULT: PASS`；失败时保留具体错误，不手工改写结果。

## 回滚与未解决风险

```bash
bash deploy/dev002/scripts/ubuntu-deploy.sh status
bash deploy/dev002/scripts/ubuntu-deploy.sh down
```

`down` 默认保留 `dev002-mysql84-data` 数据卷。生产/共享环境不得直接执行本验收包的 drop/recreate 流程。真实 MySQL 8.4 的字符集、CHECK 行为、并发约束和备份恢复在取得脱敏证据前均为待验证风险；验收期间不要将医院数据或真实配置回传 Git。
