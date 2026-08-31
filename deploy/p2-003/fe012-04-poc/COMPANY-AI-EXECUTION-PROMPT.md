# FE-012-04H v0.5.5-rc3 公司 AI 执行说明

本轮只验证 `FE-012-04-POC-NON-DELIVERY-v0.5.5-rc3.zip`。它是非交付 POC，不是正式
`v0.9.0-r1`，也不是 FE012-05。必须从全新目录、Compose project、网络、volume 和
runtime 开始，不能复用任何旧 RC 或更早现场资源。

严格按包内 `COMPANY-POC-RUNBOOK.md` 执行：先校验外层 SHA、包内 Manifest 和
`SOURCE-COMMIT.txt`，再依次执行 `load-images`、`prepare`、`preflight`、`deploy`、
`status`、`validate`。任一门禁失败立即停止并回传，未执行字段保持 `PENDING`；不得编辑
包、手工修改 catalog、手工改网络/volume、灌 SQL、替换 JAR、运行包外代理或绕过失败门禁。

`prepare.sh` 必须自动生成且只生成一次：

```text
connection.poc-connection.parameter.security=nla
connection.poc-connection.parameter.ignore-cert=true
connection.poc-connection.parameter.port=3389
```

`security=nla` 不得降级。`ignore-cert=true` 仅限 D-054 约束的隔离公司 Windows 测试 VM、
TEST/DEDICATED 和最小权限账号，不能复制到医院、预生产、生产或正式 FE012-05；缺失、重复、
放宽值或现场手工编辑均为 FAIL。

`guacd` 必须由包内 Compose 提供唯一 `/home/guacd` tmpfs，同时保留 `/tmp`；两个 tmpfs
都必须显式声明 mode `01777`，且包内 runtime gate 必须使用容器内 `1000:1000` 实际
stat、创建和删除临时文件后才能继续。还必须保留 `read_only`、
`cap_drop: ALL`、`no-new-privileges`、受控 `/transfer` bind 和网络隔离。该 tmpfs 只为
FreeRDP NLA/CredSSP 的临时 HOME 状态服务，不得改成 rootfs、宽泛 `/home` 或持久化 bind mount。

现场协议回归必须保留并记录以下脱敏控制序列：server `body(index,"/")` → client
`ack(status=0)` → server `blob` → server `end` → client 第二个 `ack(status=0)` → server
`error(769)`。第二个成功 ACK 不能被解释为用户文件传输、不能写入审计、不能改变方向占用，
也不能单独关闭 RDP tunnel；最终 `error(769)` 只按现场真实结果记录，不能把本机控制回归写成
公司根因结论。

rc2 的决定性回归是完整外来协议向量：`filesystem` → stream-index `body/ack` → `audio` →
`clipboard` → 未注册流 `blob/end/ack`（可含流级 `error`）。这些结构合法且不属于本扩展注册的
流必须全部原样转发、零 transfer/audit 副作用、RDP tunnel 保持可用；不得再出现
`FILE_TRANSFER_STREAM_NOT_STARTED`。该规则同时覆盖 client/server 两个方向。只有扩展自身注册的
文件传输/metadata/终态流才执行方向策略、审计和 fail-closed；错误参数、错误编码和真正解析错误
仍应按既有门禁处理。浏览器根目录和嵌套目录的 metadata `blob/end` 必须与真实文件 `body/file`
分流验证，不能以静态 mock 或 watcher 结果代替协议证据。

候选包的本机包级门禁还必须实际从 ZIP 解压目录加载包内镜像，仅启动 `guacd`，读取真实
`docker inspect`，并调用包内 `validate_guacd_mounts.py`。Docker Desktop 的 bind Source
只允许规定的 drive/slash/VM 前缀规范化，不能用 inspect 输出反推期望路径；finally 清理后
必须确认本轮容器和两张 guacd 网络均无残留。runtime gate 不得写成 SKIP/PENDING，也不得
用手工 JSON、源码目录产物或包外镜像代替真实运行。

基础门禁 PASS 后，先在真实 Windows RDP 中浏览根目录和嵌套目录。确认 Guacamole filesystem
index 的 `body/blob/end` 原样通过、零传输审计、零 active transfer、不会触发 kill-switch、
不会关闭 RDP tunnel；再执行真实上传/下载，确认 server `body` 非 index 与 server `file`
进入受控状态机，审计只使用安全叶子名，目录对象不会被当成文件或本地写入路径。随后按
`NO_FILE`、`UPLOAD_ONLY`、`DOWNLOAD_ONLY`、`BOTH` 四策略各用 fresh handoff 验证方向阻断、
同方向上限、取消、审计 fail-closed、租约目录隔离和清理不破坏 RDP。

紧急开关只使用显式 JSON 字段：`POST /v1/kill-switch` 的请求体必须是
`{"killSwitchEnabled":true}`（立即取消活动文件流并阻断新流）或
`{"killSwitchEnabled":false}`（仅恢复新流准入）；旧 `enabled` 字段必须得到稳定 400。
`GET /v1/status` 必须同时返回互为反值的 `killSwitchEnabled` 与 `transferEnabled`，不得以
日志、前端状态或手工修改代替 HTTPS→Java monitor→live socket 证据。

审计故障注入只在明确的 POC 门禁中执行。先完成正常文件传输回归，再由 root 在包内执行
`sudo bash scripts/arm-audit-fault.sh <new-ascii-generation>`；下一条 START 必须逐流失败且
首条指令不转发，RDP 保持连接，同一 generation 不重复失败，未重新 arm 的下一条传输恢复。
marker 通过 Guacamole 的只读窄挂载进入 JVM，禁止手工改 JAR、写入容器或把 generation 写入
报告；只回传固定错误码和脱敏摘要。

公司 12 字段唯一口径：

```text
POC_PACKAGE_OR_SOURCE_MATCH=PENDING
DYNAMIC_LEASE_POLICY=PENDING
WINDOWS_VIRTUAL_DRIVE=PENDING
UPLOAD_EVENT_ACCURATE=PENDING
DOWNLOAD_EVENT_ACCURATE=PENDING
DIRECTION_BLOCKING=PENDING
CONCURRENCY_LIMIT=PENDING
GLOBAL_CANCEL=PENDING
AUDIT_FAIL_CLOSED=PENDING
LEASE_DIRECTORY_ISOLATION=PENDING
CLEANUP_WITHOUT_RDP_BREAK=PENDING
POC_RESULT=PENDING
```

回传两份 Markdown：本轮详细报告与 `CURRENT-VALIDATION.md`。顶部只能保留 v0.5.5-rc3 当前状态，
历史结果放到后部；报告必须脱敏，不含真实 IP、域名、医院、VM、账号、凭据、Token、Cookie、
证书、原始文件名、文件内容、原始抓包或日志原文。缺少公司现场证据不得写 `PASS`。
