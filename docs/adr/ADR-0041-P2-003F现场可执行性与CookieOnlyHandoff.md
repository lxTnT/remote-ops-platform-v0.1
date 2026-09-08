# ADR-0041：P2-003F现场可执行性、受控 egress 与 Cookie-only handoff

状态：`PARTIALLY_SUPERSEDED_BY_ADR-0068`
日期：2026-08-10

## 背景

P2-003E 现场准备证明“Compose 可启动”和“宿主机可访问”不足以证明远程工作空间
闭环可执行。原拓扑把 `sync-worker` 和 `guacd` 放在 internal-only 网络，分别无法访问
飞书 API 和 Docker 外的受控 PVE Windows VM；原浏览器协议还会在 redirect URL 中携带
一次性 ticket，且没有同源、受控的验证入口。

## 决策

1. 引入只属于 `sync-worker` 的 `feishu-egress`，以及只属于 `guacd` 的
   `rdp-egress`。两者均为非 internal bridge、ICC 关闭；业务数据库和其他组件不加入。
2. Docker 网络不是目标访问控制。公司 IT/安全必须提供受控 HTTPS/RDP 出口批准证据；
   验证器只检查批准状态和方法，不记录目标或凭据。缺证据 fail closed。
3. 飞书同步非 Secret 参数在 `.env` 和 Compose 显式透传；飞书 app secret/base token
   继续仅以文件 Secret 注入到 `sync-worker`。
4. P2-003E 的多表 readiness 判断成为应用只读 CLI，Shell 只负责编排；catalog 使用
   原始文本严格解析，要求目标 opaque connection ID 的唯一协议、NLA 和必要认证参数，
   绝不打印值。只读 precheck 通过后，独立受控命令写入短时效 readiness gate；失败时
   必须使旧 gate 失效，浏览器 lease/launch 只能使用服务端复核的 gate。
5. 浏览器 handoff 改为 Cookie-only：redeem 接收 POST body，ticket 只作为 Secure、
   HttpOnly、SameSite=Strict cookie 传递，所有跳转路径固定为
   `/v1/browser/handoff` 和 `/guacamole/`。不再把 ticket 放入 URL。
6. 为无产品前端的公司验收提供显式启用、同源、已认证的 P2-003E 验收页。该页是
   验收工具，不是面向医院用户的产品界面；禁用时返回 404。页面使用同源外部 JS/CSS，
   CSP 仅允许 `'self'`；不列出或接收任意环境参数，服务端仅使用 gate 的精确
   TEST/DEDICATED 环境和 OPERATOR。
7. `feishu-egress` 只允许常驻 `sync-worker` 一个成员。人工同步先显式重建该容器以加载
   当前 `.env`，再在同一容器内执行 `controlled_manual`；同步锁重叠时 fail closed，
   现场必须用命令输出的精确 run ID 核对 `id`、`trigger`、状态和失败数。
8. readiness gate 同时绑定医院/环境/实例/操作员的非 Secret 状态摘要，以及 exact
   Guacamole connection ID、PVE node/VMID、VM IP、操作员账号和公司 catalog 原始字节
   SHA-256。API 不读取或挂载 catalog；digest 随单次 launch 进入 Gateway，生产扩展对
   自己实际加载的 catalog 字节计算 SHA-256 并在 redeem 时提交，Gateway 不一致即拒绝。
   这确保 gate 后修改 catalog 或关键对象不会沿用旧的 readiness 结论。
9. catalog 的 opaque connection ID 只允许 `[A-Za-z0-9._-]`。生成器原子替换 catalog
   后，必须通过统一部署动作仅重建 Guacamole、等待健康且禁止 pull/build/dependency
   重建；只有新扩展进程重新读取该文件后，才允许记录 readiness gate。
10. `validate` 必须在独立 internal 网络和 tmpfs MySQL 8.4 上从空数据库执行完整
    Alembic 迁移，并使用生产 CLI 证明空业务数据不能留下有效 readiness gate。该门禁
    不读取或修改持久业务卷，也不接收飞书、PVE、Gateway 或 catalog Secret。
11. “只读 precheck”仅表示不修改医院、环境、实例、用户等业务数据；任何 FAIL 都必须
    撤销旧 readiness gate 并写入安全审计，因为 gate 是可撤销的安全 witness，不是业务
    主数据。catalog 必须恰好包含一个目标 connection，且只能使用 RDP 必要键及可选
    `domain`；其他 connection、未知键、重复或多余键全部 fail closed，诊断不回显值。
12. acceptance launch 在 lease 已提交而浏览器尚未收到标识的窗口内发生 Gateway/provider
    失败时，API 必须在返回前补偿 lease、slot、活动 session 和 Guacamole facts，并保留
    原始安全错误。补偿自身失败时返回稳定的管理员处置错误并尽可能记录失败审计，禁止
    静默形成不可见占用。
13. 现场 egress 批准证据采用严格三行结构：`RESULT: PASS`、一个批准 `METHOD`、一个
    安全 `APPROVAL_REF`。三字段各且仅一次；任何 `PENDING`/`REPLACE`、冲突、重复或额外
    状态行都拒绝，验证器不得打印文件内容。
14. P2-003 浏览器 origin 采用三变量显式契约：`APP_CORS_ORIGINS` 和
    `GATEWAY_BROWSER_ALLOWED_ORIGINS` 各只能包含一个 JSON origin，且必须与
    `GATEWAY_GUACAMOLE_BROWSER_ORIGIN` 原始值完全一致；三者均为无路径的 canonical
    `https://` origin。Compose 使用必填插值，preflight 在启动前执行无依赖的标准库校验，
    Backend/Gateway controlled 配置模型再次 fail closed。`.env.example` 仅含保留占位符，
    不含真实公司 origin；占位符必须被公司受控配置替换后才可继续。

## 后果

- P2-003D/E 的旧“internal rdp-egress”契约被替换；P2-003E 状态为`BLOCKED`，其原因
  明确为`BLOCKED_BY_P2_003F`。
- 最终包需要包含 Nginx 反向代理模板、egress 证据模板、受控 Fixture 操作手册及应用
  readiness CLI；这些内容完成且范围冻结前不生成 ZIP。
- 现场增加 IT/安全批准依赖，但避免因不可用拓扑在验收后期才暴露。本ADR在项目经理
  完成实现与本机回归复审前保持`PROPOSED`，不因实现会话提交而自动接受。2026-08-08
  项目经理已完成累计规格/规范双轴复审和本机门禁，因此状态转为`ACCEPTED`；该接受不表示
  公司 Ubuntu、IT egress 或真实 Guacamole 闭环已经通过。

## 不采用的方案

- 将 API/Gateway/Guacamole 加入可访问飞书或 RDP 的共享 egress 网络：违反最小权限。
- 将 `rdp-egress` 保持 internal：guacd 无法访问 PVE 外部 Windows VM。
- 把 bearer、password 或 browser ticket 放进 query/fragment：会进入历史、Referer、
  代理和日志风险面。
- 让部署 Shell 直接 SQL 查询或写入 Fixture：跨数据库结构脆弱，且不满足平台审计边界。

## 2026-08-10 补充

本机已实现并测试上述 origin 初始化契约；该结果只证明个人开发机上的静态、负向和
配置模型校验。公司批准 origin、证书 SAN、Nginx 和真实 browser handoff 仍由 P2-003E
在公司环境待验证，不能据此关闭现场风险。

## 2026-09-08 补充

ADR-0068 仅取代本 ADR 中“当前浏览器外层入口必须 HTTPS”的子结论：在内部 DNS、匹配证书 SAN
和可信 CA 具备前，公司内网浏览器入口可采用显式 HTTP 模式。Cookie-only handoff、Origin/Referer
CSRF、同源路由、内部上游 TLS、网络与 Secret 边界继续有效；HTTPS 模式保留为后续升级能力。
