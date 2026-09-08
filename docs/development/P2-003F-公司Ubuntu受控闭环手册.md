# P2-003F 公司 Ubuntu 受控闭环手册

状态：`PENDING_COMPANY_REVALIDATION（r9 PASS WITH EXCEPTION；等待P2-003K/r10洁净复验）`
适用环境：公司 Ubuntu 24.04、公司工作机浏览器、当前 P2-003 Compose 项目
最后本地验证：2026-08-10；P2-003I/J 红绿回归、origin 静态/负向、Backend/Gateway controlled config、
sync-now runtime-env、bootstrap-admin TTY、OPERATOR 字段、Proxmox egress、PowerShell
5.1 静态门禁和 Compose 契约检查通过。
前置任务：r9公司验证已证明核心闭环，但使用包外修改、手工镜像tag和受控证书例外，只能记为
`PASS WITH EXCEPTION`。P2-003E必须等待P2-003K固化D-054例外、修复标签合同并生成唯一r10后
洁净复验。公司批准origin、Nginx、Proxmox egress和真实Guacamole闭环仍须保留现场证据。本手册任何本机PASS均不得
写成公司现场通过。

2026-09-08 追加 P2-003L：在公司内部 DNS、匹配证书 SAN 和浏览器可信 CA
具备之前，当前浏览器外层入口采用 HTTP。`BROWSER_TRANSPORT_MODE`、三项
browser origin、Cookie 属性和 Nginx 模板必须保持同一模式；API/Gateway
之间的内部 HTTPS、CSRF、Cookie-only handoff、RDP 和网络边界合同不变。

本手册定义从**空的 P2-003 `app-mysql`**到一次真实、可审计的 Guacamole
浏览器闭环的唯一操作路径。它不允许复制其他 Compose 项目的数据卷，也不允许
直接写 `hospitals` 或其他业务表。真实医院、地址、证书、账号、密码、Token、目录
参数和原始响应只留在公司受控环境，不得回传个人开发电脑。

本手册不会生成或传输交付包。只有 P2-003F/P2-003I/J/K 代码、测试、台账和审查全部冻结后，才可
按发布清单生成**唯一**正式 ZIP，并将本手册随包交付。

## P2-003I：r7/r8 缺陷补丁复验门禁

在使用 r10 包执行本手册前，必须确认包内源码提交、镜像 Manifest、扩展 JAR 和外层
SHA-256 已绑定同一冻结提交；不得沿用 r7 的现场临时修改。执行 `preflight` 时，
非出口网络的零优先级及已声明成员允许 Compose `config` 输出 `{}`/`null`/空值，但
`has_service_network` 必须识别这些成员形态，未知网络仍必须拒绝；
`proxmox-egress` 仍必须显式 `gw_priority: 100`。Guacamole 必须使用包内 wrapper，
由 root-only Secret 生成容器内 `guacamole` 用户可读的临时 0400 文件，并把密码只传给
官方 Java 子进程；不得把密码加入普通 `.env`、命令行或日志。Gateway 的 connect/
disconnect 重复或释放后的迟到既有事件应幂等返回，撤销票据创建新事件和真实 body
冲突仍必须拒绝并保留审计语义。

Windows测试VM的自签名RDP证书暂按D-054/ADR-0046处理：仅公司内网指定脱敏TEST/DEDICATED
实例允许catalog使用`ignore-cert=true`，同时必须保持`security=nla`和最小权限账号。医院、
预生产、生产或未明确标识的环境禁止使用。该参数必须由r10源码allowlist和验证器接受，不能再
现场修改Python/Shell或挂载补丁；catalog内容及目标信息仍不得回传。

## 0. 角色、边界与预期结果

| 角色 | 允许操作 | 不允许操作 |
| --- | --- | --- |
| 公司 IT/安全 | 批准并实施最小 Feishu HTTPS、Windows RDP 和浏览器入口规则；出具脱敏证据 | 把真实规则、目标或代理凭据写入 Git/包/回传日志 |
| 平台管理员 | 通过平台 CLI/API 创建本地账号、测试环境、实例和操作员；执行只读 PVE refresh | 手工写医院主数据、复制旧 MySQL 卷、绕过预检 |
| 测试操作员 | 从工作机浏览器登录受控页面、完成首次改密、执行真实 connect/disconnect | 使用管理员账号做浏览器连接、把 ticket/密码放入 URL |
| 项目经理 | 审查脱敏 PASS/FAIL 证据、决定是否关闭 P2-003E | 将本机/离线结果表述为公司现场通过 |

只有下列链路全部成立，P2-003E 才可以开始：

```text
Feishu Base → sync-worker → P2-003 app-mysql
管理员本地安全登录 → API → TEST/DEDICATED/ENABLED 环境和 AVAILABLE 实例
API → 只读 Proxmox refresh → 当前 RUNNING 快照
工作机浏览器 HTTP（当前阶段） → Nginx → API / Gateway / Guacamole → guacd → 已批准 Windows RDP
```

## 1. 首次部署与受控网络输入

在最终包解压目录执行。以下示例只使用本地变量，不会打印公司敏感输入：

```bash
export P2_ROOT=/opt/remote-ops-platform/p2-003-v<最终版本>
cd "$P2_ROOT"
install -d -m 700 deploy/p2-003/runtime/acceptance deploy/p2-003/runtime/results
```

先按 `deploy/p2-003/README.md` 和 `docs/delivery/P2-003-DELIVERY-TO-COMPANY.md`
完成离线镜像、Secret、内部 TLS、PVE CA/Token、扩展 JAR 和连接目录准备。再确认
`.env` 中下列值的**来源、放置和失败处理**：

| 配置 | 来源/填写者 | 作用 | 验证与失败处理 |
| --- | --- | --- | --- |
| `APP_FEISHU_BASE_FIELD_MAPPING` | 飞书 Base 管理员：左侧为平台固定 canonical key，右侧为当前 Base 字段名 | sync-worker 解释医院记录 | 缺 `record_id`、`external_hospital_id`、`name`、`source_status`、`source_updated_at` 时 readiness FAIL；旧 `region` 键会被忽略；修改后执行本手册第4节的受控单次同步并核对该次 run ID。 |
| `APP_FEISHU_SYNC_PAGE_SIZE` / `TIMEOUT_SECONDS` / `MAX_RETRIES` / `INTERVAL_SECONDS` | 平台管理员，按受控测试确定 | 同步分页、超时、重试和周期 | 非法配置由 Compose/应用拒绝；来源不可用时保留最后成功缓存，不直接修改医院表。 |
| `P2_003_FEISHU_EGRESS_EVIDENCE_FILE` | 公司 IT/安全 | 证明仅 sync-worker 可走获批 Feishu HTTPS 出口 | 文件缺失或非 PASS，`validate` 必须失败。 |
| `P2_003_RDP_EGRESS_EVIDENCE_FILE` | 公司 IT/安全 | 证明仅 guacd 可到获批 Windows RDP 目标 | 文件缺失或非 PASS，`validate` 必须失败。 |
| `P2_003_PROXMOX_EGRESS_EVIDENCE_FILE` | 公司 IT/安全 | 证明仅 API 可到获批 Proxmox HTTPS 出口 | 文件缺失或非 PASS，`validate` 必须失败。 |
| `P2_003_INGRESS_EGRESS_EVIDENCE_FILE` | 公司 IT/安全 | 证明三个 loopback ingress bridge 未被扩大为任意外联 | 文件缺失或非 PASS，`validate` 必须失败。 |
| `BROWSER_TRANSPORT_MODE` | 项目经理/平台管理员，当前为 `http`；HTTPS 迁移另行批准 | 统一驱动 Backend/Gateway Cookie、三项 browser origin 和 Nginx 模板 | 只允许 `http` 或 `https`；必须与三项 origin 的 scheme、Cookie `Secure` 属性和选定模板一致，缺失或冲突时 preflight/config fail closed。 |
| `BROWSER_NGINX_TEMPLATE` / `BROWSER_NGINX_CONFIG_FILE` | 平台管理员，当前分别为 HTTP 模板文件名和主机 Nginx 配置路径 | 选择并检查当前激活的浏览器边缘配置 | 当前模板必须为 `remote-ops-p2-003-http.conf.template`，激活配置必须通过监听端口、路由、WebSocket、`X-Forwarded-Proto` 和内部 TLS 校验门禁；HTTPS 迁移时两者必须整体切换。 |
| `APP_CORS_ORIGINS`、`GATEWAY_BROWSER_ALLOWED_ORIGINS`、`GATEWAY_GUACAMOLE_BROWSER_ORIGIN` | 平台管理员，取自本手册第 2 节当前 Nginx browser origin | Cookie 写操作 CSRF、Gateway browser redeem 和 Guacamole redirect 的同源边界 | 三者必须为同一个原始值、单一且无路径的 canonical origin；当前阶段为 `http://`，HTTPS 迁移时整体切换为匹配可信证书的 `https://`。前两项必须是单元素 JSON 数组；空值、混用 scheme、路径、占位符或任意不一致都会使 preflight/config fail closed。 |
| `APP_PROXMOX_API_BASE_URL` | 平台管理员，填写受控 PVE 地址 | API 容器只读刷新入口 | 必须是 `https://<受控主机>:8006/api2/json`（可带尾斜杠），不得省略 `/api2/json`，不得含 userinfo、query 或 fragment；宿主机可达不等于 API 容器可达。 |
| `GUACAMOLE_ENTRYPOINT_HOST_PATH` | 平台管理员，指向包内 `deploy/p2-003/scripts/guacamole-entrypoint.sh` | Guacamole Secret 权限兼容包装器 | 必须是包内受控 Bash 文件；wrapper 以 root 读取 root-only Secret，复制到容器临时目录为 `guacamole` 用户 0400 后降权执行官方 entrypoint，不打印或持久化 Secret。 |
| `GATEWAY_LAUNCH_TTL_SECONDS` / `GATEWAY_BROWSER_TICKET_TTL_SECONDS` | 平台管理员，按受控测试设置 | Gateway launch 与浏览器 ticket 的绝对有效期 | 默认均为 300 秒；ticket 不得超过 launch TTL。redeem/reconnect 的 Cookie `Max-Age` 由实际剩余 TTL 计算；不得用旧的 60 秒固定值覆盖。 |
| `GATEWAY_HANDOFF_ALLOWED_PATHS` | 平台管理员 | 固定 Gateway handoff 目标 | P2-003E 仅允许 `["/guacamole/"]`。 |
| `APP_P2_003E_ACCEPTANCE_UI_ENABLED` | 平台管理员 | 只在现场验收期间开启受控登录/浏览器页 | 默认为 `false`；验收结束后设回 `false` 并重建 API。 |
| `APP_P2_003E_ACCEPTANCE_GATE_TTL_SECONDS` | 平台管理员 | gate 的绝对有效期 | 仅接受 60–3600 秒；默认 900 秒。到期、预检/再次 gate FAIL 或 fixture 变化后，页面必须拒绝 launch。 |

公司 IT/安全先在三个 `.env` 指定路径创建脱敏证据文件。可从下列模板复制，保留
`RESULT`、`METHOD` 和无敏感内容的 `APPROVAL_REF` 三行；真实防火墙规则、代理地址、
目标、IP、Token 和日志不进入这些文件：

```bash
install -m 600 deploy/p2-003/runtime-results/ingress-egress-gate.txt.example \
  deploy/p2-003/runtime/results/ingress-egress-gate.txt
install -m 600 deploy/p2-003/runtime-results/feishu-egress-gate.txt.example \
  deploy/p2-003/runtime/results/feishu-egress-gate.txt
install -m 600 deploy/p2-003/runtime-results/rdp-egress-gate.txt.example \
  deploy/p2-003/runtime/results/rdp-egress-gate.txt
install -m 600 deploy/p2-003/runtime-results/proxmox-egress-gate.txt.example \
  deploy/p2-003/runtime/results/proxmox-egress-gate.txt
```

模板的初始值是 `RESULT: PENDING` 与 `REPLACE_*` 占位符，**预期使 `validate` 失败**。
只有公司 IT/安全完成最小规则后，才可将每个文件改为批准的 `RESULT: PASS`、允许的
`METHOD` 和脱敏 `APPROVAL_REF`；不得仅为通过校验而复制自通过内容或伪造批准。
每个证据文件必须**恰好只有三条非空行**：一条精确的 `RESULT: PASS`、一条允许的
`METHOD`、一条安全 `APPROVAL_REF`。重复或冲突字段、`PENDING`/`REPLACE`、注释、
`STATUS` 或其他额外状态行都会使 `validate` 失败；验证器只返回安全错误，不回显文件值。

`feishu-egress` 只允许 `sync-worker` 作为成员，`rdp-egress` 只允许 `guacd` 作为成员，
P2-003F 基线的 `proxmox-egress` 只允许 `api` 作为成员；FE-012 运行栈的 `revoke-worker`
扩展见 ADR-0067。API 必须同时保留 `app-db`、
`remote-ops-control` 和 `api-ingress`；不得用 `feishu-egress` 或 `rdp-egress` 替代
`proxmox-egress`；除 ADR-0067 明确的 FE-012 worker 外，其他服务仍不得加入该网络。
Docker 只限制成员，并**不**构成目标 allowlist；公司侧必须以批准的主机防火墙、
`DOCKER-USER` 或等效批准代理控制目标。禁止让 API、Gateway、Guacamole 或数据库
加入 Feishu/RDP egress 网络，也禁止把 Feishu Secret 注入 API。`proxmox-egress` 同样
必须由公司 IT/主机防火墙控制目标 allowlist；Docker 成员检查不等于主机规则通过。

`proxmox-egress` 是独立的非 internal bridge，显式启用 masquerade、关闭 ICC；API
缺少该网络、出现错误成员、网络为 internal、masquerade 未启用或 ICC 未关闭时，
preflight 和 runtime `validate` 都必须 fail closed。现场需额外取得
`P2_003_PROXMOX_EGRESS_EVIDENCE_FILE` 对应的脱敏批准证据；该文件不得记录真实 IP、
域名、目标、规则、Token 或日志。

启动前执行：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
bash deploy/p2-003/scripts/ubuntu-deploy.sh load-images
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate
```

每一步必须显示 `RESULT: PASS`。任一步失败时停止，回传仅脱敏的错误类别、包版本和
时间；不得改 Compose、开放 `0.0.0.0` 端口或跳过验证器。

`validate` 还会在独立 internal 网络上创建一个 tmpfs MySQL 8.4，从空状态执行
Alembic 到 head，验证空业务数据无法产生 readiness gate，然后删除临时容器。必须看到：

```text
MYSQL84_DISPOSABLE_DATABASE: PASS
MIGRATED_EMPTY_BUSINESS_DATA: PASS
EMPTY_FIXTURE_FAIL_CLOSED: PASS
```

该门禁不读取或修改持久的 `app-mysql` 卷，也不使用飞书、PVE、Gateway 或 catalog Secret。

## 2. 公司工作机浏览器入口（当前 HTTP）

当前阶段将 `deploy/p2-003/nginx/remote-ops-p2-003-http.conf.template` 复制到公司 Ubuntu 的
`/etc/nginx/conf.d/remote-ops-p2-003.conf`，仅在公司环境替换所有
`__UPPERCASE_PLACEHOLDER__`。详见同目录 `README.md` 的内部 CA 来源、路径、Nginx
WebSocket 和失败分支。现有 `remote-ops-p2-003.conf.template` 是后续 HTTPS
迁移输入，不是当前模板。

Nginx 通过本机回环访问：API `8010`、Gateway `8090`、Guacamole `8180`（端口以
`.env` 为准）。它必须验证 API/Gateway 的内部 CA；当前 HTTP 浏览器边缘不需要浏览器证书。
当前 HTTP 阶段不需要浏览器证书，但入口必须受公司内网防火墙或等效访问控制限制。
容器端口仍只能为 `127.0.0.1`，禁止把 API/Gateway/Guacamole 直接暴露给工作机。

配置完成后：

```bash
sudo nginx -t
sudo systemctl reload nginx
sudo ss -lntp | grep ':80'
```

`.env.example` 中的 `http://<approved-browser-origin>` 是保留占位符，不是可运行配置；复制
后必须在公司受控 `.env` 中设置 `BROWSER_TRANSPORT_MODE=http`，并把三项替换为同一个
批准的 HTTP origin。不要把该值写回 Git 或脱敏证据。
`ubuntu-preflight.sh` 会在 Compose 之前拒绝占位符、空数组、未选中的 scheme、带路径或三项
不一致，因此复制模板后直接执行 preflight 失败是预期的安全结果。

在工作机浏览器中访问批准的 HTTP origin 加 `/p2-003e/acceptance`。未显式设置
`APP_P2_003E_ACCEPTANCE_UI_ENABLED=true` 时必须返回 404；这证明测试辅助页不会在
常态下暴露。

## 3. 建立管理员的安全 API 会话

此节只在本 P2-003 `app-mysql` 没有用户时执行一次。必须由平台管理员在公司 Ubuntu
的真实交互式终端执行，且 stdin 和 stdout 都必须是 TTY。宿主脚本会在调用 Compose
前检查这一点；管道、重定向、CI、AI/自动化执行器会明确失败，不会启动 bootstrap
容器。AI/自动化只能发起预检或提示人工，不能接收、代填或转发密码：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
```

在同一个人工 TTY 中执行一次 bootstrap。Compose 的 `admin-cli` 固定启用 stdin/TTY，
密码只通过隐藏输入读取两次，不会写进 shell history、`.env`、命令行参数、环境变量、
普通日志或回传证据：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh bootstrap-admin
```

如果数据库已有用户或已被使用，bootstrap 必须拒绝；不得删除数据库、删除卷、清空
业务表或重复执行来绕过该保护。失败诊断只回传脱敏的 `RESULT`/`REASON`、检查名和
错误类别，不回传密码或原始容器输出。

准备公司主机本地、权限为 600 的请求文件；用受控编辑器填写，不要把它上传或回传：

```bash
install -m 600 /dev/null deploy/p2-003/runtime/acceptance/admin-login.json
install -m 600 /dev/null deploy/p2-003/runtime/acceptance/admin-change-password.json
editor deploy/p2-003/runtime/acceptance/admin-login.json
editor deploy/p2-003/runtime/acceptance/admin-change-password.json
```

文件格式如下，仅示意字段，不能使用示例密码：

```json
{"username":"admin","password":"<公司侧一次性密码>"}
```

```json
{"current_password":"<公司侧一次性密码>","new_password":"<符合12字符策略的新密码>"}
```

定义本机 HTTPS API helper。它始终使用 API 服务名 SNI、内部 CA、`127.0.0.1` resolve、
Secure Cookie jar 和批准的浏览器 Origin；不会把 Token 或密码放在 URL：

```bash
export API_PORT="$(awk -F= '$1=="API_BIND_PORT"{print $2;exit}' deploy/p2-003/.env)"
export API_PORT="${API_PORT:-8010}"
export API_CA="$(awk -F= '$1=="API_TLS_CA_FILE"{print $2;exit}' deploy/p2-003/.env)"
case "$API_CA" in /*) ;; *) API_CA="$P2_ROOT/deploy/p2-003/${API_CA#./}";; esac
export BROWSER_ORIGIN='http://<已批准浏览器入口>'
export ADMIN_COOKIE="$P2_ROOT/deploy/p2-003/runtime/acceptance/admin.cookies"

api_post() {
  local path="$1" payload="$2" output="$3"
  curl --fail --silent --show-error --cacert "$API_CA" \
    --resolve "api:${API_PORT}:127.0.0.1" \
    -H "Origin: ${BROWSER_ORIGIN}" -H 'Content-Type: application/json' \
    -b "$ADMIN_COOKIE" -c "$ADMIN_COOKIE" \
    --data-binary "@${payload}" \
    "https://api:${API_PORT}${path}" > "$output"
}
api_get() {
  local path="$1" output="$2"
  curl --fail --silent --show-error --cacert "$API_CA" \
    --resolve "api:${API_PORT}:127.0.0.1" -b "$ADMIN_COOKIE" \
    "https://api:${API_PORT}${path}" > "$output"
}
api_patch() {
  local path="$1" payload="$2" output="$3"
  curl --fail --silent --show-error --cacert "$API_CA" \
    --resolve "api:${API_PORT}:127.0.0.1" \
    -X PATCH -H "Origin: ${BROWSER_ORIGIN}" -H 'Content-Type: application/json' \
    -b "$ADMIN_COOKIE" -c "$ADMIN_COOKIE" \
    --data-binary "@${payload}" \
    "https://api:${API_PORT}${path}" > "$output"
}
```

登录、完成管理员首次改密，并只检查成功标记：

```bash
api_post /api/v1/auth/local/login \
  deploy/p2-003/runtime/acceptance/admin-login.json \
  deploy/p2-003/runtime/acceptance/admin-login-response.json
api_post /api/v1/auth/local/change-password \
  deploy/p2-003/runtime/acceptance/admin-change-password.json \
  deploy/p2-003/runtime/acceptance/admin-change-response.json
python3 - <<'PY'
import json
for file_name, key in [
    ('deploy/p2-003/runtime/acceptance/admin-login-response.json', 'authenticated'),
    ('deploy/p2-003/runtime/acceptance/admin-change-response.json', 'changed'),
]:
    if not json.load(open(file_name, encoding='utf-8')).get(key):
        raise SystemExit('RESULT: FAIL')
print('RESULT: PASS')
print('CHECK: local-admin-session-and-first-password-change')
PY
```

401 表示密码/账号不正确；403 `CSRF_ORIGIN_*` 表示 `BROWSER_ORIGIN` 与
`APP_CORS_ORIGINS` 不一致；内部 TLS 错误表示 API CA/SAN/loopback proxy 不正确。
不得通过关闭 Secure Cookie、关闭 CSRF、混用 HTTP/HTTPS 或绕过内部 TLS 检查规避。

## 4. 同步医院主数据到当前 P2-003 库

确认本 Compose 项目的 `sync-worker` 只使用 `app-db` 和 `feishu-egress` 网络后，触发
一次受控同步：

`sync-now` 会先用当前 `.env` 显式重建唯一常驻 `sync-worker`，随后在**该容器内**通过
`/usr/local/bin/remote-ops-runtime-env` 执行 `controlled_manual` 同步。这个受控 helper
只读取容器内的 `app_db_password`、`feishu_app_secret` 和 `feishu_base_app_token` 文件，
构造 URL 编码后的 `APP_DATABASE_URL` 并导出 Feishu Secret；它不会附加 API TLS 参数。
API 的 `app-entrypoint.sh` 复用同一 helper 后，再单独执行 API TLS 参数注入。禁止手工将
任务改成直接 `docker compose exec ... python -m app.tasks.feishu_sync`，也禁止把 Secret
写入 Compose `environment`、命令行或日志。Compose 中不存在第二个 `sync-once` 服务，也
不允许出现第二个 `feishu-egress` 成员。捕获并严格提取本次唯一 run ID：

```bash
SYNC_OUTPUT="$(bash deploy/p2-003/scripts/ubuntu-deploy.sh sync-now)" || {
  printf '%s\n' "$SYNC_OUTPUT"
  echo 'RESULT: FAIL'
  exit 1
}
printf '%s\n' "$SYNC_OUTPUT"
test "$(printf '%s\n' "$SYNC_OUTPUT" | grep -c '^SYNC_RUN_ID: ')" -eq 1 || {
  echo 'RESULT: FAIL'
  echo 'REASON: exact controlled manual sync run ID is missing or ambiguous'
  exit 1
}
export SYNC_RUN_ID="$(printf '%s\n' "$SYNC_OUTPUT" | sed -n 's/^SYNC_RUN_ID: //p')"
python3 - "$SYNC_RUN_ID" <<'PY'
import sys, uuid
try:
    uuid.UUID(sys.argv[1])
except (ValueError, IndexError):
    raise SystemExit('RESULT: FAIL\nREASON: invalid SYNC_RUN_ID')
print('RESULT: PASS')
print('CHECK: exact-controlled-manual-sync-run-id')
PY
```

若输出 `SYNC_ALREADY_RUNNING`，说明计划任务或另一人工任务正在持有同步锁；命令必须失败且
不得产生可接受的 `SYNC_RUN_ID`。等待该运行结束后重新执行，禁止绕过锁或把最近一次运行
冒充本次运行。

本机回归可在 Git Bash 执行 `bash tools/test-p2-003-sync-runtime.sh`；它使用临时生成的
脱敏测试值验证 Secret 文件读取、数据库密码 URL 编码、无 TLS 参数、sync-now 不绕过
helper 以及 stdout/stderr 不泄露。该命令只证明本机静态/离线行为，不构成公司 Ubuntu
现场同步通过；公司现场仍须按本节取得当前 `app-mysql` 的精确 run ID 和管理员 API 回读。

读取这个 ID 的管理员 API 摘要；不要以“最近一次”替代本次 run，也不读取或回传医院列表：

```bash
api_get "/api/v1/sync/runs/${SYNC_RUN_ID}" deploy/p2-003/runtime/acceptance/current-sync-run.json
python3 - "$SYNC_RUN_ID" <<'PY'
import json, sys
run = json.load(open('deploy/p2-003/runtime/acceptance/current-sync-run.json', encoding='utf-8'))
if (
    run.get('id') != sys.argv[1]
    or run.get('trigger') != 'controlled_manual'
    or run.get('status') != 'SUCCEEDED'
    or run.get('records_failed') != 0
):
    raise SystemExit('RESULT: FAIL\nCHECK: feishu-sync-current-app-mysql')
print('RESULT: PASS')
print('CHECK: exact-controlled-manual-run-in-current-app-mysql')
PY
```

若没有最近成功记录、状态不是 `SUCCEEDED` 或失败数非零，停止。检查 Base token、表/视图
ID、字段映射、公司批准的 Feishu HTTPS 出口和来源权限；保留最后成功缓存，不要直接
插入 `hospitals`，也不要复制其他 Compose 卷。

管理员可在公司主机仅本地保存候选 JSON 以选择一个已同步的脱敏测试医院；该文件不得
回传开发电脑：

```bash
api_get '/api/v1/hospitals?enabled=true&limit=50' \
  deploy/p2-003/runtime/acceptance/synced-test-hospital-candidates.json
```

用受控编辑器从该文件选择一个 UUID；不要把该内容粘贴到聊天或 Git。

## 5. 仅经平台 API 建立 TEST Fixture

创建远程环境请求文件。医院 ID 是上一节从**当前 P2-003**同步缓存获得的 UUID：

```bash
install -m 600 /dev/null deploy/p2-003/runtime/acceptance/create-environment.json
editor deploy/p2-003/runtime/acceptance/create-environment.json
```

结构如下；不填 VPN、堡垒机、医院名称或地址：

```json
{
  "hospital_id":"<同步缓存中的测试医院UUID>",
  "name":"P2-003E controlled test",
  "environment_type":"TEST",
  "workspace_policy":"DEDICATED",
  "status":"ENABLED",
  "instructions":"Controlled acceptance fixture only"
}
```

创建后将仅本地保存的环境 UUID 注入下一个请求：

```bash
api_post /api/v1/remote-environments \
  deploy/p2-003/runtime/acceptance/create-environment.json \
  deploy/p2-003/runtime/acceptance/create-environment-response.json
ENVIRONMENT_ID="$(python3 -c "import json; print(json.load(open('deploy/p2-003/runtime/acceptance/create-environment-response.json', encoding='utf-8'))['id'])")"
printf '%s' "$ENVIRONMENT_ID" > deploy/p2-003/runtime/acceptance/environment-id
```

创建实例请求。`proxmox_node`、`proxmox_vm_id`、`vm_name`、`vm_ip` 和
`guacamole_connection_id` 必须是 IT/平台管理员批准的**脱敏测试 Windows VM**值；
它们仅填写在公司主机：

```bash
install -m 600 /dev/null deploy/p2-003/runtime/acceptance/create-instance.json
editor deploy/p2-003/runtime/acceptance/create-instance.json
python3 - "$ENVIRONMENT_ID" deploy/p2-003/runtime/acceptance/create-instance.json <<'PY'
import json, sys
path = sys.argv[2]
payload = json.load(open(path, encoding='utf-8'))
payload['dedicated_environment_id'] = sys.argv[1]
json.dump(payload, open(path, 'w', encoding='utf-8'), separators=(',', ':'))
PY
```

请求结构：

```json
{
  "dedicated_environment_id":"<由脚本写入>",
  "proxmox_node":"<批准节点标识>",
  "proxmox_vm_id":123,
  "vm_name":"<测试VM逻辑名>",
  "vm_ip":"<受控测试VM地址>",
  "guacamole_connection_id":"<opaque-catalog-key>",
  "status":"AVAILABLE"
}
```

创建实例、仅以 API 执行 PVE 只读刷新：

```bash
api_post /api/v1/workspace-instances \
  deploy/p2-003/runtime/acceptance/create-instance.json \
  deploy/p2-003/runtime/acceptance/create-instance-response.json
INSTANCE_ID="$(python3 -c "import json; print(json.load(open('deploy/p2-003/runtime/acceptance/create-instance-response.json', encoding='utf-8'))['id'])")"
printf '%s' "$INSTANCE_ID" > deploy/p2-003/runtime/acceptance/instance-id
printf '{}' > deploy/p2-003/runtime/acceptance/empty.json
api_post "/api/v1/workspace-instances/${INSTANCE_ID}/proxmox-refresh" \
  deploy/p2-003/runtime/acceptance/empty.json \
  deploy/p2-003/runtime/acceptance/proxmox-refresh-response.json
```

PVE refresh 失败、不是 `RUNNING` 或快照后来超龄时，停止并修正 PVE CA、只读 Token、
节点/VMID 或运行状态；不得手写快照字段。

创建最小权限 `OPERATOR`。此账号只用于浏览器闭环，不使用管理员账号：

OPERATOR request template（字段名必须与平台 `CreateUserRequest` 一致）：

```json
{
  "username":"<受控操作员用户名>",
  "name":"<公司侧显示名>",
  "password":"<一次性复杂密码>",
  "role":"OPERATOR"
}
```

```bash
install -m 600 /dev/null deploy/p2-003/runtime/acceptance/create-operator.json
editor deploy/p2-003/runtime/acceptance/create-operator.json
api_post /api/v1/users \
  deploy/p2-003/runtime/acceptance/create-operator.json \
  deploy/p2-003/runtime/acceptance/create-operator-response.json
OPERATOR_ID="$(python3 -c "import json; print(json.load(open('deploy/p2-003/runtime/acceptance/create-operator-response.json', encoding='utf-8'))['id'])")"
printf '%s' "$OPERATOR_ID" > deploy/p2-003/runtime/acceptance/operator-id
```

请求中的显示名字段是 API 要求的 `name`；请求模型禁止未声明的额外字段。文件需要
`username`、`name`、一次性密码和 `role:"OPERATOR"`，密码必须满足 12 字符、大小写、
数字和特殊符号策略。其首次改密不能由管理员绕过：当前 HTTP 阶段在工作机浏览器访问
`http://<批准入口>/p2-003e/acceptance`；只有完成内部 DNS、匹配证书 SAN 和可信 CA 的
HTTPS 迁移后才使用对应的 `https://` Origin。以该 OPERATOR 登录，完成页面强制的首次改密。
页面显示已启用环境后先**不要点击**“创建受控会话并进入 Guacamole”。

## 6. catalog、Fixture 与应用只读预检

使用包内交互式生成器创建公司受控 `GUACAMOLE_CONNECTION_CATALOG_HOST_PATH` 文件。
生成器不接受命令行凭据，密码用隐藏输入，按 `java.util.Properties` 规则处理反斜杠、
冒号、等号、前导空格和非 ASCII 字符，且成功输出不包含任何输入值：

```bash
CATALOG_PATH="$(awk -F= '$1=="GUACAMOLE_CONNECTION_CATALOG_HOST_PATH"{print $2;exit}' deploy/p2-003/.env)"
case "$CATALOG_PATH" in /*) ;; *) CATALOG_PATH="$P2_ROOT/deploy/p2-003/${CATALOG_PATH#./}";; esac
python3 deploy/p2-003/scripts/p2-003e-generate-catalog.py "$CATALOG_PATH"
test "$(stat -c '%a' "$CATALOG_PATH")" = 600 || {
  echo 'RESULT: FAIL'
  echo 'REASON: catalog mode must be 600'
  exit 1
}
test "$(grep -c '^connection\..*\.protocol=rdp$' "$CATALOG_PATH")" -eq 1 || {
  echo 'RESULT: FAIL'
  echo 'REASON: catalog must contain exactly one controlled connection'
  exit 1
}
echo 'RESULT: PASS'
echo 'CHECK: company-only-read-only-catalog-created'
```

交互输入的 opaque connection ID 必须与上节 instance 完全一致。生成后的文件包含**恰好
一组** RDP 映射；其逻辑参数如下，预检只验证参数名和约束，不输出任一值：

```text
connection.<opaque-id>.protocol=rdp
connection.<opaque-id>.parameter.hostname=<approved-windows-target>
connection.<opaque-id>.parameter.port=3389
connection.<opaque-id>.parameter.username=<company-only-minimum-test-account>
connection.<opaque-id>.parameter.password=<company-only-secret>
connection.<opaque-id>.parameter.security=nla
# 可选：connection.<opaque-id>.parameter.domain=<company-only-domain>
# 仅D-054批准的TEST/DEDICATED测试VM可选：connection.<opaque-id>.parameter.ignore-cert=true
```

opaque connection ID 只允许 `A-Z`、`a-z`、`0-9`、`.`、`_`、`-`；禁止冒号、等号、空格和路径字符，否则会破坏 Java Properties key 边界。
不要手工拼接或通过 shell 参数传递认证值。不要重复任一 key；不要遗漏 `protocol`、`hostname`、`port`、`username`、`password` 或
`security=nla`；port 必须为 1–65535。NLA 不得降级。该 catalog 是**公司主机只读
Secret 边界**：仅 Guacamole 与 readiness 受控命令可读取，API、Gateway、浏览器、Git、
镜像、日志和回传材料均不得获得或回显其值。公司 IT/平台管理员必须为单一脱敏 Windows
测试 VM 创建最小权限、可轮换、可停用的专用测试账号；验收完成后先停用/旋转账号，再删除
catalog 与临时 Fixture。不得使用共享广权限服务账号。

变更 catalog 后，确认没有活动会话，必须用统一入口仅重建 Guacamole，使生产扩展重新读取原子替换后的 catalog：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh reload-guacamole-catalog
```

该动作固定 Compose project/.env，使用 `--pull never --no-build --no-deps`，不拉取镜像、
不构建、不重建依赖，且不输出 catalog 任何值。只有返回 `RESULT: PASS` 和
`CHECK: guacamole-catalog-reloaded` 后，才允许创建 Fixture 并执行下面的 precheck/gate。

precheck 和 record-readiness 还会比较公司主机 catalog 与运行中 Guacamole 实际读取文件，
必须出现 `CHECK: guacamole-running-catalog-matches-host`。比较过程不输出路径、摘要或内容。
catalog 的**任意字节变化**都会使旧 readiness gate、launch 和 ticket 失效。不得在记录 gate
或点击验收页之后追加参数，再重试旧 ticket；必须重新执行 reload → precheck →
record-readiness，并从验收页创建全新 launch。若扩展 redeem 返回 409
`GUACAMOLE_CATALOG_BINDING_MISMATCH`，应按上述顺序重建，不得放宽 Gateway 门禁。

按D-054，r10受控allowlist可在上述限定测试范围接受且仅接受`ignore-cert=true`；缺失NLA、
非TEST/DEDICATED环境、非布尔true或其他未知键必须fail closed。该值必须在执行readiness之前
写入catalog，然后严格执行reload → precheck → record-readiness → 新launch。不得在gate或
launch之后追加参数，也不得把r9现场补丁当作r10洁净证据。受信任证书部署后应删除该参数并
按同一顺序重新验证。

生成器会明确询问是否启用该例外；只有已确认数据库中的目标环境为`TEST`、
`DEDICATED`、`ENABLED`时才回答`yes`，其他情况回答`no`。最终是否允许不依赖操作员回答，
readiness仍会根据Fixture绑定的环境UUID从数据库独立验证，不能用医院名称、Catalog文件名或
connection ID代替该证明。

创建只读 Fixture 描述文件，所有值都是已存在对象 UUID 或 technical identifier，不能
填写医院名称、地址、密码、Token、证书或连接参数：

```bash
install -m 600 deploy/p2-003/p2-003e-fixture.env.example \
  deploy/p2-003/runtime/p2-003e-fixture.env
editor deploy/p2-003/runtime/p2-003e-fixture.env
bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-precheck
bash deploy/p2-003/scripts/ubuntu-deploy.sh p2-003e-record-readiness
```

第一条命令只编排 `p2-003e-readiness` profile，对医院、环境、实例和用户等业务数据保持
只读；但任一 FAIL 会撤销已有 readiness gate 并写入安全审计，避免旧安全 witness 被
继续使用。第二条命令在同一组检查全部通过后，才写入绑定 exact fixture/OPERATOR 的短时效服务端 gate。所有多表和 catalog
判断均由应用内 CLI 执行。第一条命令下列结果必须全部 PASS，第二条还必须追加
`READINESS_GATE`：

```text
FEISHU_FIELD_MAPPING
FIXTURE_DESCRIPTOR
FIXTURE_CATALOG
FIXTURE_HOSPITAL_SYNCED
FIXTURE_ENVIRONMENT_ENABLED
FIXTURE_INSTANCE_READY
FIXTURE_OPERATOR_READY
PROXMOX_SAFE_RUNNING_SNAPSHOT
RESULT: PASS
```

任何 FAIL 都只能按对应原因回到 API、catalog、PVE refresh 或飞书同步修复后重跑。禁止
跳过预检/gate、手改数据库字段或导入旧数据库。任何后续 gate FAIL 会使旧 gate 失效。

catalog 必须只包含当前 fixture 指定的一个 connection，且只能出现 `protocol`、RDP 的
`hostname`/`port`/`username`/`password`/`security` 和可选 `domain`。其他 connection、
未知或多余参数、重复键都必须修正后重新生成；不得通过放宽验证器继续。

## 7. 真实浏览器 handoff 与验收矩阵

预检 PASS 后，在公司工作机的同一 HTTP origin 打开：

```text
http://<批准入口>/p2-003e/acceptance
```

受控页面的唯一允许链路是：通过 gate 绑定的 exact OPERATOR 本地登录（当前 HTTP 模式下为不带
Secure 的 HttpOnly session cookie）→ 平台服务端确认未过期 gate 且 fixture/OPERATOR/PVE 快照仍有效 →
平台 API 创建 lease/launch → 同源 `POST /v1/browser/redeem` → Gateway 将 ticket 写入
HttpOnly cookie → 固定 `303 /v1/browser/handoff` → 固定 `/guacamole/`。页面不
列出环境，也不接受环境/用户参数；任何生产、非 TEST、非 DEDICATED、非 gate 绑定的环境
均不得显示或 launch。ticket、密码、bearer 和 RDP 目标都不应出现在地址栏、页面、日志
或回传材料中。

按 P2-003E 任务书依次记录脱敏 `PASS`/`FAIL`：

1. 首次 connect 后，租约由 `PENDING` 进入 `IN_USE`。
2. 重复 connect 不生成第二个活动业务会话。
3. 浏览器断开后记录 `DISCONNECTED`；在断线宽限内按既有租约规则重连。
4. 普通 release、管理员 force-release 均按状态机、审计和占用槽位规则完成。
5. Gateway restart/受控超时重试不产生孤立会话；错误 key、lease、catalog 映射稳定拒绝。
6. Gateway/provider launch 失败时，页面得到原始安全错误，后台不存在 active lease、slot、
   session 或可复用 intent；修复原因后重试只产生一个新占用。若返回
   `P2_003E_LAUNCH_COMPENSATION_FAILED`，立即停止验收，由管理员核对并释放占用，不得盲目重试。

验收页在创建 launch 后把 API 返回的精确 lease UUID 保存到当前同源标签页的
`sessionStorage`，不放入 URL、日志或 Cookie。在浏览器开发者工具 Console 执行：

```javascript
copy(sessionStorage.getItem("remote_ops_p2_003e_lease_id"))
```

将剪贴板中的 UUID 仅粘贴到公司 Ubuntu 当前 shell，并先校验格式：

```bash
export LEASE_ID='<仅粘贴当前标签页取得的lease UUID>'
python3 - "$LEASE_ID" <<'PY'
import sys, uuid
try:
    uuid.UUID(sys.argv[1])
except (ValueError, IndexError):
    raise SystemExit('RESULT: FAIL\nREASON: invalid LEASE_ID')
print('RESULT: PASS')
print('CHECK: exact-browser-lease-id')
PY
```

该页面不是长期产品前端。完成现场测试后，立即把
`APP_P2_003E_ACCEPTANCE_UI_ENABLED=false` 写回 `.env` 并仅重建 API：

```bash
docker compose --project-directory deploy/p2-003 --env-file deploy/p2-003/.env \
  -f deploy/p2-003/docker-compose.yml up -d --no-build --force-recreate api
```

同时停用/旋转本次 Windows 最小测试账号，删除或替换 catalog 中的认证材料，使旧 gate
不能再次被使用。

## 8. 清理、回滚与证据

结束测试前，先验证普通 release。该接口必须由 lease 所属 OPERATOR 调用；在仍登录验收
账号的同源浏览器 Console 执行以下固定请求，不要使用管理员冒充普通释放：

```javascript
const leaseId = sessionStorage.getItem("remote_ops_p2_003e_lease_id");
const released = await fetch(`/api/v1/leases/${leaseId}/release`, {
  method: "POST", credentials: "same-origin", cache: "no-store",
  headers: { Origin: location.origin }
});
const releasedBody = await released.json();
console.log(released.status, releasedBody.status);
```

必须得到 HTTP 200 和 `RELEASED`。若普通 release 因浏览器/会话故障无法完成，管理员才可
执行 force-release；不得直接跳过普通路径。创建并执行精确请求：

```bash
printf '%s' '{"reason":"P2-003E controlled acceptance closure","confirmed":true}' \
  > deploy/p2-003/runtime/acceptance/force-release.json
api_post "/api/v1/leases/${LEASE_ID}/force-release" \
  deploy/p2-003/runtime/acceptance/force-release.json \
  deploy/p2-003/runtime/acceptance/force-release-response.json
python3 - <<'PY'
import json
body = json.load(open('deploy/p2-003/runtime/acceptance/force-release-response.json', encoding='utf-8'))
if body.get('status') != 'FORCE_RELEASED':
    raise SystemExit('RESULT: FAIL\nCHECK: exact-force-release')
print('RESULT: PASS')
print('CHECK: exact-force-release')
PY
```

已正常 `RELEASED` 的同一 lease 再 force-release 应按状态机拒绝；这是预期失败，不应伪造
为成功。需要验证 force-release 时，应在重新记录 fresh gate 后创建另一条受控 lease，并
使用该次新的 `LEASE_ID`。

最后由管理员按精确对象 ID 关闭测试资源。远程环境枚举不存在 `PAUSED`；本项目用
`MAINTENANCE` 表示暂停接入，用 `OFFLINE` 表示实例下线：

```bash
printf '%s' '{"status":"OFFLINE"}' \
  > deploy/p2-003/runtime/acceptance/offline-instance.json
api_patch "/api/v1/workspace-instances/${INSTANCE_ID}" \
  deploy/p2-003/runtime/acceptance/offline-instance.json \
  deploy/p2-003/runtime/acceptance/offline-instance-response.json

printf '%s' '{"status":"MAINTENANCE"}' \
  > deploy/p2-003/runtime/acceptance/pause-environment.json
api_patch "/api/v1/remote-environments/${ENVIRONMENT_ID}" \
  deploy/p2-003/runtime/acceptance/pause-environment.json \
  deploy/p2-003/runtime/acceptance/pause-environment-response.json

printf '%s' '{"status":"DISABLED"}' \
  > deploy/p2-003/runtime/acceptance/disable-operator.json
api_patch "/api/v1/users/${OPERATOR_ID}" \
  deploy/p2-003/runtime/acceptance/disable-operator.json \
  deploy/p2-003/runtime/acceptance/disable-operator-response.json

python3 - <<'PY'
import json
checks = [
    ('offline-instance-response.json', 'OFFLINE'),
    ('pause-environment-response.json', 'MAINTENANCE'),
    ('disable-operator-response.json', 'DISABLED'),
]
root = 'deploy/p2-003/runtime/acceptance/'
for name, expected in checks:
    actual = json.load(open(root + name, encoding='utf-8')).get('status')
    if actual != expected:
        raise SystemExit(f'RESULT: FAIL\nCHECK: closure-{name}')
print('RESULT: PASS')
print('CHECK: exact-instance-environment-operator-closure')
PY
```

任一 PATCH 返回 409 时，先确认 lease/slot 已进入终态；不得直接写数据库。401/403 时
重新建立管理员会话并保持相同的当前 HTTP Origin；404 时从公司侧响应文件重新提取对应 UUID，
不得猜测 ID。

随后停用/旋转 catalog 使用的最小测试账号，删除受控 catalog 中本次认证参数，并删除
公司主机 `runtime/p2-003e-fixture.env`、Cookie jar、临时 JSON 请求/响应和浏览器下载的
本次临时材料。

不删除飞书同步来的医院，也不删除 P2-003 MySQL 卷。需要停止当前版本时执行：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh rollback
```

回传项目经理的证据只包括：包版本/完整提交绑定是否一致、时间、检查名、PASS/FAIL、
脱敏计数、错误类别和回滚结果。不得回传真实地址、医院、账号、密码、Cookie、Token、
CA/JAR 内容、catalog 参数、网络规则或原始 JSON。
