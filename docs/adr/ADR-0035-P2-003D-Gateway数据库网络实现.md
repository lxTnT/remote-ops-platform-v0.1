# ADR-0035：P2-003D Gateway 数据库网络实现

状态：`ACCEPTED`
日期：2026-08-02
适用范围：P2-003D Compose 与公司 Ubuntu 部署

## 背景

ADR-0034 要求 Gateway 不加入 `guac-backend`，不访问 Guacamole MySQL、guacd
或管理控制台，并把 Gateway 放在受控 `remote-ops-control` 网络。Gateway
自身又需要持久化启动票据、浏览器会话和事件 outbox，因此必须访问独立的
Gateway MySQL 8.4 数据库。

如果把 Gateway 数据库也放进 `remote-ops-control`，API、撤销 worker 和其他
同网服务将获得网络层可达性；如果让 Gateway只加入数据库网络，则又无法完成
API控制面通信。两者都不能在 Compose 中用一个网络同时表达最小权限。

## 提议决策

Gateway 同时加入两个网络，但职责严格分开：

- `remote-ops-control`：仅用于 API 控制/事件通信；网络为 internal，不发布主机端口。
- `gateway-db`：仅用于 Gateway/Gateway worker/migration 与 Gateway MySQL 8.4；网络为
  internal，不加入 API、sync-worker、Guacamole 或 guacd。
- `guac-extension-control`：仅用于 Gateway 与 Guacamole 生产扩展之间的固定 HTTPS
  redeem/event 端点；网络为 `internal`，不加入 Gateway worker、API、数据库、guacd
  或其他服务。扩展 key、Gateway CA 和 connection catalog 只挂载到这两个服务。

Gateway 仍绝不加入 `guac-backend` 或 `rdp-egress`，也不接收 Guacamole 数据库或
guacd 的地址、Secret、端口。文档中“Gateway only/control only”的表述应解释为
“仅受控控制面、扩展控制面和专用数据面”，不得写成只加入单一网络。

## 安全与验收影响

1. Compose 静态和运行时检查必须分别确认 Gateway 的网络集合恰为
   `gateway-db` + `remote-ops-control` + `guac-extension-control`，且不包含
   `guac-backend`、`rdp-egress`；扩展控制网成员恰为 Gateway 和 Guacamole。
2. Gateway 数据库凭据只注入 Gateway 相关服务；API 和 Guacamole 不得获得该 Secret。
3. 该提议未改变 ADR-0034 的浏览器 handoff、三把方向密钥、TLS、一次性票据和
   Guacamole 后端隔离要求。
4. `gateway-migrate` 只加入 `gateway-db` 并只接收数据库 Secret；Gateway/worker
   之外的服务不得收到 Gateway 数据库 Secret。
5. 在项目经理确认前，P2-003D 可以继续进行本地静态/离线构建，但不得冻结正式
   ZIP 或声称公司现场通过。

## 接受记录

2026-08-03 项目经理完成规格审查并接受。本 ADR 冻结的是 Compose 网络与 Secret
作用域设计，不替代 P2-003D 的镜像来源绑定、最终 ZIP 校验或 P2-003E 公司现场证据。
