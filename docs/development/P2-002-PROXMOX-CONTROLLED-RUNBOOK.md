# P2-002 Proxmox 只读状态刷新执行手册

适用环境：公司 Ubuntu 24.04 管理 VM / 受控 Proxmox 环境。个人电脑只做本地 Fake 验证和镜像构建，不连接公司 Proxmox、医院网络或真实凭据。

## 安全边界

- 只配置具备单 VM 状态读取权限的 Proxmox API Token。
- API 地址必须为 HTTPS，并由 Ubuntu 校验证书；不得关闭 TLS 校验。
- 本任务只允许管理员触发单 VM 状态刷新。代码没有 VM 启停、删除、克隆或配置写入路径。
- Token、完整 API 地址、节点名、VM 名称和现场日志不得回传个人电脑或提交 Git。
- 外部刷新失败只记录脱敏错误类别并保留最近成功快照，不把未知状态写成业务 `AVAILABLE`。

## 配置

将 `deploy/app-runtime/.env.example` 复制为公司 Ubuntu 受控目录中的 `.env`，只填写以下占位项：

```text
# Host-side CA bundle path only; do not paste PEM content.
PROXMOX_CA_CERT_HOST_PATH=/etc/ssl/certs/ca-certificates.crt
APP_PROXMOX_API_BASE_URL=https://<company-controlled-proxmox-host>:8006/api2/json
APP_PROXMOX_API_TOKEN=<company-controlled-read-only-pve-token>
APP_PROXMOX_TIMEOUT_SECONDS=5
APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS=900
```

`PROXMOX_CA_CERT_HOST_PATH` is resolved on the Ubuntu Docker host and is
mounted read-only into the API container as the fixed path
`/run/secrets/proxmox-ca-bundle.crt`. The default Ubuntu bundle is valid only
if the approved PVE CA has already been installed into it. Otherwise place a
protected CA bundle on the host and set the host path to that file. Do not
copy the CA into the delivery package, commit it, bake it into the image, or
put PEM text in `.env`. The sync-worker does not receive this mount.

The application reads the mounted path through `APP_PROXMOX_CA_CERT_FILE`,
which is set by Compose and must not be changed to a host path. When Proxmox
is configured, a missing, unreadable, or invalid CA fails closed; certificate
verification remains `CERT_REQUIRED` with hostname checking enabled. When
Proxmox is not configured, the CA mount is harmless and ordinary app-runtime
startup is not blocked.

执行：

```bash
chmod 600 .env
bash deploy/app-runtime/scripts/ubuntu-deploy.sh validate
```

不得在终端回显 `.env`、Token 或带查询参数的完整 URL。

## 容器内 CA/TLS 门禁

宿主机执行 `curl --cacert` 成功不等于 API 容器成功。宿主机和容器拥有
不同的文件系统与 CA 信任库，必须从 API 容器验证：

```bash
docker compose --env-file .env -f deploy/app-runtime/docker-compose.yml \
  exec -T api python -c 'import os,ssl; p=os.environ["APP_PROXMOX_CA_CERT_FILE"]; c=ssl.create_default_context(cafile=p); print(f"RESULT: PASS\nCA_FILE_PRESENT={os.path.isfile(p)}\nVERIFY_MODE={c.verify_mode}\nCHECK_HOSTNAME={c.check_hostname}")'
```

预期 `CA_FILE_PRESENT=True`、`VERIFY_MODE=2`（`CERT_REQUIRED`）和
`CHECK_HOSTNAME=True`。这一步只验证容器内 CA 文件可读且能构造严格校验
的 TLS context，并不验证容器到 PVE 的实际网络链路。随后执行下面的
脱敏 HTTPS `GET` 检查；命令从容器环境读取地址，不打印 URL、Token 或响应正文：

```bash
docker compose --env-file .env -f deploy/app-runtime/docker-compose.yml \
  exec -T api python -c 'import os,ssl,urllib.error,urllib.request; base=os.environ["APP_PROXMOX_API_BASE_URL"].rstrip("/"); ca=os.environ["APP_PROXMOX_CA_CERT_FILE"]; ctx=ssl.create_default_context(cafile=ca); req=urllib.request.Request(base+"/version", method="GET"); status=None;
try:
  with urllib.request.urlopen(req, context=ctx, timeout=5) as response: status=response.status
except urllib.error.HTTPError as error:
  status=error.code
except (ssl.SSLError, urllib.error.URLError, TimeoutError, OSError):
  print("TLS_RESULT: FAIL\nREASON: TLS_OR_NETWORK_ERROR"); raise SystemExit(1)
print(f"TLS_RESULT: PASS\nHTTP_STATUS: {status}")'
```

`TLS_RESULT: PASS` 且 HTTP 状态为 200、401 或 403 均表示请求已完成
TLS 校验并到达 HTTP 层；401/403 只说明本次无 Token 或权限未通过，不能
替代后续带只读 Token 的业务刷新验证。`CERTIFICATE_VERIFY_FAILED`、
`tls_error`、连接超时或 DNS/连接错误均表示该实际 TLS/网络门禁失败。
这一步与前面的 CA 文件加载检查是两个独立门禁，必须分别记录结果。

最后必须通过管理员刷新接口完成真实业务验证，并检查数据库快照字段。
只有“API 容器内 TLS 成功 + 只读 Token 访问成功 + 快照写入成功”全部满足，
P2-002 才能标记现场通过。

## 受控验证步骤

1. 由管理员选择一个已登记的 `workspace_instance`，确认 `proxmox_node` 和 `proxmox_vm_id` 与现场台账一致。
2. 通过管理员接口触发一次 `POST /api/v1/workspace-instances/<redacted-instance-id>/proxmox-refresh`。
3. 检查响应只包含状态快照和时间字段，不包含 Token、完整 API URL、医院连接信息或原始 Proxmox 响应。
4. 在 Proxmox 只读审计或 API 网关日志中确认请求方法为 GET；不得执行任何改变 VM 状态的操作。
5. 再模拟或观察一次超时/证书失败，确认：
   - 上一次成功的 `proxmox_status`、`proxmox_last_synced_at` 和健康字段仍保留；
   - `proxmox_last_error_at` 与脱敏错误类别已记录；
   - `WorkspaceInstance.status`、租约和占用槽位未被刷新流程改变。
6. 在刷新失败、`STOPPED`、`UNKNOWN`、无快照或超过 `APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS` 时尝试新租约，确认返回稳定错误码 `VM_EXTERNAL_STATUS_UNSAFE`，且不创建租约、不释放已有租约。
7. 保存脱敏结果：命令、时间、软件/包版本、状态码、错误类别和审计动作；不得保存真实地址、名称或凭据。

## 回滚

回滚前先备份数据库并停止当前应用容器，由项目经理批准后执行：

```bash
# 先按公司数据库备份流程完成备份并脱敏记录结果
# 切换到上一份已校验的应用镜像/代码包
# 由项目经理批准后显式指定迁移目标；脚本会先停止 API/sync-worker
ROLLBACK_TARGET=20260801_0007 bash deploy/app-runtime/scripts/ubuntu-deploy.sh rollback
# 使用上一版本已校验交付包的 deploy 入口重新启动应用
bash deploy/app-runtime/scripts/ubuntu-deploy.sh deploy
```

如果上一版本仍引用 P2-002 字段，不得直接回滚数据库；应先切换应用版本并确认迁移版本匹配。回滚不删除业务数据库卷。

## 当前状态

- 本地 Fake/SQLite 验证：已完成。
- MySQL 8.4 迁移/约束门禁：不要将 SQLite 结果当作 MySQL 通过。`app-runtime` 的 `validate` 只检查应用运行状态，不代表 MySQL 运行时通过；应在公司使用当前 DEV-002 验收包的 MySQL 专用入口执行：

  ```bash
  bash deploy/dev002/scripts/ubuntu-validate.sh
  ```

  需要保留脱敏的 `RESULT`、迁移 head、MySQL 版本和测试摘要；若当前交付包未包含该入口，状态保持 `PENDING`，不得以 SQLite 或 `app-runtime validate` 替代。
- 公司 Proxmox 只读 Token、网络、证书和最小权限验证：待公司执行会话完成后再关闭 FOLLOW_UP。
