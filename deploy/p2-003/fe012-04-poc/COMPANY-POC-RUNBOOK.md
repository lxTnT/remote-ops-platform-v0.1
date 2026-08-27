# FE012-04 公司隔离文件传输 POC 执行手册

状态：`POC ONLY / NON-DELIVERY / COMPANY_PENDING`

本手册只用于公司批准的隔离窗口，不授权部署正式 FE-012，也不改变现有 P2-003 运行环境。
只使用 IT 批准的临时 Windows RDP 测试 VM、临时低权限账号、虚构测试文件和本包生成的临时
secret/CA；禁止医院 VPN、生产工作空间、正式 JAR、真实目标或真实凭据。

## 0. 校验包和目录

在公司工作机的新目录中执行，包名、SHA 和包内容任一不匹配都立即停止：

```bash
sha256sum -c FE-012-04-POC-NON-DELIVERY-*.zip.sha256
unzip -t FE-012-04-POC-NON-DELIVERY-*.zip
unzip FE-012-04-POC-NON-DELIVERY-*.zip -d fe012-04-poc
cd fe012-04-poc
cp .env.example .env
```

不要执行正式 `deploy/p2-003/scripts/ubuntu-deploy.sh`，不要使用正式 Compose project、
JAR/catalog/volume/network，也不要从包外寻找或手工替换 JAR、cookie、storage 文件。

## 1. 准备和本机门禁

```bash
bash scripts/load-images.sh
bash scripts/prepare.sh
bash scripts/preflight.sh
bash scripts/validate.sh | tee runtime/results/local-contract.txt
```

`load-images.sh` 先校验并加载包内 digest 固定的 companion image，并确认 Compose 所需镜像和
`linux/amd64` 平台。随后 `prepare.sh` 只写包内 `runtime/`：从 IT 批准的临时 Windows RDP
测试输入读取 host/username/password，生成 catalog、随机 MySQL/redeem secret、临时 companion
CA/key、结构化 audit 文件，并预建 opaque lease 目录。transfer root 为 root-owned 0555；lease
目录为配置的 guacd UID/GID、0700。若预检发现 symlink、root escape、绝对路径、正式物料路径、
缺失离线镜像或 lease 权限不符，停止。ZIP 本身不包含这些 secret、CA、真实 input 或 catalog。

`validate.sh` 的 `LOCAL_CONTRACT_*` 只表示本机结构合同；公司 12 字段（包括 `POC_RESULT`）
默认并且在没有现场脱敏证据时全部为 `PENDING`。本机 Maven/Python/fixture PASS 不能替代
Windows/Guacamole 现场结果。

## 2. 启动和 companion handoff

```bash
bash scripts/deploy.sh
bash scripts/status.sh
```

Guacamole 使用包内 profile 构建的 `runtime/extension/remote-ops-fe012-04-poc.jar`，并通过
`REMOTE_OPS_FE01204_POC_*` 环境变量读取包内 catalog、audit、transfer root、HTTPS redeem
endpoint 和 CA。companion 只在 POC 网络监听；浏览器访问 `/v1/browser/handoff` 后取得
HttpOnly、Secure、SameSite=Strict 的一次性 cookie，随后由扩展 redeem，不需要浏览器手工改
storage 或导入 cookie。

受临时 redeem secret 保护的 companion seam：

- `GET /v1/browser/handoff`：发放一次性 synthetic ticket/session cookie；不返回目标地址或凭据。
- `POST /v1/extension/redeem`：一次性兑换 opaque lease 和 drive 参数。
- `GET/POST /v1/policy`：动态选择 `NO_FILE`、`UPLOAD_ONLY`、`DOWNLOAD_ONLY`、`BOTH`。
- `POST /v1/audit`：结构化 JSONL 审计输入，字段校验和请求/响应 64 KiB 上限。
- `POST /v1/kill-switch`：禁用新的 redeem 和活动文件流的 POC 取消 seam。

所有 secret、ticket、session 只通过 HTTPS/HttpOnly 约束传递；禁止在 HTTP、URL、日志或回传
报告中写入 secret、ticket、session、私钥、真实目标或原始文件名。

## 3. 隔离测试矩阵

使用四个策略分别启动新的 synthetic lease：

| 场景 | 上传 | 下载 | 预期 |
| --- | --- | --- | --- |
| `NO_FILE` | 关 | 关 | 两方向拒绝 |
| `UPLOAD_ONLY` | 开 | 关 | 仅上传 |
| `DOWNLOAD_ONLY` | 关 | 开 | 仅下载 |
| `BOTH` | 开 | 开 | 两方向均可 |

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

```bash
bash scripts/rollback.sh --stop
```

确认已备份脱敏结果且明确批准删除本 POC 数据后，才执行：

```bash
CONFIRM_FE012_04_REMOVE_DATA=REMOVE-FE012-04-POC-DATA bash scripts/rollback.sh --remove-data
```

脚本只操作显式 `remote-ops-fe012-04-poc` Compose 资源和包内 runtime；禁止 `docker system prune`、
宽泛 `docker network/volume rm` 或宽泛目录删除。清理结果不能证明正式 RDP、租约或文件传输已完成。
