# P2-003D Compose/Secret/离线交付执行手册（冻结前）

## 2026-10-08适用说明

FE-014须用固定源码标准canonical及对应JAR/Manifest/镜像；不可将旧JSON运行目录混配root wrapper。新功能SERVICE唯一0024，A0精确兼容0023/0024；普通升级/重启不自动enable，不全栈重建原数据库。本文下方旧阶段流程保持各自原来源。

参见[FE-014运行说明](FE-014-root持久化控制说明.md)与[受控验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)。

状态：`IN_PROGRESS`，公司现场曾暴露缺陷；旧候选ZIP和现场临时修改均作废。ADR-0038
修复设计已接受，本机审查和回归已通过；公司 Ubuntu `preflight`/`validate`、IT无外联
证据和P2-003E仍是现场门禁，未取得证据前不得关闭任务。

## 适用环境

- 代码和镜像构建：个人电脑 Docker Desktop，目标平台固定为 `linux/amd64`。
- 执行：公司工作机传输至 Ubuntu 24.04 后离线导入。
- 真实 CA、证书、Token、账号、JAR 和医院信息：只在公司受控环境创建。

## 网络门禁

| 服务 | 允许网络 | 禁止项 |
|---|---|---|
| API | `app-db`、`remote-ops-control` + 仅连接 API 的 `api-ingress` + P2-003F 基线的 `proxmox-egress` | Guacamole DB、guacd、公开控制端口、Feishu/RDP egress、其他服务加入 `api-ingress` 或 `proxmox-egress` |
| Gateway | `remote-ops-control` + private `gateway-db` + `guac-extension-control` + 仅连接 Gateway 的 `gateway-ingress` | `guac-backend`、`rdp-egress`、`operator-ingress`、Guacamole DB、guacd |
| sync-worker | `app-db`、仅 sync-worker 的 `feishu-egress` | Gateway、Guacamole、PVE/RDP egress |
| revoke-worker | `app-db`、`remote-ops-control`（FE-012 扩展的 PVE 出口见 ADR-0067） | Guacamole DB、guacd；未经 ADR-0067 不得加入 `proxmox-egress` |
| Guacamole | `guac-backend`、`operator-ingress`、`guac-extension-control` | Gateway 数据库网、`rdp-egress` |
| guacd | `guac-backend`、`rdp-egress` | 主机端口 |

所有密钥通过 Compose secret 文件只读注入；不得使用 `env_file` 传递密钥。

本表是 P2-003D 基线。FE-012-15 仅在其批准的运行栈中把 `revoke-worker` 扩展到
`proxmox-egress`，并不放宽其他服务的网络边界；以 ADR-0067 为准。

网络实现说明：API/Gateway/Guacamole 的专用 ingress 网络必须是非 internal，但只允许对应服务
加入；宿主机端口仍仅绑定 `127.0.0.1`。这是为了让 Docker 引擎实际创建端口发布，
不等于向公司网络或 Guacamole 网络开放控制面。非 internal bridge 默认可能启用 NAT
并允许容器外联，因此 Compose 固定 `com.docker.network.bridge.enable_ip_masquerade=false`
和 `com.docker.network.bridge.enable_icc=false`；这不是主机防火墙替代品，也不能单凭
回环绑定宣称无外联。Gateway 通过 `remote-ops-control` 访问 API 控制面，并通过独立
internal `gateway-db` 网络访问自己的 MySQL 8.4 持久化库；该实现已由 ADR-0035
冻结，但仍需在公司运行时验证实际网络集合和 Secret 作用域，不得把它误写为加入
Guacamole 后端网络。

入口/功能 egress 现场门禁：`validate` 检查实际 bridge options 和成员（`api-ingress` 仅 API、
`gateway-ingress` 仅 Gateway、`operator-ingress` 仅 Guacamole）；此外必须保存 IT 批准的无外联探针结果或
DOCKER-USER/主机防火墙规则证据。`proxmox-egress` 仅 API，必须使用非 internal bridge、
开启 masquerade、关闭 ICC，并额外取得 Proxmox HTTPS 目标的 IT/主机防火墙批准证据；
Docker 网络成员不等于目标 allowlist。没有该证据时风险 R-030 保持 OPEN，P2-003D 不得
标记为现场通过。

可脱敏记录的检查命令示例（网络名从 `docker network ls` 实际结果取得，不要手填真实
地址）：

```bash
for key in api-ingress gateway-ingress operator-ingress feishu-egress rdp-egress proxmox-egress; do
  name="$(docker network ls --filter "label=com.docker.compose.project=${COMPOSE_PROJECT_NAME}" --filter "label=com.docker.compose.network=${key}" --format '{{.Name}}' | sed '/^[[:space:]]*$/d' | sort | head -n1)"
  docker network inspect "$name" \
    --format "${key} options={{json .Options}} members={{json .Containers}}"
done
sudo iptables -S DOCKER-USER  # 或公司批准的 nftables/防火墙审计命令
```

无外联探针必须由 IT 预先指定目标、协议和结果口径；不能用任意公网地址或一次成功/失败
的探测替代规则证据。回传时只保留规则命中、目标类别和 `PASS/FAIL`，不回传真实地址。
在执行最终 `validate` 前，按 `.env` 中 `P2_003_INGRESS_EGRESS_EVIDENCE_FILE`、
`P2_003_FEISHU_EGRESS_EVIDENCE_FILE`、`P2_003_RDP_EGRESS_EVIDENCE_FILE` 和
`P2_003_PROXMOX_EGRESS_EVIDENCE_FILE` 创建
公司受控文件（不进 ZIP/Git），最小脱敏内容为：

```text
RESULT: PASS
METHOD: IT_APPROVED_FIREWALL
```

若使用 IT 批准的探针，将 `METHOD` 改为 `IT_APPROVED_PROBE`；缺少该文件或方法不在
白名单内时，`validate` 必须失败。

一次性 `guac-schema` 服务使用 `network_mode: none`。不得改回 `networks: []`，
因为 Compose 可能把空网络声明渲染为隐式 `default` 网络；preflight 和 validate
会分别检查渲染配置及容器实际网络模式。Docker 对合法的 `network_mode: none`
可能在 `NetworkSettings.Networks` 中显示一个隐式 `none` 键；validate 允许空值或唯一
的该键，但任何项目 bridge/自定义网络都会失败。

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
5. 执行 `status`、`validate`，保存脱敏输出。`validate` 必须同时证明 API/Gateway
   的 `docker compose port`、Docker 实际 HostPort、宿主机 `ss` 回环监听和使用服务名
   解析的 CA 校验 HTTPS `/health`；只有容器内部健康不能通过。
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
