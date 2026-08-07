# P2-003 公司交付与执行说明

状态：`随冻结包发布；版本、源码提交和外层SHA以包根级文件为准`

本文只说明把**一个最终 ZIP**从个人开发电脑传到公司工作机，再在公司 Ubuntu
24.04 VM 上执行的方式。真实密码、Token、CA、证书、连接目录和医院信息只在公司
受控环境创建，不写入 ZIP、Git 或回传日志。

## 1. 个人电脑侧冻结与生成

1. 先完成 P2-003A～D 的代码、测试、Compose、生产扩展、脚本和文档审查。
2. 由项目经理冻结主线提交；冻结后不得再修改会进入包的文件。
3. 在同一冻结提交构建 `linux/amd64` 镜像 TAR、生产扩展 JAR 和最终 ZIP。
4. 只传输以下两个文件：

   ```text
   P2-003-remote-ops-v<版本>.zip
   P2-003-remote-ops-v<版本>.zip.sha256
   ```

ZIP 内已经包含镜像 TAR、Manifest、内层 SHA、`SOURCE-COMMIT.txt`、部署脚本、回滚
说明、扩展 JAR 和本手册；不得再单独传输第二个镜像 ZIP。

## 2. 公司工作机传输与校验

把两个文件复制到公司工作机的受控传输目录，例如 `/srv/transfer/p2-003/`。在公司
工作机执行：

```bash
cd /srv/transfer/p2-003
sha256sum -c P2-003-remote-ops-v<版本>.zip.sha256
unzip -q P2-003-remote-ops-v<版本>.zip -d /opt/remote-ops-platform/p2-003-v<版本>
cd /opt/remote-ops-platform/p2-003-v<版本>
```

校验失败时停止，不解压、不部署；保留原包供项目经理审查。

## 3. 创建公司侧受控输入

复制 `.env.example` 为 `.env`，然后只在公司主机填写路径和非敏感标识。按照包内
`deploy/p2-003/README.md` 创建下列文件：

- API/Gateway/数据库方向 Secret；
- Gateway 扩展专用 Secret（`GATEWAY_EXTENSION_KEY_FILE`）；
- API/Gateway TLS 证书和 CA；
- PVE CA 和 Token；
- Feishu Base 标识及同步 Secret（如启用）；
- `GUACAMOLE_CONNECTION_CATALOG_HOST_PATH` 指向的只读连接目录；
- `/etc/remote-ops/p2-003/extensions/remote-ops-guacamole.jar`。

从 ZIP 的 `extensions/remote-ops-guacamole.jar` 复制扩展 JAR 到上述受控路径，并用
包内提供的 SHA 记录回填 `GUACAMOLE_EXTENSION_JAR_SHA256`。连接目录只允许填写
受控的 connection ID 和必要连接参数；不得把密码、医院名称、IP 或 Token 写入
Git 或回传材料。

所有 Secret/私钥/连接目录文件权限至少限制为 `600` 或公司批准的 `640`。扩展控制
网络只连接 Gateway 与 Guacamole；Gateway 不得连接 `operator-ingress`、`guac-backend`
或 `rdp-egress`。API、Gateway 和 Guacamole 各自使用只连接自身的专用 ingress 网络；网络为
非 internal 仅用于让 Docker 创建回环宿主端口，实际发布地址仍必须是 `127.0.0.1`。
Compose 同时固定 `com.docker.network.bridge.enable_ip_masquerade=false` 和
`com.docker.network.bridge.enable_icc=false`，但非 internal bridge 默认语义不能被
解释为“无外联”；现场必须检查三个入口网络的实际 options、单服务成员，并取得 IT 批准的无外联探针
或 DOCKER-USER/主机防火墙证据。

最终 `validate` 前，在 `.env` 的 `P2_003_INGRESS_EGRESS_EVIDENCE_FILE` 路径创建公司
受控、脱敏的门禁文件（不进 ZIP/Git）：

```text
RESULT: PASS
METHOD: IT_APPROVED_FIREWALL
```

若采用批准的探针，`METHOD` 使用 `IT_APPROVED_PROBE`。文件缺失或方法不在白名单内时，
`ubuntu-validate.sh` 会失败。

## 4. Ubuntu 执行顺序

在包根目录执行，脚本不会在线拉取镜像或在 Ubuntu 构建镜像：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
bash deploy/p2-003/scripts/ubuntu-deploy.sh load-images
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate
```

每一步都必须看到 `RESULT: PASS`。`validate` 还必须证明 API 8443→8010、Gateway
8443→8090、Guacamole 8080→8180 的实际 Docker HostConfig/NetworkSettings 绑定、
`docker compose port` 和 `ss` 回环监听，带 CA 的 API/Gateway 服务名 HTTPS `/health`
请求，以及三个入口 bridge 的 options/成员；仅有容器内部健康不能通过。无外联证据仍由公司 IT 门禁单独确认，不能由
静态 Compose 检查替代。
任一步失败，停止并回传脱敏的 `RESULT`、错误
分类、包版本和源码提交；不得自行修改 Compose、镜像或脚本来绕过门禁。

## 5. P2-003E：建立并验证受控测试 Fixture

`validate` 仅证明运行时、网络、Secret 和 Docker 隔离；它**不**创建医院、远程环境、
工作空间或用户。P2-003 使用自己的 `app-mysql` 命名卷，因此不能假定旧的
`app-runtime`、DEV-002 或 P2-002 Compose 项目中的数据会自动存在于此处。

在进入浏览器闭环前，按以下顺序建立一次性、可清理的受控测试 Fixture：

1. 确认本项目 `sync-worker` 已成功把飞书医院主数据同步至当前 P2-003 `app-mysql`。
   它启动时和按周期执行同步；若需再次触发，只能按公司批准流程重建/重启
   `sync-worker`，不得把真实凭据暴露到 API 容器或日志。仅回传下列脱敏计数：

   ```bash
   docker compose --project-name remote-ops-p2-003 --project-directory deploy/p2-003 \
     --env-file deploy/p2-003/.env -f deploy/p2-003/docker-compose.yml exec -T app-mysql \
     sh -ec 'mysql -N -B -uroot -p"$(cat /run/secrets/app_db_root_password)" "$1" -e \
     "SELECT COUNT(*) FROM hospitals; SELECT COUNT(*) FROM sync_runs;"' \
     sh "$(awk -F= '$1==\"APP_MYSQL_DATABASE\"{print $2;exit}' deploy/p2-003/.env)"
   ```

   输出为 `0` 时停止；应先排查同步配置/权限/来源，不得直接插入 `hospitals` 或从
   其他 MySQL 卷复制行。

2. 由管理员通过平台 HTTPS API 或受控管理员界面选定一个**已同步的脱敏测试医院**，
   创建一条 `environment_type=TEST`、`workspace_policy=DEDICATED`、
   `status=ENABLED` 的远程环境。医院主数据仍只读来自飞书。
3. 由管理员为上述环境创建一条 `status=AVAILABLE` 的工作空间实例，填写已批准的
   PVE 节点、VMID、受控 VM 地址和 opaque Guacamole connection ID。不得把这些值
   回传开发电脑。
4. 使用管理员 API 对该实例执行只读 Proxmox refresh，直到返回最近的 `RUNNING`
   快照；失败或快照超龄时停止，不申请租约。
5. 管理员创建一个受控的 `OPERATOR` 本地账号，并让该账号完成首次改密；这避免把
   管理员账号用于浏览器闭环。
6. 将包内 `deploy/p2-003/p2-003e-fixture.env.example` 复制为：

   ```bash
   install -d -m 700 deploy/p2-003/runtime
   install -m 600 deploy/p2-003/p2-003e-fixture.env.example \
     deploy/p2-003/runtime/p2-003e-fixture.env
   ```

   填入七个 opaque 对象/技术标识和操作员用户名；不要填写名称、地址、密码、Token、
   CA 或目录参数。确认 `.env` 的 `P2_003E_FIXTURE_FILE` 指向该文件。
7. 在公司主机的受控 catalog 中补全同一 connection ID 的 protocol 和至少一个必要
   参数。目录变化后，确认没有活动会话，再通过本项目 Compose 重建 Guacamole 服务。
8. 执行只读门禁：

   ```bash
   bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-precheck
   ```

   它只输出 PASS/FAIL 标签和快照年龄；不输出 Fixture 值、连接目录或 Secret。只有
   `RESULT: PASS` 才能进入 P2-003E 浏览器 handoff、connect/disconnect、重连和释放矩阵。

若任何检查失败，依照包内 `docs/tasks/P2-003E-公司Ubuntu真实Guacamole闭环验收.md`
的“现场 Fixture 失败处理”修复相应**受控输入**，然后重新预检。不得绕过预检、直接改
业务表或改变 Compose 网络/端口。

## 6. 现场证据与回滚

只回传脱敏结果：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh status > runtime/results/status.txt
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate > runtime/results/validate.txt
docker compose ps --format json > runtime/results/compose-ps-redacted.json
```

日志中不得出现真实 URL、IP、医院、账号、密码、Token、手机号、验证码或证书内容。
真实浏览器兑换、connect/disconnect、重复事件、断线重连和释放闭环按 P2-003E 手册
逐项执行；没有公司证据时，P2-003 保持 `FOLLOW_UP`。

回滚只停止并移除当前项目容器和网络，保留命名卷：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh rollback
```

恢复前一份已批准包后重新执行 `preflight` 和 `deploy`。不得删除数据库卷或覆盖上一
个已验证版本的目录。
