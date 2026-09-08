# ADR-0068：公司内网阶段性 HTTP 浏览器入口

状态：`ACCEPTED / LOCAL_IMPLEMENTATION_COMPLETE / REVIEW_PASS / LOCAL_RUNTIME_PENDING / COMPANY_PENDING`

日期：2026-09-08

公司内网当前尚无可供 Codex 内置浏览器信任的内部 DNS、匹配证书 SAN 和可信 CA，因此在这些条件具备前，平台浏览器外层入口采用显式的 `http` 模式和单一、无路径、精确 Origin；这不是临时诊断入口，而是当前受控公司环境基线。模式必须同时驱动 Origin 校验、Cookie `Secure` 属性和 Nginx 模板选择；HTTP Cookie 保留 `HttpOnly`、`SameSite=Strict`、固定 Path 和既有有效期，但省略 `Secure`，HTTPS 模式恢复 `Secure`。

浏览器到公司主机 Nginx 的外层链路允许使用 HTTP，但 Nginx 到 API/Gateway 的内部上游仍使用 HTTPS 并强制校验内部 CA；Cookie-only handoff、精确 Origin/Referer CSRF、同源路由、WebSocket、loopback HostPort、最小网络和 Secret/票据边界均不改变。HTTP/HTTPS 混用、Origin 漂移、路径/query/fragment、凭据或未知模式必须 fail-closed。现有 HTTPS 模板保留为后续迁移输入；内部 DNS、匹配 SAN 和可信 CA 同时具备后另建升级任务并重新验收。

## 后果

- 公司内网浏览器可以先使用受控内部地址验证平台和 Guacamole RDP 链路，但同网段有能力攻击者可能窃听或篡改登录、桌面画面、键鼠输入和文件内容；风险仅在批准的公司内网边界内接受。
- 当前本机实现和静态门禁不能代替公司普通浏览器、Codex 内置浏览器、网络范围和内部 TLS 的真实证据。
- D-041/D-045/D-057 及 ADR-0041/ADR-0047 中“当前浏览器入口必须 HTTPS”的子结论被本 ADR 部分取代，其余网络、同源、Cookie-only 和安全边界继续有效。
