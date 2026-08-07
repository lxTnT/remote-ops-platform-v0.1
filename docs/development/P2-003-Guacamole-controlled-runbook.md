# P2-003 Guacamole 受控联调手册

状态：`BLOCKED`（原因：`BLOCKED_BY_P2_003F`；个人电脑本地 Fake/契约和扩展构建已通过，公司闭环执行合同正在P2-003F补齐）

本手册只适用于公司受控环境。个人电脑只执行脱敏构建和本地自动化测试，不连接公司
Ubuntu、Proxmox、Guacamole 或医院网络。P2-003F完成前，本手册第3节不能作为现场
执行入口；改用 `P2-003F-公司Ubuntu受控闭环手册.md`，其中包含功能egress、Nginx、
空库Fixture、cookie-only handoff和清理步骤。

## 1. 受控配置

配置名以最终包 `deploy/p2-003/.env.example` 为准。真实值只在公司 Ubuntu 创建，
不回传或提交完整 `.env`：

```text
GATEWAY_HANDOFF_ALLOWED_PATHS=["/guacamole/"]
GATEWAY_EXTENSION_KEY_FILE=./runtime/secrets/gateway_extension_key
GUACAMOLE_EXTENSION_JAR_HOST_PATH=/etc/remote-ops/p2-003/extensions/remote-ops-guacamole.jar
GUACAMOLE_CONNECTION_CATALOG_HOST_PATH=/etc/remote-ops/p2-003/runtime/guacamole-connection-catalog.properties
GATEWAY_TLS_CA_FILE=./runtime/certs/remote-ops-ca.crt
APP_PROXMOX_API_BASE_URL=https://<受控PVE地址>:8006/api2/json
PROXMOX_API_TOKEN_FILE=./runtime/secrets/proxmox_api_token
PROXMOX_CA_CERT_HOST_PATH=/etc/remote-ops/p2-003/certs/pve-ca.crt
```

业务 API 只使用固定 HTTPS `/v1/launches` 端点；Guacamole 扩展只使用
`https://gateway:8443/v1/extension/redeem` 和 `/v1/extension/events`。扩展 key、
Gateway CA 和 connection catalog 通过 `guac-extension-control` internal 网络和
只读 Compose Secret 注入，不写入 URL、Git、镜像或日志。不得配置任意 URL/method、
Guacamole 管理 Token、密码或医院资产代理，也不得把 P0 Guacamole Compose 项目
直接当作 P2-003 Gateway。

缺少扩展 key、CA、catalog、JAR 或固定 handoff path 时，扩展/Gateway 必须
fail-closed；不得为了验收临时写入 Token、密码或真实医院连接信息。

## 2. 本地验证（个人电脑）

```powershell
Set-Location gateway
python -m pytest -q
python -m ruff check app tests
python -m ruff format --check app tests
python -m mypy app
```

生产扩展使用 Docker Maven 执行：

```powershell
docker run --rm -v "${PWD}:/workspace" -w /workspace/gateway/guacamole-extension/production `
  maven:3.9-eclipse-temurin-17 mvn -q package
```

本地 Fake/离线结果不能写成公司 Guacamole 通过。

## 3. 公司受控联调顺序

1. 在公司工作机校验最终 ZIP 外层 SHA、内层 Manifest 和 `SOURCE-COMMIT.txt`；确认
   Ubuntu/Compose/Guacamole 版本并保存脱敏证据。
2. 创建 Secret、TLS/CA、只读 connection catalog，并把 ZIP 内扩展 JAR 复制到
   `.env` 指定的受控路径；执行 `ubuntu-deploy.sh preflight`，失败即停止。
3. 执行 `load-images`、`deploy`、`status`、`validate`，确认 Gateway 的网络集合
   恰为 `gateway-db`、`remote-ops-control`、`guac-extension-control`，Guacamole
   恰为 `guac-backend`、`operator-ingress`、`guac-extension-control`。
4. 先建立当前 P2-003 Compose 项目自己的受控测试 Fixture：飞书同步医院、`TEST` /
   `DEDICATED` / `ENABLED` 远程环境、`AVAILABLE` 实例、已改初始密码的 `OPERATOR`，
   并以管理员只读刷新建立近期 `RUNNING` 外部快照。不得假设其他 Compose 项目的
   MySQL 数据卷可复用，也不得直接写入业务表。复制
   `deploy/p2-003/p2-003e-fixture.env.example` 到受控 runtime 文件并执行：

   ```bash
   bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-precheck
   ```

   没有 `RESULT: PASS`、没有快照、状态不安全或刷新失败时不进行新租约分配。
5. 创建脱敏工作空间租约，调用 API launch，确认返回仅含平台内部引用；通过
   真实浏览器一次性入口进入 Guacamole，确认扩展从 Cookie redeem 到唯一 connection
   catalog 映射。
6. 触发一次 connect 和一次重复 connect，确认只存在一条活动 `RemoteSession`、租约
   为 `IN_USE`；触发 disconnect，确认租约进入 `DISCONNECTED` 并按 P2-001 grace 处理。
7. 在 disconnect 前执行普通释放，确认活动会话阻止完成；断开后完成释放并归还实例。
8. 注入 Gateway 超时/TLS/重启或事件发送失败，确认不创建孤立会话，原租约按规则可重试；
   重复事件不得产生第二条业务会话。
9. 使用错误扩展 key、事件 key、错误租约、错误 catalog 映射和不同租约复用 session ID，
   确认稳定拒绝且业务状态不变。

## 4. 回滚与证据

- 失败时执行 `bash deploy/p2-003/scripts/ubuntu-deploy.sh rollback`，保留命名卷和
  审计记录；恢复上一份批准包，不手工删除数据库。
- 回传内容只允许脱敏状态码、时间、版本、数量、错误类别和 SHA；禁止真实 IP、域名、
  医院名称、VPN、账号、密码、Token、密钥、验证码、CA/JAR内容和原始响应。
- 在所有公司证据完成前，P2-003 保持 `FOLLOW_UP`，不得标记 `PASS` 或 `DONE`。
