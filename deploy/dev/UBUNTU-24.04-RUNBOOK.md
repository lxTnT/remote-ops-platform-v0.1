# DEV-001：Ubuntu 24.04 VM 执行手册

适用范围：公司 Proxmox 上的 Ubuntu 24.04 管理/应用 VM。本文档用于公司执行端，不适用于个人电脑本地开发，也不连接医院网络或 P0 Guacamole 数据库。

## 1. 交付边界

个人电脑只生成并审查版本化 ZIP、Manifest 和 SHA-256；公司工作机先校验 ZIP，再传输到 Ubuntu VM。真实 `.env`、数据库密码、Token、医院地址和运行证据只在公司环境创建。

本包是 Phase 1 基础工程和 MySQL 8.4 验收包，不包含 Docker 镜像、真实凭据或医院配置。网络权限不足时，Python/npm 依赖和 MySQL 8.4 镜像必须提前准备为公司批准的离线物料；不得把未下载成功报告为部署成功。

## 2. Ubuntu 前置条件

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

## 3. 解包与完整性校验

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

## 4. 创建公司环境配置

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

## 5. 准备应用依赖

在 Ubuntu 当前具备公司批准外网或已准备离线依赖物料时执行：

```bash
cd /opt/remote-ops-platform/phase1
python3 -m venv backend/.venv
backend/.venv/bin/python -m pip install --upgrade pip
backend/.venv/bin/python -m pip install -e 'backend[dev]'
npm --prefix frontend ci
```

如果网络权限不足，必须使用已审批的 Python wheelhouse、npm 缓存或离线依赖包替代上面的下载步骤，并在执行记录中写明物料版本和校验值。依赖未准备完成时不得继续报告 DEV-001-DB 通过。

## 6. 运行自动化验收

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

## 7. 可选启动开发服务

验收通过后，如需在 Ubuntu VM 上启动 Phase 1 开发服务：

```bash
cd /opt/remote-ops-platform/phase1
docker compose --env-file .env -f deploy/dev/docker-compose.yml up -d mysql
backend/.venv/bin/uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
```

前端生产构建产物位于 `frontend/dist`。V1 正式门户的反向代理、TLS、身份认证和开机自启不属于 DEV-001，须由后续任务单明确规定后实施。

## 8. 停止与回滚

```bash
cd /opt/remote-ops-platform/phase1
docker compose --env-file .env -f deploy/dev/docker-compose.yml down
```

`down` 默认保留 `mysql84-data` 卷。删除数据库卷、恢复快照或覆盖安装前，必须由项目经理确认备份和回滚证据已保存。P0 Guacamole 使用独立 Compose 项目和数据卷，禁止在本任务中操作。
