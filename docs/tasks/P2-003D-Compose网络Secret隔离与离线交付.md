# P2-003D：Compose 网络、Secret 隔离与离线交付

状态：`IN_PROGRESS`
负责人：交付/基础设施开发

## 范围

- 为 API、Gateway、Guacamole、guacd、MySQL 设计明确网络边界。
- 修复 `env_file` 造成的非必要 Secret 注入；服务只接收所需配置。
- 增加 CA/Secret 只读挂载、权限检查、固定端口和安全不变量检查。
- 为 Gateway 的控制网络与专用数据库网络形成可审查的 Compose 实现；网络解释已由
  `ADR-0035` 接受，仍需公司运行时网络证据。
- 为 Gateway 与 Guacamole 增加独立 `guac-extension-control` internal 网络、扩展
  Secret、Gateway CA 和只读 connection catalog；该网络只允许两个服务。
- 设计单一 ZIP、linux/amd64 镜像 TAR、Manifest、内层 SHA、外层 SHA、部署、
  回滚和结果回传说明。
- 修复公司 Ubuntu 现场暴露的 API/Gateway 宿主机入口、Gateway 迁移 Secret、
  Guacamole schema 初始化和验证器实际运行时门禁；设计记录见 ADR-0038。

## 非范围

- Ubuntu 不在线下载或构建镜像。
- 不把真实 CA、Token、账号、密码或医院数据放入 Git/镜像/ZIP。
- 不在范围冻结前生成正式交付 ZIP。

## 依赖

- P2-003A～C 全部冻结并完成实现。
- 个人电脑 Docker Desktop linux/amd64 构建能力。

## 验收

- Compose 配置检查通过：无 guacd/MySQL 宿主暴露，Gateway 控制面不公网暴露，
  Gateway 不加入 `guac-backend`。
- API/Gateway/Guacamole 分别加入仅连接自身的 `api-ingress`/`gateway-ingress`/
  `operator-ingress` 非 internal 网络，端口仅绑定宿主机回环；bridge 显式关闭 IP
  masquerade/ICC；`validate` 必须证明实际 Docker 绑定、`ss` 监听、入口网络 options/单成员和带受控 CA 的 `/health`
  请求，而不能只检查 Compose 静态 `ports:`。公司 IT 还必须提供批准的无外联探针或
  DOCKER-USER/主机防火墙证据，静态选项不等于无外联；最终 `validate` 还必须读取
  `.env` 指定的公司受控证据文件，缺失或方法不在白名单内则失败。
- `gateway-migrate` 无需现场手工补 Secret 即可在健康的 Gateway 数据库后完成迁移；
  `guac-schema` 使用 `network_mode: none`，在空卷上可重复初始化且不要求手工改 Compose。
- Secret 作用域检查通过，CA/扩展 JAR 只读且 checksum 可回验。
- 单一 ZIP 通过 LF、无嵌套 ZIP、Manifest/SHA、源码绑定和回滚检查。

## 验收矩阵（2026-08-07 冻结前审查）

| 验收项 | 本机/静态 | 公司 Ubuntu/IT | 说明 |
|---|---|---|---|
| Compose 网络、服务成员和 Secret 最小作用域 | PASS | PENDING | 本机静态门禁和真实容器 metadata 已通过；现场需按最终包复验 |
| API/Gateway/Guacamole 入口仅绑定宿主机回环 | PASS | PENDING | 已检查 API 8010、Gateway 8090、Guacamole 8180 的 NetworkSettings、HostConfig、Compose port 和 `ss`；现场需重跑 |
| Ingress bridge `internal=false`、masquerade/ICC=false、单成员 | PASS | PENDING | 本机三网通过；R-030 仍需 IT 防火墙/DOCKER-USER 或批准探针证据 |
| Gateway migration 等待健康数据库并使用最小 Secret | PASS | PENDING | 本机空卷迁移通过；现场需验证无需手工补 Secret |
| Guacamole schema root、`network_mode: none`、空卷/已有卷幂等 | PASS | PENDING | 本机 schema 与数据库初始化通过；现场需按最终包复验 |
| 受控 CA、扩展 JAR、catalog 只读挂载和 checksum | PASS | PENDING | 本机契约/静态门禁通过；真实 CA、JAR、catalog 属公司受控输入 |
| linux/amd64 镜像、单一 ZIP、LF、Manifest/SHA、源码绑定、回滚 | PENDING | PENDING | 代码/文档已审查；须冻结提交后只生成一个最终 ZIP，再做包级校验 |
| 公司 Ubuntu `preflight`/`deploy`/`status`/`validate` | N/A | PENDING | 未取得现场脱敏证据前不得标记通过 |
| P2-003E 真实浏览器、connect/disconnect、重连、租约释放和失败重试 | N/A | PENDING | 依赖 P2-003D 公司门禁和受控 Gateway/Guacamole 闭环 |

## 当前本地进展（2026-08-07）

- 已完成 API、Gateway、两个 worker、三套数据库、Guacamole/guacd 的 Compose
  预发布实现，以及 `env_file` 禁止、端口隔离、三方向 Secret、扩展控制网、CA/扩展
  catalog 只读挂载和 JAR SHA 前置检查。
- 已更新离线镜像构建脚本，覆盖两个自研 `linux/amd64` 镜像和四个官方镜像；
  自研镜像通过 `org.opencontainers.image.revision` 绑定完整源码 SHA，Manifest
  和 `SOURCE-COMMIT.txt` 必须一致。
- A～D原候选包曾通过本机交付门禁，但公司 Ubuntu 运行暴露宿主入口、迁移初始化和
  验证器缺陷，原包及现场临时修改均作废。按ADR-0038/D-038完成修复并接受；本机
  隔离真实容器回归和补充静态门禁已通过。当前只剩代码/文档/台账主线冻结和唯一ZIP
  生成，未冻结前不生成或传输正式包，也不进行P2-003E。
- 本地既有 Compose 静态安全门禁、Gateway 27 项测试、Backend 135 项测试/10
  skipped、Gateway Ruff/mypy、Java 扩展 Docker Maven 测试/打包仍作为回归基线；
  2026-08-07已在个人 Docker Desktop 使用隔离 Compose project、全新命名卷和按最新
  entrypoint 重建的 API/Gateway 镜像完成真实容器回归：干净启动通过，app/gateway
  迁移与 `guac-schema` 均为 `Exited (0)`，API/Gateway/MySQL healthy，schema 为
  `network_mode: none`（Docker 隐式 `none` 键被正确接受），三入口网络均为
  `internal=false`、masquerade/ICC=false 且各自仅含对应服务，API/Gateway/Guacamole
  HostPort 分别为 `127.0.0.1:8010/8090/8180`，宿主及容器内 HTTPS/TLS 健康检查和
  guacd 监听通过。sync-worker 的 `provider_not_configured` 仅来自本地未提供飞书凭据，
  不构成启动失败；本轮没有伪造 IT 外联证据。
- 上述结果仅是本机隔离真实容器回归，不等同公司 Ubuntu `preflight`/`validate` 通过。
  公司 Ubuntu 仍需使用重新冻结后的唯一正式 ZIP 执行宿主 `ss`、受控 CA HTTPS 和
  IT 批准的 DOCKER-USER/主机防火墙或无外联探针门禁；在这些证据完成前，P2-003D
  不得标记 `DONE`，不得启动 P2-003E；主线冻结后才生成唯一正式 ZIP。

## 允许修改目录

- `deploy/`
- `tools/`
- `docs/adr/`
- `docs/tasks/`
- `docs/delivery/`
- `docs/development/`
- `docs/project/`
