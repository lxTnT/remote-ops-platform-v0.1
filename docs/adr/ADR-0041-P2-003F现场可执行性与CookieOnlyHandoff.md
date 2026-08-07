# ADR-0041：P2-003F现场可执行性、受控 egress 与 Cookie-only handoff

状态：`PROPOSED`
日期：2026-08-07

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

## 后果

- P2-003D/E 的旧“internal rdp-egress”契约被替换；P2-003E 状态为`BLOCKED`，其原因
  明确为`BLOCKED_BY_P2_003F`。
- 最终包需要包含 Nginx 反向代理模板、egress 证据模板、受控 Fixture 操作手册及应用
  readiness CLI；这些内容完成且范围冻结前不生成 ZIP。
- 现场增加 IT/安全批准依赖，但避免因不可用拓扑在验收后期才暴露。ADR 保持`PROPOSED`
  直至项目经理完成实现与本机回归复审，不因实现会话提交而自动接受。

## 不采用的方案

- 将 API/Gateway/Guacamole 加入可访问飞书或 RDP 的共享 egress 网络：违反最小权限。
- 将 `rdp-egress` 保持 internal：guacd 无法访问 PVE 外部 Windows VM。
- 把 bearer、password 或 browser ticket 放进 query/fragment：会进入历史、Referer、
  代理和日志风险面。
- 让部署 Shell 直接 SQL 查询或写入 Fixture：跨数据库结构脆弱，且不满足平台审计边界。
