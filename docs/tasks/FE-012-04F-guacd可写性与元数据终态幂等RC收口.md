# FE-012-04F：guacd 可写性与元数据终态幂等 RC 收口

状态：`SCOPE_FROZEN / READY_FOR_IMPLEMENTATION / RC_ONLY / COMPANY_PENDING / FE012-05_BLOCKED`

最后更新：2026-08-31

任务基线：`e60dde1a29cc354d31aee394388d48a62ab0cfe2`

候选验证物：`FE-012-04-POC-NON-DELIVERY-v0.5.5-rc1.zip`

变更分级：`RC-CRITICAL / POC_ONLY`

## 1. 证据判定

公司 v0.5.4 回传证明 guacd 的长语法 `/home/guacd` tmpfs 为 `root:root / 0755`，容器内 uid
1000 无法写入并阻断 NLA/CredSSP；Compose schema 不接受 `uid/gid`，隔离实验已证明
`tmpfs.mode: 01777` 可写。这是已证实缺陷。

真实浏览器还出现 `body(index,"/") → ack(0) → blob → end → ack(0) → error(769)`。公司将第二个
成功 ACK 归因为 `FILE_TRANSFER_STREAM_NOT_STARTED`，但当前源码和 v0.5.4 包内字节码的
`acknowledgeDownload()` 对 `status == 0` 直接返回，不查 transfer、不抛异常；本机对精确序列的公共
socket seam 重放也通过。因此“第二 ACK 杀隧道”不能作为已确认根因。

本任务修复确定的 tmpfs 缺陷、冻结真实协议序列、对 metadata 终态做有界幂等硬化，并增加足以定位
下一条真实异常指令的脱敏诊断。只有公司对同一 RC 字节完成真实 Windows 栈验证，才能判定 POC PASS。

## 2. 目标

1. guacd `/tmp` 与 `/home/guacd` 保持长语法 tmpfs，并显式设置 `mode: 01777`；不增加 host source、
   capability、持久 HOME 或额外网络。
2. 候选 ZIP 运行时门禁在精确 guacd 容器内以 uid/gid 1000 执行 `stat + create + remove`，分别证明
   `/tmp`、`/home/guacd` 可写；只检查 `.Mounts` 不算通过。
3. 通过既有 `Fe01204TransferProtocol` decorated socket 公共 seam 固定公司六步序列，包含第二个
   `ack(status=0)`；该 ACK 必须透明、零审计、零用户传输状态变化且 tunnel 不终止。
4. metadata 终态允许同 socket、同 stream 的有界迟到/重复终止指令幂等；真正未知流、跨 socket、
   非法方向和错误状态继续 fail-closed。
5. 同 socket、同 stream 后续出现合法新 `body/file/put` 时立即覆盖旧终态，不得吞掉真实用户传输；
   状态必须 socket-scoped、有固定容量/TTL，并在 socket 关闭时清理。
6. 协议解释异常边界只输出方向、opcode、stream、socket 不可逆短摘要、active/recent-terminal 命中和
   固定错误码；禁止记录 payload、文件名/路径、IP、账号、凭据和原始 socket 标识。
7. 只生成字节级非交付候选 `v0.5.5-rc1`；公司 PASS 后直接认定同一 ZIP，不重建“正式版”。

## 3. 已确认的深模块与 TDD seam

以下 seam 已由用户确认，执行器不得改用私有方法直测替代。

### 3.1 协议公共 seam

- 输入：`Fe01204TransferProtocol` 装饰后的 client/server socket 指令序列；
- 输出：透传指令、audit sink、连接是否关闭、active/recent-terminal 计数；
- active metadata 与 recent-terminal metadata 是解释器内部实现，不扩展调用方接口；
- 精确六步序列是现场事实回归，不因当前已 GREEN 而删除；
- 新增 RED 由重复 `blob/end`、跨 socket、stream reuse 等当前缺口证明，再做最小 GREEN。

### 3.2 Compose 与真实 runtime seam

- 静态输入为候选内 Compose；只接受两个显式 `mode: 01777` 的长语法 tmpfs 和唯一受控 bind；
- 运行输入为候选 ZIP 内 Compose、guacd image archive 和隔离 runtime；加载精确镜像、只启动精确
  guacd、核验 inspect，再以 `1000:1000` 对两个目录执行 stat/write/remove；
- Docker 不可用、探针 SKIP/失败或本轮容器/网络残留时 builder 必须失败，不能提升候选文件。

### 3.3 包级 seam

- 只从最终冻结提交生成的 RC ZIP 执行 SOURCE、Manifest/JAR/四镜像、LF、敏感信息和入口门禁；
- 不允许以源码目录文件代替 ZIP 内字节。

## 4. TDD 纵向切片

### Slice A：tmpfs 可写性

先以 v0.5.4 等价配置证明 uid 1000 在 `/home/guacd` 写入 RED；最小增加长语法
`tmpfs.mode: 01777`，同步 validator、assembly/package 合同和负向 mutation。运行态同时证明 `/tmp`
与 `/home/guacd` 的 mode 及 uid 1000 create/remove GREEN。

### Slice B：真实六步序列

按公司脱敏序列逐条从公共 socket seam 重放，断言第二 ACK 后透传仍成立、无用户 transfer/audit、
socket 未关闭。测试必须注明该序列当前是控制证据，不能伪称曾在本机 RED。

### Slice C：metadata 终态幂等

- active 命中时按现有 metadata 生命周期处理；
- recent-terminal 只吸收协议允许的同 socket、同 stream 迟到/重复成功 ACK、blob、end；
- 失败 ACK、跨 socket、未知流和非法方向继续既有 fail-closed 语义；
- 新合法 `body/file/put` 先使同键旧终态失效，再启动新 metadata/真实传输；
- 状态按固定 TTL、固定最大条目和 socket close 清理；测试使用可控 clock/容量 seam，不使用 sleep。

负向矩阵至少覆盖：第二/重复 ACK、重复 blob、重复 end、方向重排、stream 立即复用、TTL 后未知、
容量淘汰、跨 socket、失败 ACK和普通未知 user-transfer stream。

### Slice D：脱敏诊断

在不改变对外错误合同的异常边界增加结构化诊断。测试必须证明字段白名单，并以虚构敏感输入证明日志
不含 payload、文件名、路径、IP、账号和原始 socket 值。诊断不得吞掉异常或放宽未知流。

### Slice E：RC 发布合同

统一 POC 版本、project、volume、ingress、镜像 tag、Manifest、SOURCE、README/runbook 和包名至
`v0.5.5-rc1`。保留并回归唯一 `port=3389`；该项已在 v0.5.4 修复，不得重新描述为本轮缺陷。

## 5. 明确排除

- 不实现 FE012-05，不生成 `v0.9.0-r1`；
- 不修改正式 P2-003 Compose、数据库、生产 API/UI 或租约状态机；
- 不增加匿名入口、公开端口、宽泛网络、额外 capability 或持久 HOME；
- 不通过允许所有未知 ACK/blob/end 规避错误；
- 不记录协议 payload、文件名/路径、IP、账号、凭据、医院信息或真实 fixture；
- 不宣称已经找到 769 的唯一根因，不以本机模拟代替真实 Windows RDP；
- 不覆盖 v0.5.4 现场证据和历史 ZIP。

## 6. 本机硬门禁

- Java default/POC profile 全量、精确六步及终态正负矩阵；
- Gateway Python、POC tools 全量；Compose config、Shell syntax、PowerShell AST、diff-check；
- tmpfs mode 静态 mutation、候选 ZIP 精确 guacd uid 1000 runtime probe、inspect 和 cleanup；
- package validator、Manifest UTF-8/LF、SOURCE/JAR/四镜像/外层 SHA 四联复核；
- Spec、Standards、Delivery 审查无未关闭 P0/P1；公司字段保持 `PENDING`。

## 7. 两阶段公司 RC 门禁

公司只能使用同一 `v0.5.5-rc1` ZIP 字节，在全新目录/project/network/volume 中原样执行：

1. 双端 SHA、SOURCE、Manifest、load-images、prepare、preflight、deploy、status、validate 全 PASS；
2. 无包外修改，catalog 自带唯一 `port=3389`；
3. guacd 两个目录在真实容器 uid 1000 下可写，mount/network/hardening 精确；
4. 浏览器完成 handoff→Guacamole→真实 Windows RDP，保持至少 5 分钟且 guacd 日志出现
   `Connected to RDPDR`；
5. `BOTH` 下上传、下载各一个虚构文件成功，事件来自协议 decorator，审计 JSONL 有对应
   start/complete；
6. 再完成 NO_FILE、UPLOAD_ONLY、DOWNLOAD_ONLY 和 12 字段矩阵；
7. 任一 FAIL 立即停止并回传脱敏方向/opcode/stream/错误码/时间线，不修改包绕行。

全部 PASS 时直接认定原 RC ZIP/SHA/SOURCE；FAIL 时保留 rc1 为历史并另开 rc2，禁止覆盖。

## 8. 回滚与验收矩阵

本机 gate 只清理本轮版本化 project；公司失败执行包内 `rollback --stop` 并保留脱敏结果，
`--remove-data` 仍需现场批准。失败不得手工修改 JAR、Compose、catalog 或容器后继续计为同一 RC。

| ID | 验收项 | 本机 | 精确 RC | 公司 |
| --- | --- | --- | --- | --- |
| 04F-01 | tmpfs mode 与 uid 1000 真实可写/清理 | PENDING | PENDING | PENDING |
| 04F-02 | 六步序列含第二 ACK 透明且零审计 | PENDING | PENDING | PENDING |
| 04F-03 | 终态幂等、复用、容量/TTL/socket 隔离矩阵 | PENDING | PENDING | PENDING |
| 04F-04 | 脱敏异常诊断完整且无敏感泄漏 | PENDING | PENDING | PENDING |
| 04F-05 | RC SOURCE/Manifest/JAR/四镜像/SHA 一致 | 不适用 | PENDING | PENDING |
| 04F-06 | 真实 Windows 5 分钟、RDPDR、BOTH 与 12 字段 | 不适用 | 不适用 | PENDING |

04F-01～04 本机通过为 `LOCAL_GATES_PASS`；精确 RC 和审查通过为 `RC_READY / COMPANY_PENDING`；
公司完整通过才是 `COMPANY_PASS` 并允许重新评估 FE012-05。任何现场 FAIL 保持阻断。
