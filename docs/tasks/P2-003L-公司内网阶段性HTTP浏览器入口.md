# P2-003L：公司内网阶段性 HTTP 浏览器入口

## 1. 任务状态与基线

- **任务类型**：浏览器入口架构与部署合同变更；不是临时诊断补丁，也不是交付包任务。
- **状态**：`SCOPE_FROZEN / LOCAL_IMPLEMENTATION_COMPLETE / REVIEW_PASS / LOCAL_RUNTIME_PENDING / COMPANY_RUNTIME_PARTIAL / NO_PACKAGE / COMPANY_PENDING`。
- **决策来源**：项目负责人确认在内部 DNS、证书 SAN 和可信 CA 具备前，以公司内网 HTTP 作为当前阶段正式浏览器入口；HTTPS 降为后续升级能力。
- **开发分支**：`codex/p2-003l-http-baseline`。
- **开发基线**：`30dad8139630dc0ce60855e6d2ee9efafc17c483`。
- **发布边界**：本任务不合并或推送 `main`，不生成正式 ZIP、镜像、JAR、Manifest 或正式交付包。
- **现场边界**：Git 不记录真实 IP、网段、主机名、账号、Cookie、Token、证书或公司网络规则；公司值只进入受控运行配置。

```text
CHANGE_CLASS=RC-CRITICAL
CHANGED_MODULES=Backend认证与配置、Gateway配置、Nginx/Compose/验证脚本、部署文档
CHANGED_INTERFACES=浏览器外层Origin与Cookie Secure派生、Nginx外层监听协议、HTTP/HTTPS现场验证合同
RUNTIME_ARTIFACTS=API镜像、Gateway镜像、Nginx配置与Compose运行配置；本任务不生成正式制品
COMPANY_REVALIDATION=FULL
ESCALATION_REASON=涉及浏览器入口、TLS/Cookie安全边界、网络拓扑和回滚恢复语义
```

本任务必须先追加项目决策和风险记录，再开始实现。新决策只取代 D-045/ADR-0041、D-057/ADR-0047
中“当前浏览器入口必须 HTTPS”的子结论；Cookie-only handoff、单一同源、CSRF、最小网络、内部
API/Gateway TLS、Secret、票据、租约、审计和文件传输门禁继续有效。

## 2. 背景与问题

当前公司环境尚无可供工作机和 Codex 内置浏览器共同解析的内部 DNS 域名，也没有与浏览器入口
名称匹配且被内置浏览器信任的证书。现行受控配置同时要求：

- 浏览器 Origin 必须为无路径的 `https://` Origin；
- 平台和 Gateway 浏览器 Cookie 必须带 `Secure`；
- Nginx 浏览器入口必须监听 TLS；
- preflight 和 Backend/Gateway 配置模型拒绝 HTTP。

上述合同使当前 IP 入口无法由 Codex 内置浏览器操作。项目负责人明确接受公司内网阶段使用 HTTP
带来的明文传输风险，并决定将 HTTPS 迁移推迟到内部 DNS、证书 SAN 和可信 CA 同时具备之后。

本任务只改变“浏览器工作机 → 公司主机 Nginx”的外层传输协议。以下链路不降级：

```text
Browser HTTP → company-host Nginx
company-host Nginx → API/Gateway：HTTPS + 内部 CA 校验
company-host Nginx → Guacamole/Frontend：现有 loopback HTTP
Guacamole → Gateway/API：现有受控 TLS/Secret 合同
Guacamole → guacd → Windows RDP：现有隔离与认证合同
```

FE-012-18A 的 Shared Drive 双击无下载仍是独立文件传输 RED。HTTP 入口完成只能改善浏览器可操作性，
不能代签下载修复，也不能改变 `18A → 18B → 18D` 的执行顺序。

## 3. 冻结接口合同

### 3.1 浏览器传输模式

引入一个显式、单一的浏览器传输模式，允许值仅为 `http` 或 `https`：

- 当前阶段默认和公司执行值为 `http`；
- `https` 保留为后续升级能力，不作为当前公司验收前置条件；
- 模式、三个浏览器 Origin、Cookie 安全属性和所选 Nginx 模板必须完全一致；
- 缺值、未知值或任一层不一致必须在启动前 fail-closed。

实现可以复用已有设置名，但不得让应用、Gateway、部署脚本和 Nginx 分别推导出不同模式。

### 3.2 单一同源

`APP_CORS_ORIGINS`、`GATEWAY_BROWSER_ALLOWED_ORIGINS` 和
`GATEWAY_GUACAMOLE_BROWSER_ORIGIN` 必须继续满足：

- 三者原始 Origin 完全一致；
- 前两项为只含一个字符串的 JSON 数组；
- Origin 只包含 scheme、host 和可选合法端口；
- 不允许 userinfo、path、query、fragment、占位符或首尾空白；
- HTTP 阶段允许受控公司 IP 或名称作为 host，真实值不进入 Git；
- HTTP/HTTPS 混用、host/port 漂移和多 Origin 一律拒绝。

### 3.3 Cookie 与 CSRF

HTTP 阶段的认证 Cookie 和 Gateway browser ticket/session Cookie 必须：

- 保留 `HttpOnly`、`SameSite=Strict`、固定 Path、有限 Max-Age/过期和既有轮换语义；
- 不带 `Secure` 属性，否则浏览器不会在 HTTP 请求中回传；
- 继续执行精确 Origin/Referer CSRF 校验；不得以 HTTP 为由关闭 CSRF、扩大 CORS 或把票据放入 URL。

HTTPS 模式下上述 Cookie 必须恢复 `Secure`。Cookie 设置与 Origin scheme 不一致时配置加载或
preflight 必须失败，不能依赖浏览器运行时碰巧拒绝。

### 3.4 Nginx 与网络边界

当前 HTTP 模板必须：

- 监听公司受控内网接口的 HTTP 端口，不携带证书私钥占位符；
- 对 `/`、`/api/`、`/v1/browser/`、`/guacamole/` 保持既有单一同源路由和优先级；
- 向上游传递 `X-Forwarded-Proto: http`，保留 Guacamole WebSocket Upgrade、无缓冲及既有超时；
- 继续验证 API/Gateway 内部 TLS CA，不使用 `proxy_ssl_verify off`；
- 保持 API/Gateway/Guacamole/Frontend 容器端口只绑定 `127.0.0.1`；
- 保留现有 HTTPS 模板作为后续迁移输入，但当前手册和默认配置以 HTTP 模板为准。

公司主机防火墙或等效网络控制必须把 HTTP 入口限制在批准的公司内网范围。Docker 网络成员检查不
等于入口访问控制通过。

## 4. 实现切片与 TDD 顺序

每个切片固定执行：`RED → 最小 GREEN → 定向回归 → 全量回归 → Spec 审查 → Standards 审查 → 原子提交`。

### P2-003L-A：Origin 与模式配置

公共测试 seam：Backend/Gateway Settings 和宿主 preflight Origin validator。

RED 必须覆盖：

1. 单一无路径 HTTP Origin 在 HTTP 模式下被旧实现拒绝；
2. HTTP Origin 与 HTTPS 模式、HTTPS Origin 与 HTTP 模式互相拒绝；
3. 三 Origin 漂移、多 Origin、userinfo、path、query、fragment、未知 scheme 和占位符拒绝；
4. 单一无路径 HTTPS Origin 在 HTTPS 模式下仍可加载，证明保留后续迁移能力。

GREEN 完成条件：三层配置对同一矩阵给出一致结果，错误输出不回显真实 Origin。

### P2-003L-B：Cookie 传输合同

公共测试 seam：Backend 登录/会话响应和 Gateway redeem/reconnect/handoff HTTP 响应的 `Set-Cookie`。

RED 必须证明：

1. HTTP 模式生成的 Cookie 不带 `Secure`，但保留 `HttpOnly`、`SameSite=Strict`、Path 和有效期；
2. HTTPS 模式 Cookie 带 `Secure`；
3. scheme 与 Cookie 配置不一致在启动前拒绝；
4. Origin/Referer 缺失、跨 Origin、旧票据、跨租约和错误 handoff 继续 fail-closed。

GREEN 完成条件：HTTP 登录、Gateway Cookie-only handoff 和重连合同可通过公开 HTTP seam 验证，票据不
进入 URL、响应体或日志。

### P2-003L-C：Nginx、Compose 与部署门禁

公共测试 seam：Nginx 模板静态合同、Compose 渲染、PowerShell/Bash/标准库 preflight 与 runtime validate。

RED 必须覆盖：

1. 当前配置选择 HTTP 模板并监听 HTTP；
2. HTTP 模板的四条同源路由、WebSocket 和 `X-Forwarded-Proto` 精确；
3. API/Gateway 上游仍为 HTTPS 且 `proxy_ssl_verify on`；
4. 容器 HostPort 仍只绑定 loopback；
5. 模式、Origin、Cookie、模板任一不一致时 preflight 失败；
6. HTTPS 模板仍能通过后续模式的静态合同，但不成为当前默认入口。

GREEN 完成条件：HTTP 基线可由同一份受控 `.env` 确定性渲染，无现场 `sed`、包外覆盖或关闭安全检查。

### P2-003L-D：文档、风险与公司浏览器验收

在实现前追加新的决策 ID 和 ADR；历史决策不删除，只把被取代的 HTTPS 强制子结论标为
`SUPERSEDED_BY`。新增风险记录必须明确：HTTP 可被同网段的有能力攻击者窃听或篡改登录、桌面画面、
键鼠输入和文件内容。

公司验收必须使用同一源码/配置代次，分别在普通公司浏览器和 Codex 内置浏览器验证：

1. HTTP 首页、登录、会话 Cookie 和退出登录；
2. API/Gateway 同源请求无 CORS/CSRF 漂移；
3. launch → redeem → cookie-only handoff → Guacamole → RDP 成功；
4. Guacamole WebSocket 长连接、键盘和鼠标可用；
5. 当前租约上传能力不退化；Shared Drive 下载结果继续归入 FE-012-18A，不以 HTTP 任务代签；
6. 浏览器入口从未批准的网络范围不可达，容器端口仍未直接暴露；
7. API/Gateway 内部 TLS 校验保持启用。

公司证据只回传固定枚举、版本、提交和脱敏结果，不包含真实入口、网段、Cookie、响应、屏幕、文件名
或业务内容。

## 5. 本机验证门禁

至少执行并记录：

```text
Backend HTTP/HTTPS Origin、Cookie、CSRF 定向测试
Gateway HTTP/HTTPS Origin、Cookie-only handoff 定向测试
浏览器 Origin 标准库 validator 正负矩阵
Nginx HTTP/HTTPS 模板静态合同与 nginx -t 等价检查
Compose 配置渲染与 loopback HostPort 检查
Backend、Gateway 受影响全量测试
PowerShell AST、Bash 语法和 git diff --check
Spec 审查与 Standards 审查
```

无本机 Docker/Nginx 时，对应运行时项必须标为 `LOCAL_RUNTIME_PENDING`，不得由静态检查代签。公司真实
浏览器证据完成前任务保持 `COMPANY_PENDING`。

### 5.1 本轮本机执行记录（2026-09-08）

- Backend 全量：`401 passed / 19 skipped`；Gateway 全量：`167 passed / 5 skipped`。
- 浏览器 Origin、Nginx 合同与负向矩阵：`21 passed`；Ruff check 和 `git diff --check` 通过。
- Git Bash 对 P2-003 目录 35 个 Shell 文件语法通过；PowerShell AST 对 4 个脚本通过。
- 本机没有 Docker daemon/CLI 或 Nginx，Compose 渲染、`nginx -t` 和容器运行时标记为
  `LOCAL_RUNTIME_PENDING`；公司普通浏览器/Codex 内置浏览器和网络范围证据保持 `COMPANY_PENDING`。
- 全仓 mypy 仍有既有 `companion.py`、租约复用/服务等基线错误；本轮未把它们写成新回归或用局部检查代签。

### 5.2 本轮 Spec/Standards 审查记录（2026-09-08）

- Standards 审查发现的唯一 P1 是手册残留 HTTPS 登录示例，已由 `0ea543a` 改为当前 HTTP，并补充
  未来 HTTPS 迁移条件；未发现其他硬性规范违反。重复的模式安全校验和跨层参数属于当前双服务
  边界下的可接受审查建议。
- Spec 逐项核对任务书后确认：当前 HTTP、后续 HTTPS、Origin/Cookie/CSRF、Cookie-only、Nginx
  内部 TLS、loopback、运行时待验证边界和 FE-012-18 范围均一致；未发现缺项、越界或错误实现。
- 双轴结论仅覆盖本机代码/文档审查；Docker/Nginx、公司网络范围和普通/Codex 浏览器证据不由本记录代签。

### 5.3 公司 Ubuntu VM 临时运行核验（2026-09-08）

- 在公司受控 Ubuntu VM 使用本分支提交 `5a992103008233ac878f62bc16326807f3bbe790`
  的临时源码叠加镜像执行验证；该输入不是正式 ZIP、JAR 或正式镜像交付包。
- Compose 配置渲染、HTTP Nginx 配置校验、`nginx -t` 和 reload 均通过；API、Gateway 及三个
  相关 worker 容器均已运行，Guacamole、guacd、Frontend 和数据库容器未重建。
- API/Gateway 临时镜像的源码 revision label 与该提交一致，应用和 Gateway 浏览器模式均为 `http`；
  API/Gateway 内部 HTTPS+CA 健康检查通过。
- 通过外层 HTTP 访问首页和 `/api/health` 均返回 `200`。刷新后，Codex 内置浏览器实际显示
  平台登录页，未输入账号密码，也未执行登录、handoff 或 RDP 操作。
- 按本轮负责人指示，未追加 host-bound listener 或主机防火墙限制；现场仍看到 HTTP wildcard
  listener，且未取得网络范围隔离证据。因此网络范围门禁、普通公司浏览器、登录/handoff、
  Guacamole RDP/WebSocket 和 FE-012-18 后续验证仍为 `PENDING`，本任务保持 `COMPANY_PENDING`，
  不得标记 `COMPANY_PASS`。

## 6. 不在本任务范围

- 不修复 FE-012-18A/18B/18D 的文件流身份、Windows `Download` 路径或 API 容器替换问题；
- 不改变 Guacamole production extension 的传输状态机、租约策略、审计或清理；
- 不关闭 CSRF、不扩大 CORS、不引入 URL ticket、不改密码、Token 或 Secret 存储；
- 不关闭 API/Gateway 内部 TLS，不把容器端口暴露到 `0.0.0.0`；
- 不接入内部 DNS、不签发或安装浏览器证书；HTTPS 升级另建任务；
- 不生成正式交付包，不合并或推送 `main`。

## 7. HTTP 风险接受与失效条件

项目负责人已接受 HTTP 阶段浏览器链路明文风险。该接受仅在以下条件同时成立时有效：

- 入口只对批准的公司内网开放；
- 服务器、工作机和网络访问受公司现有管理；
- 不把平台 HTTP 入口暴露到公网、访客网络或医院网络；
- 真实凭据和业务操作继续遵循公司内部制度，日志和 Git 不记录敏感值；
- 内部 DNS、匹配 SAN 的证书和可信 CA 一旦具备，即启动 HTTPS 升级任务并重新验收。

发现跨网段暴露、代理改写 Origin、Cookie 泄露、会话劫持迹象或公司安全要求提高时，立即停止 HTTP
试用并关闭入口；不得用扩大 allowlist 或关闭认证继续运行。

## 8. 回滚

HTTP 变更不包含数据库迁移。回滚固定为：

1. 停止新 launch，并等待或受控释放当前租约；
2. 恢复上一份已知可用的 HTTPS Nginx 配置和对应 Origin/Cookie 模式；
3. 执行配置校验后 reload Nginx，并按受控动作重建需要重新读取环境的 API/Gateway；
4. 使用新浏览器会话验证登录和 handoff，不复用 HTTP 阶段 Cookie；
5. 核对容器、数据库和 Guacamole 扩展身份未变化。

若 HTTPS 证书仍不受浏览器信任，回滚结果只能记为“服务恢复但浏览器入口受证书阻断”，不得关闭风险。

## 9. 与 FE-012-18 的衔接

原执行指针为 `codex/fe012-18-final-order-2`；2026-09-09 起以 `codex/fe012-18-ordered-company` 为有序整理分支，HTTP 实现作为运行依赖保留。以下为原恢复顺序，当前完成情况以 FE-012-18B 收口任务书为准，不重新执行已取得证据的 18A，也不提前进入 18D：

1. 创建 fresh `BOTH` 租约并记录冻结策略；
2. 在 Codex 内置浏览器对 Shared Drive 根目录普通虚构文件执行一次双击；
3. 关联浏览器动作、WebSocket `get`、server `file/blob/end`、decorator、Gateway/API 审计和浏览器文件结果；
4. 18A 公司 GREEN 后才进入 18B，18B 完成后才进入 18D。

P2-003L 的提交不得与 FE-012-18A/18B/18D 提交混合；后续集成顺序由项目经理在两个分支分别审查后决定。

## 10. 完成定义

只有同时满足以下条件才可将 P2-003L 标记完成：

- 新决策、ADR、风险、状态和本地知识库镜像一致；
- 四个实现切片的 RED/GREEN、定向及全量测试通过；
- Spec/Standards 双轴审查无未关闭 P0/P1/P2；
- 公司普通浏览器与 Codex 内置浏览器均完成 HTTP 登录、handoff、Guacamole RDP 和 WebSocket 验证；
- 内部上游 TLS、Cookie-only、CSRF、Origin、loopback HostPort 和网络范围门禁未退化；
- HTTP 风险和 HTTPS 升级触发条件已登记；
- 没有生成正式包，没有合并或推送 `main`。

完成后只回传分支、实现提交、修改文件、测试结果、公司脱敏字段、未解决风险以及 FE-012-18 恢复点。
