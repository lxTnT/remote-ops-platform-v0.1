# P2-003D Compose/Secret/离线交付执行手册（临时实现）

状态：`READY_FOR_COMPANY_P2-003E`，本机范围已冻结并生成唯一交付候选ZIP；公司现场验收仍未完成。

## 适用环境

- 代码和镜像构建：个人电脑 Docker Desktop，目标平台固定为 `linux/amd64`。
- 执行：公司工作机传输至 Ubuntu 24.04 后离线导入。
- 真实 CA、证书、Token、账号、JAR 和医院信息：只在公司受控环境创建。

## 网络门禁

| 服务 | 允许网络 | 禁止项 |
|---|---|---|
| API | `app-db`、`remote-ops-control` | Guacamole DB、guacd、公开控制端口 |
| Gateway | `remote-ops-control` + private `gateway-db` + `guac-extension-control` | `guac-backend`、`rdp-egress`、Guacamole DB、guacd |
| sync-worker | `app-db` | Gateway、Guacamole |
| revoke-worker | `app-db`、`remote-ops-control` | Guacamole DB、guacd |
| Guacamole | `guac-backend`、`operator-ingress`、`guac-extension-control` | Gateway 数据库网、`rdp-egress` |
| guacd | `guac-backend`、`rdp-egress` | 主机端口 |

所有密钥通过 Compose secret 文件只读注入；不得使用 `env_file` 传递密钥。

网络实现说明：Gateway 通过 `remote-ops-control` 访问 API 控制面，并通过独立
internal `gateway-db` 网络访问自己的 MySQL 8.4 持久化库；该实现已由 ADR-0035
冻结，但仍需在公司运行时验证实际网络集合和 Secret 作用域，不得把它误写为加入
Guacamole 后端网络。

## 执行顺序

1. 校验总包外层 SHA、内层 Manifest 和源码绑定。
2. 创建 `.env`、Secret、TLS/CA、受控 connection catalog；从最终 ZIP 的
   `extensions/remote-ops-guacamole.jar` 复制扩展 JAR 到 `.env` 指定的受控路径，
   校验 JAR SHA 和文件权限。
   `api.crt` 的 SAN 必须包含内部 Compose DNS 名 `api`，`gateway.crt` 的 SAN
   必须包含 `gateway`；分别使用 `API_TLS_CA_FILE`/`GATEWAY_TLS_CA_FILE` 验证
   证书链和有效期。不得用关闭校验或 `--insecure` 代替。
3. 执行 `ubuntu-deploy.sh preflight`，失败时停止，不启动部分服务。
4. 执行 `load-images` 和 `deploy`；禁止 `docker compose pull`、`docker build`。
5. 执行 `status`、`validate`，保存脱敏输出。
6. 只有P2-003B生产扩展和handoff路径冻结后，才在受控配置中填写
   `GATEWAY_HANDOFF_ALLOWED_PATHS`，并重新执行全套门禁。

## 回滚

执行：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh rollback
```

该操作不删除命名卷。恢复上一个批准包后，执行其 `deploy` 和 `validate`；不手工
删除业务库、Gateway审计表、租约或会话记录。

## 证据要求

记录 Ubuntu/Docker/Compose版本、Compose项目状态、迁移退出码、网络检查结果、镜像
Manifest/SHA 和回滚结果。不得回传真实IP、域名、医院名称、Token、密码、CA内容、
JAR内容或业务数据。
