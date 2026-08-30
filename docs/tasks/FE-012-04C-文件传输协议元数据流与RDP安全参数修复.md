# FE-012-04C：文件传输协议元数据流与 RDP 安全参数修复

状态：`LOCAL_GATES_PASS / DUAL_REVIEW_PASS / POC_PACKAGE_VALIDATOR_PASS / EXACT_RUNTIME_PENDING / COMPANY_PENDING / NON-DELIVERY`

最后更新：2026-08-30

任务基线：`b08c4bf8bafdb587245055d8cad03e1fba6be443`

候选验证物：`FE-012-04-POC-NON-DELIVERY-v0.5.2.zip`

变更分级：`RC-CRITICAL / POC_ONLY`

## 1. 背景与证据判定

公司对 v0.5.1 的 SHA、Manifest、四镜像、SOURCE-COMMIT、全新 Compose、MySQL 23 表、原生
loopback 端口归属和 handoff→token→READ ROOT tree 均取得 PASS，确认 DEF-POC-01～06 已闭环。
进入真实 Windows RDP 后发现：

1. `prepare.sh` 生成的 catalog 缺少 `security=nla` 与短期受控例外 `ignore-cert=true`；现场追加后
   RDP 协商才成功，登记为 DEF-POC-07；
2. guacd 为 RDP drive 暴露 filesystem 后，按 Guacamole 对象协议下发根索引
   `body(object, stream, application/vnd.glyptodon.guacamole.stream-index+json, "/")`；现有
   `Fe01204TransferInterpreter` 把所有 `body` 当下载文件并对 `/` 执行文件名校验，抛出
   `FILE_TRANSFER_FILENAME_INVALID`，隧道终止，登记为 DEF-POC-08；
3. 本机已通过现有 `Fe01204Connection`/socket 装饰器 seam 确定性重现相同异常。官方 Guacamole
   协议规定 `/` 是对象根索引的保留流名，索引 MIME 还可用于嵌套目录，因此不能只对 `/` 写特例。

公司当前字段应为：`PACKAGE_MATCH=PASS`、`WINDOWS_VIRTUAL_DRIVE=FAIL`、`POC_RESULT=FAIL`。
`DYNAMIC_LEASE_POLICY` 只执行了默认 BOTH，未遍历四策略，应在修订回传中保持 `PENDING`。

## 2. 目标

1. 在不扩大外部接口的前提下，把 Guacamole filesystem 元数据流与真实文件传输流准确分类；
2. 元数据流的完整 `body/blob/end` 生命周期必须透明通过，不产生传输审计、方向占用或 kill-switch
   副作用，也不得关闭 RDP tunnel；
3. 真正上传/下载继续执行方向、并发、审计、取消、路径和 fail-closed 合同；
4. POC catalog 由包内脚本固定生成 `security=nla` 与受 D-054 约束的 `ignore-cert=true`，公司不得
   再手工编辑生成物；
5. 生成绑定新源码、Manifest、JAR、四镜像和外层 SHA 的 v0.5.2 非交付 POC 包供公司重验。

## 3. 模块、接口与测试 seam

### 3.1 协议解释模块

- 模块：`Fe01204TransferProtocol`/`Fe01204TransferInterpreter`；
- 外部接口保持现有 Guacamole socket 装饰器，不新增调用方可见协议；
- 测试 seam：通过 `Fe01204Connection.connect()` 返回的装饰 socket 发送/读取真实
  `GuacamoleInstruction` 序列，禁止只测私有 helper；
- 元数据状态是模块内部实现，按 socket + server stream 精确归属，不进入 `activeTransferCount()`。

### 3.2 Catalog 生成模块

- 接口：`prepare.sh` 从三个既有受控 input 生成只读 catalog；
- 测试 seam：生成后的 catalog 与 `preflight.sh`/Python validator 的包级合同；
- 本轮 POC 固定 `security=nla`，不得降级为 `rdp`/`tls`/`any`；
- `ignore-cert=true` 仅适用于公司内网指定脱敏 Windows 测试 VM、TEST/DEDICATED、最小权限账号，
  不得外推到医院、预生产、生产或正式 FE012-05。

## 4. TDD 垂直切片

每个切片必须先提交或记录可复现 RED，再做最小 GREEN；不得先批量实现再补测试。

### Slice A：根索引元数据流

输入完整 `body(index MIME, "/") → blob(JSON) → end`，预期三条指令原样可读、零 transfer audit、
零 active transfer、tunnel 保持打开。当前源码必须先以 `FILE_TRANSFER_FILENAME_INVALID` 变红。

### Slice B：嵌套目录与元数据生命周期

- 非根目录的 index MIME 同样透明；
- 元数据 `blob/end` 不进入文件字节计数和完成审计；
- `end`、socket cancel/close、server error 后内部元数据状态被清理；
- stream ID 结束后可安全复用，不与真实文件流串线；
- 元数据与一个真实上传/下载并存时，不占用一方向一个传输的限额。

### Slice C：真实服务器下载指令

- server `body` 的非 index MIME 继续进入下载状态机；
- server `file` 指令也必须作为真实下载起点，后续 `blob/end` 完整审计；
- filesystem 对象流名可以包含受控目录层级；解释器只能从安全叶子名生成扩展名/脱敏摘要，不得
  把对象路径用作本地文件写入路径；拒绝 NUL、控制字符、空叶子、`.`、`..` 和越界长度；
- 非法真实文件名仍 fail-closed，既有上传文件名安全合同不放宽。

### Slice D：策略、取消与审计回归

- `NO_FILE`/方向禁用/全局 kill-switch 不得阻断 filesystem 索引浏览；
- 它们仍必须阻断相应真实文件流；
- 上传、下载各一条并行允许，同方向第二条拒绝；
- audit start/fail/complete、cancel、socket cleanup 和 RDP tunnel isolation 既有测试全量回归。

### Slice E：RDP 安全参数

- `prepare.sh` 生成 catalog 时固定写入且只写入一次：
  `connection.poc-connection.parameter.security=nla` 与
  `connection.poc-connection.parameter.ignore-cert=true`；
- preflight、Python validator、装配合同与负向 mutation 在缺失、重复、值被放宽时 fail-closed；
- runbook 明确该证书例外的受控范围、清理方式和禁止现场编辑 catalog。

## 5. 明确排除

- 不实现正式 FE012-05，不生成最终 `v0.9.0-r1`；
- 不修改正式 P2-003 运行栈、医院 catalog 或生产证书策略；
- 不以 `name.equals("/")` 单点绕过代替 MIME/生命周期分类；
- 不忽略元数据 `body` 后继续让其 `blob/end` 进入真实传输状态机；
- 不取消上传文件名安全校验，不接受 `../`、绝对路径或控制字符；
- 不把本机模拟 RDP、Java 单测或空白 daemon 结果写成公司 12 字段 PASS；
- 不在 Git、包、日志或报告中保存真实凭据、IP、医院、文件名、文件内容或明文协议抓包。

## 6. 本机与精确包门禁

- Java POC/default profile 全量；
- Gateway Python 文件传输/companion 全量；
- 新增协议序列测试、catalog 正负合同、装配合同、runtime ingress 回归；
- Shell syntax、PowerShell 5.1/Python validators、Manifest UTF-8/LF/final-LF；
- v0.5.2 的 Compose project、全部物理网络、MySQL volume、companion tag 全部版本隔离；
- 精确 ZIP 从全新目录、空白 daemon 只载入四个锁定镜像并执行
  load-images→prepare→preflight→deploy→status→validate；
- 生成包前完成 Spec/Standards 双轴审查；任何硬 finding 必须修复后重审；
- 本机结束时清理精确诊断/运行资源和临时测试，不触碰其他项目。

## 7. 公司重验矩阵

公司必须从全新 v0.5.2 目录、project、网络和 volume 执行；不得继承 v0.5.1 catalog 或手工追加
security/ignore-cert。基础门禁全 PASS 后：

1. 建立 Windows RDP，确认 drive 根/嵌套目录可浏览且 tunnel 不异常退出；
2. 依次执行 `NO_FILE`、`UPLOAD_ONLY`、`DOWNLOAD_ONLY`、`BOTH`，每次使用 fresh handoff；
3. 验证真实上传/下载事件、方向阻断、同方向并发上限、全局取消、审计 fail-closed、租约目录隔离和
   清理不关闭 RDP；
4. 任一字段 FAIL 立即停止，不修改包、JAR、catalog 或网络绕行；
5. `DYNAMIC_LEASE_POLICY` 只有四策略全部取得现场证据才可 PASS。

唯一公司字段：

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
| 04C-01 | 根/嵌套 index metadata `body/blob/end` 透明且零审计 | PASS | PACKAGE_VALIDATOR_PASS / RUNTIME_PENDING | PENDING |
| 04C-02 | 元数据清理、stream 复用及与真实传输并存 | PASS | PACKAGE_VALIDATOR_PASS / RUNTIME_PENDING | PENDING |
| 04C-03 | server `body`/`file` 真实下载及安全叶子名 | PASS | PACKAGE_VALIDATOR_PASS / RUNTIME_PENDING | PENDING |
| 04C-04 | 方向/并发/kill-switch/audit/cancel 回归 | PASS | PACKAGE_VALIDATOR_PASS / RUNTIME_PENDING | PENDING |
| 04C-05 | catalog 固定 NLA 与受控 ignore-cert，负向门禁 | PASS | PACKAGE_VALIDATOR_PASS / RUNTIME_PENDING | PENDING |
| 04C-06 | v0.5.2 独立资源、Manifest/JAR/四镜像/SOURCE 一致 | PASS | PACKAGE_VALIDATOR_PASS / RUNTIME_PENDING | PENDING |
| 04C-07 | 公司四策略与真实 Windows 文件传输 12 字段 | 不适用 | 不适用 | PENDING |

## 9. 回滚与现场清理

- 任一门禁失败执行 v0.5.2 包内 `rollback.sh --stop` 并回传脱敏证据；
- 删除 runtime/volume 必须按 runbook 精确确认，不触碰正式栈或其他 POC；
- guac-backend 明文抓包可能包含 RDP 参数，禁止回传原始抓包；只允许脱敏后的最小指令片段；
- 临时 CA 到期不等于从用户信任区删除，POC 结束后公司必须显式移除；
- v0.5.1 保留为失败历史，不得修改后重用；v0.5.2 公司 PASS 前 FE012-05 继续阻断。

## 10. 本轮实现结果

- 实现提交：`946b508`、`20d173c`、`9c6c21c`；
- Java default/POC profile：73 tests，零失败；Python 包合同：34 tests，零失败；
- Spec/Standards 最终复审：PASS；
- Windows 本机无可用 POSIX sh，相关 shell gate 明确为 `SKIPPED`；精确 ZIP 的空白 Linux daemon
  load-images→prepare→preflight→deploy→status→validate 仍为 `PENDING`；
- builder 与 PowerShell/Python package validator 已 PASS；最终 ZIP 必须从本状态提交后的冻结 SHA 重建，
  不得沿用中间候选；
- 公司四策略、真实 Windows RDP 与 12 字段保持 `PENDING`，不得启动 FE012-05。
