# FE012-04 公司隔离文件传输 POC 执行手册

状态：`POC ONLY / NON-DELIVERY / COMPANY_PENDING`

本手册只用于公司批准的隔离窗口，不授权部署正式 FE-012，也不改变现有 P2-003 运行环境。
只使用 IT 批准的临时 Windows RDP 测试 VM、临时低权限账号、虚构测试文件和本包生成的临时
secret/CA；禁止医院 VPN、生产工作空间、正式 JAR、真实目标或真实凭据。

## 0. 校验包和目录

在公司工作机的新目录中执行，包名、SHA 和包内容任一不匹配都立即停止。v0.5.5-rc3 使用全新的
Compose project 和 MySQL volume 名称，不能复用任何旧 RC 或更早版本的现场目录、catalog、网络或卷：

```bash
sha256sum -c FE-012-04-POC-NON-DELIVERY-*.zip.sha256
unzip -t FE-012-04-POC-NON-DELIVERY-*.zip
unzip FE-012-04-POC-NON-DELIVERY-*.zip -d fe012-04-poc
cd fe012-04-poc
cp .env.example .env
```

不要执行正式 `deploy/p2-003/scripts/ubuntu-deploy.sh`，不要使用正式 Compose project、
JAR/catalog/volume/network，也不要从包外寻找或手工替换 JAR、cookie、storage 文件。

本轮 `guacd` 只额外使用包内 Compose 声明的 `/home/guacd` tmpfs，并同时保留 `/tmp`，两个
tmpfs 均显式声明 mode `01777`。`smoke-runtime-assembly.sh` 与候选 ZIP runtime gate
会以容器内 uid/gid `1000:1000` 对两个目录分别执行 stat、创建和删除探针；任一失败即停止。
该 HOME 是 FreeRDP NLA/CredSSP 所需的临时状态目录；它不是持久化数据盘，也不得替换为
rootfs 可写、宽泛 `/home` 挂载或包外 bind。`guacd` 的 `read_only`、`cap_drop: ALL`、
`no-new-privileges:true`、受控 `/transfer` bind 和网络隔离必须原样保留；缺失、重复、路径放宽
或加固项消失时，preflight/validate 必须 fail-closed。

## 1. 准备和本机门禁

```bash
bash scripts/load-images.sh
sudo bash scripts/prepare.sh
bash scripts/preflight.sh
```

`load-images.sh` 先校验完整镜像 TAR 的 SHA，加载四个显式版本标签，再以 Docker archive 的
portable config digest 逐一复核实际本地镜像及 `linux/amd64` 平台；Compose 使用这些已验证标签和
`pull_policy: never`，不使用 `docker load` 无法恢复的 registry RepoDigest。镜像原始 source digest
仍记录在 Manifest 中用于构建来源绑定。随后 `prepare.sh` 只写包内 `runtime/`：从 IT 批准的临时 Windows RDP
测试输入读取 host/username/password，生成 catalog、随机 MySQL/redeem/activity secret、临时 companion
CA/key（SAN 必须同时包含 `DNS:companion` 和 `IP:127.0.0.1`）、结构化 audit 文件，并预建 opaque lease 目录。transfer root 为 root-owned 0555；lease
目录及其固定 `Download` 子目录为配置的 guacd UID/GID、0750；Guacamole 仅通过 supplemental guacd group 遍历/读取，不能写入
租约目录。MySQL root secret 保持 root-owned 0600；mysql/redeem/activity 三个需要由非 root 容器读取的
file secret 固定为 root-owned、guacd-group 0440，Guacamole 只通过 supplemental guacd group 读取。
guacd、companion 和 Guacamole 的配置 UID/GID 必须是 1 到 2147483647 的非 root 数值；
任一配置值为 0 时，`prepare` 和 `preflight` 均 fail-closed，禁止通过 root 身份绕过
0750/0440 边界。MySQL 使用官方 entrypoint 的 root 初始化后降权流程，不属于这组自定义
UID/GID；其 root secret 仍保持 root-owned 0600，不能因该初始化例外降低权限。
companion-key.pem 与 guacamole-key.pem 为相同 SAN 证书对应的独立 0600 私钥副本，分别
归属 companion/guacd UID 与 Guacamole UID，并且只读挂载。若预检发现 symlink、root escape、绝对路径、
缺失离线镜像或 lease 权限不符，停止。ZIP 本身不包含这些 secret、CA、真实 input 或 catalog。

FE-012-04H 的 `prepare.sh` 会在每次生成 catalog 时固定写入且只写入一次
`connection.poc-connection.parameter.security=nla`、
`connection.poc-connection.parameter.ignore-cert=true` 与
`connection.poc-connection.parameter.port=3389`。前者不得降级；后者是 D-054
限定给本次隔离测试 VM、TEST/DEDICATED 和最小权限账号的短期证书例外。禁止手工编辑 catalog
或复制该例外到医院、预生产、生产或正式 FE012-05；`preflight.sh` 与运行时 validator
会对缺失、重复或放宽值 fail-closed。

`validate.sh` 的 `LOCAL_CONTRACT_*` 只表示本机结构合同；其中
`smoke-runtime-assembly.sh` 会读取当前 guacd 的受控 `docker inspect`，要求 `/tmp`、唯一
`/home/guacd` tmpfs 与 `/transfer` bind 恰好存在，并复核 `read_only`、`cap_drop: ALL` 和
`no-new-privileges:true`。它还把 `/transfer` 的宿主 `Source` 与本轮 `runtime/transfer`
realpath 做受限跨平台规范化后比较（Windows drive/slash/VM 前缀之外不放宽路径），期望值
仍来自独立解析的本轮 runtime 目录，不接受用 inspect 自身反推；并要求 guacd 的网络集合
恰为版本化的 `guac-backend` 与 `rdp-egress` 两项。候选 ZIP runtime gate 必须实际启动
包内 guacd、读取真实 inspect，并在 finally 中精确清理；缺失 Docker、跳过 gate、清理残留、
缺失/额外或错误网络以及其他宿主目录均 fail-closed。公司 12 字段（包括 `POC_RESULT`）
默认并且在没有现场脱敏证据时全部为 `PENDING`。本机 Maven/Python/fixture PASS 不能替代
Windows/Guacamole 现场结果。

每个 opaque lease 目录必须同时包含由 `prepare.sh` 建立的 `Download` 子目录，且与 lease
保持相同的 guacd UID/GID、0750 权限和 realpath 边界。Windows/RDPDR 的特殊下载入口先把
文件写入该目录，再由 guacd 发出 `file` 指令；`preflight.sh` 会检查该目录缺失、symlink、
类型或权限不符并 fail-closed。不得手工在 transfer root 下创建目录或把文件放到其他 lease。

## 2. 启动和 companion handoff

```bash
bash scripts/deploy.sh
bash scripts/status.sh
```

Guacamole 使用包内 profile 构建的 `runtime/extension/remote-ops-fe012-04-poc.jar`，并通过
`REMOTE_OPS_FE01204_POC_*` 环境变量读取包内 catalog、audit、transfer root、HTTPS redeem
endpoint 和 CA。companion 只在 POC 网络监听；浏览器访问 `/v1/browser/handoff` 后取得
HttpOnly、Secure、SameSite=Strict 的一次性 cookie，随后由扩展 redeem，不需要浏览器手工改
storage 或导入 cookie。宿主机受控入口固定先使用 companion 的
`https://127.0.0.1:8443/v1/browser/handoff`，再打开 Guacamole 的
`https://127.0.0.1:8184/guacamole/`；证书的 IP SAN 会让这些入口执行真实 hostname verification。Java 扩展到 companion 的内部请求
仍固定使用 `https://companion:<port>/...`，不能改成 loopback。

`companion` 与 `guacamole` 分别加入版本化的非 internal 单成员 ingress，只用于 Docker 把
8443/8184 发布到宿主 `127.0.0.1`；两张网络均关闭 masquerade 和 ICC，且不得被两个服务共享。
MySQL 与 guacd 不得加入。`validate.sh` 会在任何宿主 curl 前检查当前 Compose 的精确容器 ID、标签、网络成员和
`NetworkSettings.Ports`。不得运行包外代理、手工 `docker network connect` 或用其他 listener
代替容器原生端口发布。

v0.5.5-rc3 的 MySQL 只加入 `fe012-04-poc-db`，不发布宿主机端口；Guacamole 同时通过该隔离
db 网络访问 MySQL，并通过唯一的 `fe012-04-poc-extension-control` 网络访问 companion。
首次使用全新的 v0.5.5-rc3 volume 时，MySQL 由包内锁定的 Guacamole 1.6 schema 自动初始化，
不得执行现场手工 SQL 或 `docker network connect`。Guacamole wrapper 会把
`/run/secrets/mysql_password` 安全翻译为官方镜像识别的 `MYSQL_PASSWORD`，缺失、空值、
多行或控制字符均 fail-closed。

受临时 redeem secret 保护的 companion seam：

- `GET /v1/browser/handoff`：发放一次性 synthetic ticket/session cookie；不返回目标地址或凭据。
- `POST /v1/extension/redeem`：一次性兑换 opaque lease 和 drive 参数。
- `GET/POST /v1/policy`：动态选择 `NO_FILE`、`UPLOAD_ONLY`、`DOWNLOAD_ONLY`、`BOTH`。
- `POST /v1/audit`：结构化 JSONL 审计输入，字段校验和请求/响应 64 KiB 上限。
- `POST /v1/kill-switch`：禁用新的 redeem 和活动文件流的 POC 取消 seam。
- `POST /v1/activity`：仅同 JVM 扩展使用独立 activity secret 上报 lease 的活动传输数、RDP
  socket 数和单调序列号；请求/响应均有有限大小和超时约束。
- `GET /v1/lease/status?leaseId=<lease_id>`：operator 只能读取 companion 根据扩展上报维护的
  fresh trusted 状态，不能提交 `active:false` 代替证明。
- `POST /v1/lease/cleanup`：只接受 lease ID；companion 仅在 fresh trusted 且
  `activeTransferCount=0` 时清理，`rdpSocketCount` 可以大于零，清理不会关闭 RDP/tunnel。

`/v1/kill-switch` 的请求体必须严格为 `{"killSwitchEnabled":true|false}`：`true` 立即取消活动
文件流并阻断新流，`false` 只恢复新流准入；旧 `enabled` 字段必须返回 400。`/v1/status` 必须
同时返回互为反值的 `killSwitchEnabled` 和 `transferEnabled`。开启、观察活动流取消、验证 RDP
仍存活、关闭并验证新流恢复，均须保留 HTTPS→Java monitor→live registry 的脱敏证据。

审计故障注入仅用于专门门禁：正常传输回归后执行
`sudo bash scripts/arm-audit-fault.sh <new-ascii-generation>`。下一条 START 必须在首条协议
指令转发前逐流失败，同一 generation 不重复，未重新 arm 的下一条传输恢复，且 RDP 不断开。
该 marker 由 Guacamole 只读窄挂载读取；禁止手工改容器/JAR 或把 generation 原文写入回传。

所有 secret、ticket、session 只通过 HTTPS/HttpOnly 约束传递；禁止在 HTTP、URL、日志或回传
报告中写入 secret、ticket、session、私钥、真实目标或原始文件名。Guacamole 容器的 Tomcat
只启用内部 `8443` HTTPS connector，宿主机只将 loopback `8184` 映射到该 connector；不得
通过 HTTP `8080` 打开浏览器入口。

浏览器入口顺序固定为：先在同一浏览器访问
`https://127.0.0.1:8443/v1/browser/handoff`，再打开
`https://127.0.0.1:8184/guacamole/`。两步必须使用本包生成且经 SAN 校验的临时证书；不得
手工写入、复制或修改 cookie，也不得改用匿名 Guacamole 入口。若浏览器尚未信任该临时 CA，
按公司批准的临时 POC 流程完成证书信任后再继续，不能退回 HTTP。

Compose 启动后执行一次真实 REST 树烟测（不得跳过）：

```bash
bash scripts/validate.sh | tee runtime/results/local-contract.txt
```

该命令先执行静态装配合同和数据库运行时检查，再调用 `scripts/assert-runtime-ingress.sh` 证明
两个 loopback 端口属于本轮精确容器，最后由 `scripts/smoke-rest-tree.sh` 完成
`handoff → Guacamole token → connectionGroups/ROOT/tree?permission=READ`，要求 ROOT 中
恰好出现当前 `poc-connection`，并且不会将 token、cookie 或响应原文写入输出。烟测失败时
不得进入 Windows RDP 文件传输矩阵。

租约清理证据流程（不要伪造现场 PASS）：先从扩展成功的 `POST /v1/extension/redeem` 响应中
记录脱敏的 `leaseId`，再由 operator 使用 CA 证书检查 companion 的可信状态；只有响应同时显示
`trusted:true`、`activeTransferCount:0`、`cleanupAllowed:true` 才能调用 cleanup。示例：

```bash
lease_id='poc-lease-<16-lower-hex>'
ca='runtime/ca/companion-ca.pem'
secret="$(tr -d '\r\n' < runtime/secrets/poc_redeem_secret)"
curl --fail --proto '=https' --tlsv1.2 --cacert "$ca" \
  -H "Authorization: Bearer $secret" \
  "https://127.0.0.1:${FE012_04_POC_COMPANION_BIND_PORT}/v1/lease/status?leaseId=${lease_id}"
sudo bash scripts/cleanup-leases.sh "$lease_id"
```

保存 status 响应、cleanup 响应和脚本输出作为脱敏本机证据；不要把 activity secret、cookie、
目标地址或原始文件名写入回传。`cleanup-leases.sh` 会再次通过受信状态门禁，operator 传入
`active:false` 会被拒绝。

## 3. 隔离测试矩阵

使用四个策略分别启动新的 synthetic lease：

| 场景 | 上传 | 下载 | 预期 |
| --- | --- | --- | --- |
| `NO_FILE` | 关 | 关 | 两方向拒绝 |
| `UPLOAD_ONLY` | 开 | 关 | 仅上传 |
| `DOWNLOAD_ONLY` | 关 | 开 | 仅下载 |
| `BOTH` | 开 | 开 | 两方向均可 |

在 Windows 虚拟盘矩阵开始时，先浏览根目录和至少一个嵌套目录，确认 filesystem index 的
`body/blob/end` 原样通过、不会产生上传/下载审计或占用传输额度，且 RDP tunnel 不断开。随后
必须观察并记录 rc2 外来流向量：`audio`、`clipboard`、`audioinput` 声明后的未注册
`blob/end/ack`（可含流级 `error`）全部原样透传，不能出现 `FILE_TRANSFER_STREAM_NOT_STARTED`，
也不能关闭 RDP tunnel 或产生 transfer/audit 副作用；client/server 两个方向都要覆盖。只有扩展
自身注册的文件传输/metadata/终态流才执行方向策略、审计和 fail-closed；错误参数、错误编码和
真正解析错误仍应按门禁失败。随后再下载真实文件并确认 server `body`/`file` 的事件只记录安全
叶子名。目录对象不是文件，不能被当作失败下载或写入路径。若根目录浏览仍触发
`FILE_TRANSFER_FILENAME_INVALID`，立即停止，不得手工修改 JAR、catalog 或网络绕行。

每个方向只允许一个活动传输；第二个必须稳定拒绝。对活动上传和下载各演练一次 kill-switch：
文件流应产生方向正确的取消/失败结果并拒绝后续 blob/end，RDP tunnel 仍可用。开始审计写入
失败时，首条文件指令不得转发，但 RDP 不得关闭。准确事件必须来自 Guacamole 协议 decorator
或扩展事件；目录变化和 watcher 日志不能作为证据。

## 4. 回传与清理

```bash
bash scripts/collect-evidence.sh
cp templates/POC-12-FIELDS.template.md runtime/results/FE012-04-POC-回传报告.md
```

人工脱敏后只回传字段、版本、包名和外层 SHA。缺少现场证据保持 `PENDING`；不得静态填写
业务 `PASS`，也不得把本机 `RESULT: PASS` 改写成 `POC_RESULT=PASS`。

撤销临时授权和测试账号后：

同时从用于本次 POC 的浏览器证书区和操作系统信任存储中显式移除临时 CA，并复核其已不存在。
证书到期不等于完成移除；未取得清理证据时，清理字段保持 `PENDING`。

```bash
bash scripts/rollback.sh --stop
```

确认已备份脱敏结果且明确批准删除本 POC 数据后，才执行：

```bash
sudo env CONFIRM_FE012_04_REMOVE_DATA=REMOVE-FE012-04-POC-DATA bash scripts/rollback.sh --remove-data
```

脚本只操作显式 `remote-ops-fe012-04-poc-v0-5-5-rc3` Compose project 对应的 POC 资源（包括
`remote-ops-fe012-04-poc-v0-5-5-rc3-mysql-data` volume）和包内 runtime；禁止 `docker system prune`、
宽泛 `docker network/volume rm` 或宽泛目录删除。清理结果不能证明正式 RDP、租约或文件传输已完成。
