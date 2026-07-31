# DEV-002：MySQL 8.4 运行时验收手册

适用范围：公司 Ubuntu 24.04、`linux/amd64` Docker 环境。本文档随 DEV-002 单一公司交付 ZIP 使用；个人电脑只做本地/离线验证，不连接公司或医院环境。

## 交付边界

包内包含 DEV-002 后端源码、Alembic revision `20260731_0002`、MySQL 8.4 与后端验证镜像离线物料、Ubuntu 入口、运行时约束测试、备份恢复步骤、Manifest、SHA-256 和源码 revision 绑定。包内不含真实 `.env`、密码、Token、医院信息、公司 IP 或运行证据。

本地 pytest、Ruff、mypy、SQLite 迁移往返和 MySQL 方言离线编译通过；真实 MySQL 8.4 运行时仍以公司 Ubuntu 脱敏结果为准，当前不得标记为已通过。

## 解包与校验

```bash
sha256sum -c DEV-002-MySQL84-runtime-v0.2.0-r1.zip.sha256
mkdir -p /opt/remote-ops-platform/dev002
unzip -q DEV-002-MySQL84-runtime-v0.2.0-r1.zip -d /opt/remote-ops-platform/dev002
cd /opt/remote-ops-platform/dev002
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
MYSQL_DATABASE=remote_ops
MYSQL_USER=remote_ops
MYSQL_PASSWORD=<业务库密码>
MYSQL_ROOT_PASSWORD=<根密码>
BACKEND_VALIDATOR_IMAGE=remote-ops/backend-validator:0.2.0-r1
```

## 运行时验收

```bash
bash deploy/dev/scripts/ubuntu-deploy.sh deploy
bash deploy/dev/scripts/ubuntu-deploy.sh validate
bash deploy/dev/scripts/ubuntu-deploy.sh status
```

`deploy` 执行 Ubuntu/ Docker/离线镜像前置检查、镜像 SHA 校验、镜像导入、Compose 配置检查和 MySQL 8.4 健康启动；不执行迁移或破坏性操作。

`validate` 在隔离的 `remote_ops` 数据库中执行：

1. MySQL 版本、InnoDB、utf8mb4 和 UTC 会话检查；
2. `upgrade → downgrade → upgrade` 及 Alembic revision 检查；
3. live MySQL 固定绑定/资源池二选一 CHECK 约束测试；
4. `workspace_lease_slots` 同一实例唯一占用测试；
5. `mysqldump` 备份、空库重建、恢复和 revision 检查；
6. 后端自动化测试和运行时约束探针。

脚本会删除并重建该隔离 Compose 数据库，不得指向其他业务库或 Guacamole POC 数据库。保存脱敏 stdout/stderr 和最终 `RESULT: PASS`；失败时保留具体错误，不手工改写结果。

## 回滚与未解决风险

```bash
bash deploy/dev/scripts/ubuntu-deploy.sh status
bash deploy/dev/scripts/ubuntu-deploy.sh down
```

`down` 默认保留数据卷。生产/共享环境不得直接执行本验收包的 drop/recreate 流程。真实 MySQL 8.4 的字符集、CHECK 行为、并发约束和备份恢复在取得脱敏证据前均为待验证风险；验收期间不要将医院数据或真实配置回传 Git。
