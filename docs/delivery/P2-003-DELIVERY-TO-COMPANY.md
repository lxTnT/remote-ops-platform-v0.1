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

包内`API_IMAGE`和`GATEWAY_IMAGE`已经由组包器绑定本次冻结ImageTag并与Manifest校验；
公司侧不得修改这两个值，也不得执行手工`docker tag`。`preflight`会在加载镜像前再次核对
这两个引用与Manifest，不一致时立即停止。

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
Compose 的三个 ingress bridge 固定 `com.docker.network.bridge.enable_ip_masquerade=false`，
功能 egress bridge（Feishu、RDP、Proxmox）固定 `com.docker.network.bridge.enable_ip_masquerade=true`，
并统一固定 `com.docker.network.bridge.enable_icc=false`，但非 internal bridge 默认语义不能被
解释为“无外联”；现场必须检查三个入口网络和三个功能 egress 的实际 options、单服务成员，并取得
IT 批准的无外联探针或 DOCKER-USER/主机防火墙证据。P2-003F 基线的 `proxmox-egress` 仅允许 API；
FE-012 当前运行栈按 ADR-0067 允许 `revoke-worker` 作为第二个只读成员，且
Docker 成员不等于 Proxmox HTTPS 目标 allowlist。

最终 `validate` 前，在 `.env` 的 `P2_003_INGRESS_EGRESS_EVIDENCE_FILE`、
`P2_003_FEISHU_EGRESS_EVIDENCE_FILE`、`P2_003_RDP_EGRESS_EVIDENCE_FILE` 和
`P2_003_PROXMOX_EGRESS_EVIDENCE_FILE` 路径创建公司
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

`validate` 只证明运行时、网络、Secret 和 Docker 隔离；它不会创建医院、远程环境、
工作空间或用户。P2-003 使用独立的 `app-mysql` 命名卷，不能复用 `app-runtime`、
DEV-002 或 P2-002 的数据卷。

最终包应同时包含
`docs/development/P2-003F-公司Ubuntu受控闭环手册.md`。该手册是从空库执行的唯一
权威顺序，覆盖受控 Feishu/RDP/Proxmox egress 证据、当前 Nginx HTTP 浏览器入口（保留 HTTPS
迁移模板）、管理员本地安全登录、真实
Base 同步、API 创建 `TEST`/`DEDICATED`/`ENABLED` 环境与 `AVAILABLE` 实例、只读 PVE
refresh、OPERATOR 首次改密、catalog（含受控 NLA 最小测试账号）、Fixture、应用内
只读预检、短时效服务端 readiness gate、浏览器 cookie-only handoff 和清理回滚。

不得直接查询或写入业务表来代替该路径；Shell 仅编排 Compose，所有 Fixture 判断由
应用 CLI/API 完成。只有 `p2-003e-precheck` 和 `p2-003e-record-readiness` 均为
`RESULT: PASS` 后，才允许开始 P2-003E 浏览器 handoff、connect/disconnect、重连和释放矩阵。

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
