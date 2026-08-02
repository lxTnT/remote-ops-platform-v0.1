# P2-003 Guacamole 受控联调手册

状态：`FOLLOW_UP`（个人电脑本地 Fake/契约已通过；公司 Guacamole、Ubuntu、Proxmox 联调待执行）

本手册只适用于公司受控环境。个人电脑只执行脱敏构建和本地自动化测试，不连接公司 Ubuntu、Proxmox、Guacamole 或医院网络。

## 1. 受控配置

在公司 Ubuntu 的受控 `.env` 中配置，不回传或提交完整内容：

```text
APP_GUACAMOLE_EVENT_KEY=<受控内部事件密钥>
APP_GUACAMOLE_GATEWAY_URL=https://<受控网关地址>/v1/launches
APP_GUACAMOLE_GATEWAY_KEY=<受控网关密钥>
APP_GUACAMOLE_GATEWAY_TIMEOUT_SECONDS=5
GUACAMOLE_GATEWAY_CA_CERT_HOST_PATH=/etc/ssl/certs/ca-certificates.crt
APP_PROXMOX_API_BASE_URL=https://<受控PVE地址>:8006/api2/json
APP_PROXMOX_API_TOKEN=<只读Token>
APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS=900
```

`APP_GUACAMOLE_GATEWAY_URL` 必须是固定的 HTTPS `/v1/launches` 端点。API
只使用 `POST`，请求体仅包含已配置的 `connection_id`、租约 UUID、短期
`launch_reference` 和过期时间，并要求网关原样返回 `launch_reference`。网关
必须通过受控内部调用向 API 发送 connect/disconnect 事件，使用
`APP_GUACAMOLE_EVENT_KEY`；不得把 P0 的 Guacamole Compose 项目直接当作此
gateway。不得配置任意 URL、任意 method、Guacamole 管理 Token、密码或医院
资产代理。网关 CA 通过 `GUACAMOLE_GATEWAY_CA_CERT_HOST_PATH` 只读挂载到
容器固定路径，不能把 PEM 内容写入 `.env`、Git 或镜像。

未同时配置网关 URL 和网关密钥时，默认 provider 保持 fail-closed，启动请求
应返回 `GUACAMOLE_UNAVAILABLE`；不得为了验收临时写入 Token、密码或真实医院
连接信息。

## 2. 本地验证（个人电脑）

```powershell
Set-Location backend
python -m pytest --import-mode=importlib tests/test_guacamole_adapter.py -q
python -m pytest --import-mode=importlib tests/test_guacamole_provider.py -q
python -m ruff check app/guacamole app/api/workspaces.py app/core/config.py tests/test_guacamole_adapter.py
python -m ruff check app/guacamole app/api/workspaces.py app/core/config.py tests/test_guacamole_provider.py
python -m ruff format --check app/guacamole app/api/workspaces.py app/core/config.py tests/test_guacamole_adapter.py
python -m ruff format --check app/guacamole app/api/workspaces.py app/core/config.py tests/test_guacamole_provider.py
python -m mypy app/guacamole app/api/workspaces.py app/core/config.py
```

本地 Fake 结果不能写成公司 Guacamole 通过。

## 3. 公司受控联调顺序

1. 在公司工作机校验交付包 Manifest/SHA 与源码版本；确认 Ubuntu/Compose/Guacamole 版本并保存脱敏证据。
2. 先用已验证的 Proxmox 只读刷新建立近期 `RUNNING` 外部快照；没有快照、状态不安全或刷新失败时不进行新租约分配。
3. 创建一个脱敏工作空间环境和租约，调用 `POST /api/v1/leases/{id}/launch`，确认返回仅含平台内部引用。
4. 先用 gateway 合同验证固定 HTTPS `POST /v1/launches` 的请求/响应，再触发一次连接事件和一次重复连接事件，确认只存在一条活动 `RemoteSession`、租约为 `IN_USE`。
5. 触发断开事件，确认会话记录断开原因、租约进入 `DISCONNECTED`；先请求普通释放验证活动会话阻止完成，再在断开后完成释放并归还实例。
6. 注入 gateway 超时/不可用，确认返回 `GUACAMOLE_UNAVAILABLE`，租约仍可重试且没有 `RemoteSession`、`IN_USE` 或实例释放。
7. 使用错误事件密钥、错误租约、错误连接映射和不同租约复用 session ID，确认稳定拒绝且业务状态不变。

## 4. 回滚与证据

- 停止受控 gateway 适配后，默认 provider 保持 fail-closed；不要删除 `remote_sessions`、租约历史或审计记录。
- 回传个人电脑的内容只允许脱敏状态码、时间、版本、数量、错误类别和 SHA；禁止真实 IP、域名、医院名称、VPN、账号、密码、Token、密钥、验证码和原始响应。
- 在取得 Guacamole/Ubuntu/Proxmox 受控证据前，P2-003 保持 `FOLLOW_UP`，不得标记 `PASS` 或 `DONE`。
