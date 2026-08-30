# FE-012-04D：双向文件系统元数据流与 guacd 可写 HOME 修复

状态：`IMPLEMENTED / LOCAL_GATES_PASS / REVIEW_PASS / COMPANY_BLOCKED / SUPERSEDED_BY_FE-012-04E / NON-DELIVERY`

最后更新：2026-08-31

任务基线：`d3028e5d86a41e971aa525bfa2b1b0bf9506a2e6`

候选验证物：`FE-012-04-POC-NON-DELIVERY-v0.5.3.zip`

变更分级：`RC-CRITICAL / POC_ONLY`

## 1. 公司证据与判定

公司对 v0.5.2（SHA `dffaca7144e7749e650ccfdc2d1632c4ac9439c1f8f5b3917852b231fa36ceb0`，
SOURCE `d3028e5d86a41e971aa525bfa2b1b0bf9506a2e6`）完成真实 Ubuntu/Windows RDP POC：

1. 包/SOURCE/Manifest、四镜像、全新 Compose、prepare/preflight/deploy/status/validate、MySQL、
   原生端口归属和 smoke-rest-tree 全 PASS；DEF-POC-07/08 关闭；
2. `guacd` 在 `read_only`、无可写 HOME、`cap_drop: ALL` 下无法完成 FreeRDP NLA/CredSSP；现场仅
   增加 `/home/guacd` tmpfs 后 NLA 和 RDPDR 立即建立，登记 DEF-POC-09；
3. RDPDR 建立后约 3 秒，filesystem metadata 已由 server `body(index MIME)` 注册，client 成功
   `ack` 后的同 stream `blob` 被 `observeClient()` 错送上传状态机并抛
   `FILE_TRANSFER_STREAM_NOT_STARTED`；公司连续三次复现，本机最小协议回放亦确定性 RED，登记
   DEF-POC-10；
4. v0.5.2 已处理 client metadata `ack`；回传中“ack 未注册”表述不精确。本轮缺口是 metadata
   stream 在双向 `blob/end` 生命周期中的分类，不得重复改坏既有 ack/error/close 行为；
5. 公司只验证了 BOTH，`DYNAMIC_LEASE_POLICY` 按本任务合同必须为 `PENDING`，四策略全部取得
   现场证据后才可 PASS。

因此 v0.5.2 最终为 `WINDOWS_VIRTUAL_DRIVE=FAIL / POC_RESULT=FAIL`，FE012-05 继续阻断。

## 2. 目标

1. filesystem metadata stream 一经由 server index `body` 注册，其后来自 client 或 server 的受控
   `ack/blob/end` 均按同一 socket+stream 生命周期透明处理；
2. metadata 不产生真实文件传输 start/fail/complete/cancel 审计，不占用上传/下载方向槽位，不受
   文件策略或 kill-switch 阻断，且任何错误不得关闭 RDP tunnel；
3. metadata `end`、非成功 ack、socket error 和真实 close 精确清理；stream 可复用且不与真实文件流串线；
4. 保持真实上传/下载的方向、并发、文件名、审计和 fail-closed 合同不放宽；
5. 为 POC guacd 提供仅限 `/home/guacd` 的短期可写 tmpfs，使 FreeRDP NLA/CredSSP 在其余加固不变时工作；
6. 生成绑定最终冻结提交、Manifest、JAR、四镜像和外层 SHA 的 v0.5.3 非交付 POC 包。

## 3. 已确认的测试 seam

### 3.1 协议 seam

- 公共 seam：`Fe01204Connection.connect()` 返回的 decorated Guacamole socket；
- 测试必须从 socket reader/writer 回放完整双向 `GuacamoleInstruction`，不得直接测试私有 helper；
- metadata 身份保持 socket identity + stream；object/path 只用于注册与安全校验，不得成为本地路径；
- 本机 RED 基线：

```text
server body(object, stream, index MIME, "/")
client ack(stream, "ok", 0)
client blob(stream, "e30=")
=> FILE_TRANSFER_STREAM_NOT_STARTED
```

### 3.2 Compose/package seam

- 公共 seam：精确 ZIP 内 `docker-compose.yml` + assembly/PowerShell/Python validators；
- `guacd` 必须继续 `read_only: true`、`cap_drop: ALL`、`no-new-privileges:true`；
- 仅增加 `/home/guacd` tmpfs，保留 `/tmp` 与受控 `/transfer` bind；不得把 rootfs 或其他目录改为可写；
- 缺失、重复、改成宽泛 HOME/root mount 或移除既有加固必须由负向 mutation fail-closed。

## 4. TDD 纵向切片

每个切片必须先保留可复现 RED，再做最小 GREEN；禁止先批量实现后补测试。

### Slice A：client-side metadata blob/end

- server index `body` 注册；client success `ack` 透明且保持状态；
- 随后的 client `blob/end` 原样写入底层 socket，零审计、零 active transfer、tunnel 保持打开；
- client `end` 后 metadata 状态清理，同 stream 可用于后续真实上传或下载；
- 本轮开始时上述最小回放必须 RED，修复后 GREEN。

### Slice B：双向生命周期与隔离

- server-side `blob/end` 既有路径继续 PASS；
- client/server 的 metadata `blob/end` 不得进入真实字节计数；
- 非成功 client ack、socket-scoped error、真实 close 精确清理；GLOBAL_CANCEL 不破坏进行中 metadata；
- metadata 与真实上传/下载不同 stream 并存；同 socket+stream 双向冲突稳定拒绝；兄弟 socket 不串线；
- 未注册的 client/server `blob/end` 仍 fail-closed，禁止将“所有未知 stream”静默放行。

### Slice C：真实文件传输回归

- client `file/put/blob/end` 上传、server `body/file/blob/end` 下载保持方向与审计准确；
- 上传、下载各一条并行允许，同方向第二条拒绝；
- NO_FILE/UPLOAD_ONLY/DOWNLOAD_ONLY/BOTH、全局 kill-switch、audit fail-closed、取消与 tunnel isolation
  全量回归；
- 文件名、路径叶子、NUL/控制字符/遍历和长度安全合同不放宽。

### Slice D：guacd HOME

- Compose 为 `guacd` 精确增加 `/home/guacd` tmpfs，并保留 `/tmp`；
- assembly/validator/包验证器确认该挂载唯一存在，且 read-only rootfs、cap-drop、NNP、受控 transfer
  bind 和网络隔离均未变化；
- 缺失、重复、路径放宽、移除加固四类 mutation 必须 fail-closed；
- runbook 解释其用途仅为 FreeRDP 临时证书/known-hosts 状态，不得写入持久卷或正式环境。

### Slice E：v0.5.3 发布合同

- Compose project、MySQL volume、两张 ingress 网络、companion tag、image manifest format、包名和文档
  全部版本隔离至 v0.5.3；
- builder 从干净冻结提交构建 default/POC JAR、四个锁定镜像和唯一 ZIP；
- Manifest UTF-8、LF-only、final LF，SOURCE-COMMIT/JAR/镜像/外层 SHA 一致；
- 公司执行提示明确四策略均需 fresh handoff，`DYNAMIC_LEASE_POLICY` 不得只凭 BOTH 置 PASS。

## 5. 明确排除

- 不实现正式 FE012-05，不生成最终 `v0.9.0-r1`；
- 不修改正式 P2-003/r2 Compose、正式 catalog 或医院证书策略；
- 不通过关闭 read-only/cap-drop/NNP 绕过 DEF-POC-09；
- 不把所有 client `blob/end` 当 metadata，也不静默忽略未知 stream；
- 不取消真实文件传输的方向、并发、文件名或审计门禁；
- 不把本机协议回放、Docker 构建或空白 daemon 写成公司 Windows PASS；
- 不保存真实凭据、IP、医院、文件名、文件内容或 guac 明文 payload。

## 6. 本机门禁

- Java default/POC profile 全量；
- Gateway Python companion/file-transfer 全量；
- 双向 metadata 完整序列、socket close/error/cancel、stream reuse/collision 回归；
- Compose HOME 正负 mutation、assembly、runtime ingress、PowerShell/Python validators；
- Shell syntax、Manifest 文本合同和全局 v0.5.2 残留扫描；
- Spec/Standards 双轴审查，任何硬 finding 修复后重审；
- 生成最终 ZIP 前更新任务书/STATUS/BACKLOG/ROADMAP，再从最终冻结 SHA 唯一组包。

## 7. 公司重验矩阵

公司必须使用全新 v0.5.3 目录/project/network/volume，不继承 v0.5.2 catalog、容器或绕行：

1. 验证 guacd 无 HOME 警告、NLA/CredSSP 与 RDPDR 正常，禁止手工替换容器；
2. 验证 drive 根/嵌套目录稳定浏览至少 60 秒，不出现 stream unknown 或 tunnel close；
3. 依次执行 NO_FILE、UPLOAD_ONLY、DOWNLOAD_ONLY、BOTH，每次 fresh handoff；
4. 执行真实上传/下载、方向阻断、并发、cancel、audit fail-closed、租约隔离和清理；
5. 任一字段 FAIL 立即停止，不修改包、JAR、Compose、catalog 或网络绕行。

唯一字段：

```text
POC_PACKAGE_OR_SOURCE_MATCH=
DYNAMIC_LEASE_POLICY=
WINDOWS_VIRTUAL_DRIVE=
UPLOAD_EVENT_ACCURATE=
DOWNLOAD_EVENT_ACCURATE=
DIRECTION_BLOCKING=
CONCURRENCY_LIMIT=
GLOBAL_CANCEL=
AUDIT_FAIL_CLOSED=
LEASE_DIRECTORY_ISOLATION=
CLEANUP_WITHOUT_RDP_BREAK=
POC_RESULT=
```

## 8. 验收矩阵

| ID | 验收项 | 本机 | 精确包 | 公司 |
| --- | --- | --- | --- | --- |
| 04D-01 | client metadata ack/blob/end 透明、零审计且可复用 | PASS | PASS | PENDING |
| 04D-02 | 双向 metadata 生命周期、socket 隔离与未知流 fail-closed | PASS | PASS | PENDING |
| 04D-03 | 真实上传/下载策略、并发、审计、取消全量回归 | PASS | PASS | PENDING |
| 04D-04 | guacd `/home/guacd` tmpfs 与既有加固正负合同 | PASS | PASS | PENDING |
| 04D-05 | v0.5.3 资源/Manifest/JAR/四镜像/SOURCE 一致 | PASS | PASS | PENDING |
| 04D-06 | 公司四策略、真实 Windows 文件传输 12 字段 | 不适用 | 不适用 | PENDING |

## 9. 公司台账修订与清理

- v0.5.2 报告的 `DYNAMIC_LEASE_POLICY` 应从 PASS 修订为 PENDING；
- 公司应统一“rollback 已移除容器/网络”与“guacd-detour 仍运行”的最终事实；
- v0.5.2 轮次结束后显式从浏览器/系统信任存储移除临时 CA，不能以到期代替移除；
- 原始明文 guac-stream/X.224 抓包不得回传；仅可提供方向、opcode、脱敏 object/stream、MIME 和
  顺序，不含 blob payload、凭据、hostname 或文件内容；
- v0.5.2 保留失败历史，不得修改后重用；v0.5.3 公司 PASS 前 FE012-05 继续阻断。

## 10. 实现执行记录（2026-08-31）

本记录仅描述本地实现分支 `codex/fe012-04d-bidirectional-metadata`，基线为
`a72f902548c1f2c0865fb60549009bf459285fff`；不代表精确 ZIP、公司现场或 Windows
文件传输通过。

- Slice A：先以 decorated socket 重放 `server body(index MIME) -> client success ack ->
  client same-stream blob/end`，稳定得到 `FILE_TRANSFER_STREAM_NOT_STARTED`（RED）；增加
  client metadata stream 的 `blob/end` 透明分类后，原样转发、状态清理与同 stream 复用通过
  （GREEN）。
- Slice B：client/server metadata `ack/blob/end/error` 按 socket+stream 生命周期处理；补充
  client stream/socket error、未注册 client blob/end、兄弟 socket、metadata/真实流冲突与
  close/cancel 回归。`Fe01204TransferProtocolRegressionTest` 为 `36/36 PASS`。
- Slice C：Java POC 全量为 `77/77 PASS`（含真实上传/下载方向、策略、并发、审计、取消、
  文件名与路径安全回归）；独立 Gateway Python 定向文件传输/companion 测试为 `29 PASS / 2
  SKIP`。全量 Python 另有 3 个基线历史 v0.5.1 ingress 断言失败，因不属于本任务允许修改
  路径未改动，详见执行交接。
- Slice D：guacd 仅增加 `/home/guacd` tmpfs，保留 `/tmp`、`read_only`、`cap_drop: ALL`、
  NNP、`/transfer` bind；新增结构化 `validate_guacd_mounts.py` 与缺失/重复/宽泛 HOME、
  host-backed HOME、transfer 只读、rootfs/capability/NNP/额外挂载等负向测试。POC tools
  装配全集为 `44/44 PASS`，Compose `config --quiet PASS`，POSIX shell syntax `PASS`。
- Slice E：POC project、volume、ingress、companion tag、image manifest、包名和文档已统一
  到 v0.5.3；builder、PowerShell/Python package validator 已纳入 guacd runtime validator
  与测试。PowerShell 两个脚本 parser check `PASS`；未生成 ZIP，Manifest/JAR/四镜像和
  package validator 的精确包门禁保持 `PENDING`。

本地验证命令记录：

```text
docker ... mvn -B -Pfe012-04-poc '-Dremoteops.sourceCommit=a72f902548c1f2c0865fb60549009bf459285fff' clean test package  => 77/77 PASS
docker ... mvn -B '-Dremoteops.sourceCommit=a72f902548c1f2c0865fb60549009bf459285fff' clean test            => 77/77 PASS
python -B -m unittest discover -s deploy/p2-003/fe012-04-poc/tools -p 'test_*.py' -v          => 44/44 PASS
docker compose ... config --quiet                                                               => PASS
bash -n deploy/p2-003/fe012-04-poc/scripts/*.sh                                                   => PASS
git diff --check                                                                                 => PASS
```

本记录不更新公司字段：`DYNAMIC_LEASE_POLICY`、`WINDOWS_VIRTUAL_DRIVE` 等公司证据仍为
`PENDING`；需主代理完成双轴审查、修订历史 Python 测试范围后再决定是否冻结和组包。

## 11. 双轴审查 follow-up（2026-08-31）

本节修订第 10 节中的中间状态，记录同一实现分支在审查发现后的原子 follow-up；仍不代表
精确 ZIP、公司现场或 Windows 文件传输通过。

- Java ACK 顺序修复：`observeServer()` 现在先按 socket+stream 识别 metadata
  `acknowledgeMetadata()`，只有未注册 metadata 才回退到原有 upload ACK 路径，因此未知 ACK
  仍保持既有 fail-closed/忽略语义。新增 server success ACK 保持 metadata 至 `blob/end`、
  server failure ACK 释放 stream 并允许真实上传复用的 decorated-socket 回归；新增 failure ACK
  用例先观察到 metadata count `1` 而非 `0`（RED），修复后
  `Fe01204TransferProtocolRegressionTest` 为 `38/38 PASS`。
- guacd 运行时门禁修复：`validate_guacd_mounts.py` 现在精确比较 `/transfer` 宿主 `Source`
  与本轮受控 `runtime/transfer` realpath，并要求 `NetworkSettings.Networks` 恰为 v0.5.3
  `guac-backend` 与 `rdp-egress` 两项；smoke 传入两项预期网络及解析后的 source。错误 source、
  缺少/额外/错误网络的负向 mutation 均先 RED，修复后 guacd/assembly 门禁通过。
- Gateway companion 三个历史 v0.5.1 断言已升级为 v0.5.3 当前 ingress 合同，保留 internal、
  masquerade、成员缺失和错误成员的 fail-closed mutation；全量 `gateway/tests` 为 `106 passed /
  4 skipped`。
- follow-up 本机门禁：Java default `79/79 PASS`；Java POC profile `79/79 PASS`；POC tools
  `45/45 PASS`；Compose `config --quiet PASS`；POSIX shell syntax `PASS`；PowerShell AST
  parser `PASS`；`git diff --check PASS`。未生成 ZIP，精确包/Manifest/JAR/四镜像和公司字段仍为
  `PENDING`，需主代理完成双轴审查、合并冻结后再组包。

最终 Spec/Standards 复审均为 `PASS`，上轮 server metadata ACK 与 guacd runtime Source/network
两个硬问题已经关闭，未发现新的硬 finding。本文档随项目台账提交后形成最终组包冻结输入；精确
ZIP 只有在该冻结提交上完成 builder、Manifest、JAR、四镜像、外层 SHA 和 package validator 后，
04D-01～05 的“精确包”列才可按包级证据判定，不能由本机源码测试代签。

最终组包门禁已按上述合同实际执行并通过，04D-01～05 的本机与精确包状态统一为 `PASS`；
`PACKAGE_READY` 仅代表非交付 POC 输入可交公司重验，不改变 04D-06 及全部公司字段的 `PENDING`。

## 12. v0.5.3 公司回传（2026-08-31）

公司确认最终包 SHA、SOURCE、Manifest 97/97、load-images、prepare、preflight、deploy、status
均 PASS；`validate` 在 guacd runtime mount 门禁 fail-closed 停止，浏览器/RDP/四策略未开始。
DEF-POC-11 证明服务级短语法 tmpfs 位于 `HostConfig.Tmpfs`，而本任务 runtime validator 错误要求
它必须位于 `.Mounts`；手工 inspect fixture 未覆盖真实 Docker 表示。prepare 同时仍缺显式
`port=3389`，现场需要补参。因此 v0.5.3 最终为 `COMPANY_BLOCKED / POC_RESULT=PENDING`，其
`PACKAGE_READY` 历史只表示交付前本机判定，已被现场结果取代。后续只由 FE-012-04E/v0.5.4
处理，不修改或复用本包。
