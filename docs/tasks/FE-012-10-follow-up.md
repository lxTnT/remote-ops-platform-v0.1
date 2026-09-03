# FE-012-10 follow-up：F10-08 跨层身份配对与 TDD 记录

## 1. 状态与边界

- **状态**：`IMPLEMENTED / REVIEW_PASS / MAIN_INTEGRATED / COMPANY_PENDING`
- **任务基线**：`59bbfbf5d3cabfbe6ec5077f56eecd9e5dab6648`
- **适用分支**：`codex/fe012-10-transfer-identity`
- **目的**：补齐 F10-08 的第二条 terminal 配对证据、逐条核对各层身份链，并把
  FE-012-10 的身份冲突 RED→GREEN 过程版本化。
- **边界**：本 follow-up 只增加 Java/Gateway/backend 回归断言和本记录；不修改数据库
  schema、租约/方向/kill-switch 门禁、POC、Compose、Windows/RDPDR、前端或公司证据。

固定测试 ID `11111111-1111-4111-8111-111111111111`、
`22222222-2222-4222-8222-222222222222` 仅为脱敏测试向量，用于在三层核对同一身份链条。

## 1.1 范围决策与 backend 实现记录

原任务书 §5 写明 backend 生产代码原则上不改；但对照 §4.3/§6.3 的既有合同复核时，
发现旧 `FileTransferService.start` 在相同 lease/operator/direction 且状态为 `STARTED`
时无条件 `return existing`，没有比较 extension 与 file-name digest。因此同一业务
`transfer_id` 改 payload 会被错误当作 exact replay，不能 fail-closed。

这是恢复既有合同的必要范围修正，不是扩大产品范围：只增加 payload identity 判断，
保留 `file_transfer_records.transfer_id` 唯一约束、租约方向并发门禁、状态机和数据库
schema；没有 migration，也没有放宽 409/`TRANSFER_ID_REUSED`。

目标分支生产修复前曾记录过该旧行为，但这只是当前分支的历史 RED 记录，不能在
`b7d1c0f` 直接复跑：对应 pytest 测试及其测试选择器是在目标分支后续提交中新增的，
旧基线不存在该测试入口。为避免把不存在的 pytest 或其结果误写成旧基线证据，本节不
提供旧基线 pytest 命令；`b7d1c0f` 唯一可独立复核的 RED 入口，是第 3 节中的
`docs/tasks/FE-012-10-red-fixture/` 临时复制流程。

历史记录中的触发断言是同一业务 ID、同一方向但不同 digest 必须拒绝：

```text
with pytest.raises(ValueError, match="TRANSFER_ID_REUSED"):
    service.start(... transfer_id=first_id, file_name_digest="b" * 64)
```

生产修复仅将该分支改为“extension 与 digest 完全相同才 exact replay，否则
`ValueError("TRANSFER_ID_REUSED")`”。修复后结果和当前分支可执行的测试命令，见第 2 节
Backend transfer/outbox/audit 层；本段不把目标分支测试冒充为旧基线入口。

## 2. F10-08 三层配对证据

### Java bridge 层

测试：
`LeaseTransferStreamEpochTest#sameLeaseDifferentTunnelsMayReuseStreamZeroWithDistinctBusinessIds`

- 创建同一 lease 的两个独立 `LeaseTransferProtocol`/`MemorySocket`，分别代表两个
  tunnel/session；两次协议开始均使用 `stream=0`。
- 注入上面的两个脱敏 UUID，分别执行真实解释器路径
  `file(stream=0) -> blob -> end -> ack`。
- 两个 bridge 事件序列均为 `[START, COMPLETE]`；第一条序列 ID 始终为
  `11111111-1111-4111-8111-111111111111`，第二条始终为
  `22222222-2222-4222-8222-222222222222`；每条 terminal 与本条 START 精确配对，活动数归零。

执行命令（固定 Maven 镜像，`linux/amd64`、`--pull=never`）：

```text
docker run --rm --pull=never --platform linux/amd64 --mount type=bind,source=F:\codex_worktree\fe012-10-transfer-identity,target=/workspace --mount type=volume,source=remoteops-m2,target=/root/.m2 -w /workspace/gateway/guacamole-extension/production maven:3.9-eclipse-temurin-8@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4 mvn -B -q '-Dtest=org.apache.guacamole.remoteops.LeaseTransferStreamEpochTest#sameLeaseDifferentTunnelsMayReuseStreamZeroWithDistinctBusinessIds' test
```

结果：`1 passed`（Surefire：`Tests run: 1, Failures: 0, Errors: 0, Skipped: 0`）。

### Gateway service/outbox 层

测试：`gateway/tests/test_extension_contract.py` 中
`test_extension_transfer_ids_are_distinct_and_exact_replay_is_fail_closed`。

- 通过真实 `GatewayService` + `MemoryStore` 的 extension transfer seam 写入同一 lease
  的两个脱敏 ID，session 语义分别为 `tunnel-stream-zero-a/b`；两个 ID 的协议 stream
  语义均为 `0`。
- 每条 ID 均写入 `STARTED` 与 `COMPLETED` 两个 Gateway outbox/event，四条记录中
  `body.transfer_id` 只出现各自对应的 ID；同一 payload replay 仍复用原事件。
- 逐条断言 `STARTED` 与对应 `COMPLETED` 的 `transfer_id`、
  `guacamole_session_id` 和 `file_name_digest` 完全一致：
  `1111…` 配对 `tunnel-stream-zero-a`/`a*64`，`2222…` 配对
  `tunnel-stream-zero-b`/`b*64`。
- 同业务 ID 改变 payload 仍抛出 `GatewayError.code == EVENT_PAYLOAD_CONFLICT`，
  HTTP 语义保持 409，未删除唯一键或吞掉冲突。

执行命令与结果：

```text
$env:PYTHONPATH = (Resolve-Path gateway).Path
python -m pytest -q gateway/tests/test_extension_contract.py -k extension_transfer_ids_are_distinct_and_exact_replay_is_fail_closed
1 passed, 49 deselected
```

### Backend transfer/outbox/audit 层

测试：`backend/tests/test_fe012_file_transfer.py` 中
`test_transfer_id_replay_requires_same_payload_and_distinct_ids_can_reuse_stream`。

- 通过真实 `FileTransferService` + SQLite 测试数据库建立同一 lease 的两个顺序传输，
  使用与 Java/Gateway 相同的两个脱敏业务 ID；第一条完成后第二条才开始，保持既有
  同方向并发门禁不变。
- 两条 `FileTransferRecord` 均从 `STARTED` 到 `COMPLETED`，终态通过业务
  `service.terminal_by_transfer_id` 写入，而不是用内部 record ID 作为主要证明。
- 对每个业务 ID 逐条断言 `business transfer_id -> record.id -> START/COMPLETED
  FileTransferOutbox -> FILE_TRANSFER_START/FILE_TRANSFER_COMPLETED AuditLog` 的链路，
  且每个 outbox/audit payload 的 transfer_id 与该业务 ID 完全一致。
- 同 ID 同 payload exact replay 幂等；同 ID 改变 digest 仍抛出
  `ValueError("TRANSFER_ID_REUSED")`。

执行命令与结果：

```text
$env:PYTHONPATH = (Resolve-Path backend).Path
python -m pytest -q backend/tests/test_fe012_file_transfer.py -k transfer_id_replay_requires_same_payload_and_distinct_ids_can_reuse_stream
1 passed, 14 deselected
```

上述三层使用同一脱敏 ID 向量做可核验配对，但本机没有把 Java bridge、Gateway HTTP
和 backend MySQL 连接成公司运行时端到端链路；因此不把本地结果表述为公司环境端到端
验收 PASS。

## 3. 可重复 TDD RED→GREEN 记录

### RED：可独立复核的旧基线 fixture（b7d1c0f）

原目标 Java 测试方法是在本任务提交中新增的，不能在旧基线 checkout 后直接运行。
因此将旧 API 兼容的 RED fixture 版本化在
`docs/tasks/FE-012-10-red-fixture/`：它不在生产源码树中，不会进入 JAR 或交付包；
运行时只临时复制到旧 checkout，结束后删除。

从仓库根目录执行以下固定步骤（使用脱敏测试 ID/内存 SQLite，不接触公司环境）：

```powershell
$old = 'F:\codex_worktree\fe012-10-red-b7d1c0f'
git worktree add --detach $old b7d1c0f
Copy-Item -LiteralPath 'docs/tasks/FE-012-10-red-fixture/src/test/java/org/apache/guacamole/remoteops/Fe012010LegacyStreamZeroIdentityRedTest.java' -Destination "$old\gateway\guacamole-extension\production\src\test\java\org\apache\guacamole\remoteops\Fe012010LegacyStreamZeroIdentityRedTest.java"
New-Item -ItemType Directory -Force -Path "$old\docs\tasks\FE-012-10-red-fixture" | Out-Null
Copy-Item -LiteralPath 'docs/tasks/FE-012-10-red-fixture/legacy_gateway_transfer_id_red.py' -Destination "$old\docs\tasks\FE-012-10-red-fixture\legacy_gateway_transfer_id_red.py"
Copy-Item -LiteralPath 'docs/tasks/FE-012-10-red-fixture/legacy_backend_transfer_id_red.py' -Destination "$old\docs\tasks\FE-012-10-red-fixture\legacy_backend_transfer_id_red.py"
```

固定 Java RED 命令（`b7d1c0f` 的旧构造器/API）：

```text
docker run --rm --pull=never --platform linux/amd64 --mount type=bind,source=F:\codex_worktree\fe012-10-red-b7d1c0f,target=/workspace --mount type=volume,source=remoteops-m2,target=/root/.m2 -w /workspace/gateway/guacamole-extension/production maven:3.9-eclipse-temurin-8@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4 mvn -B -q '-Dtest=org.apache.guacamole.remoteops.Fe012010LegacyStreamZeroIdentityRedTest' test
```

旧 checkout 的编译成功，随后断言真实失败（这是预期 RED，不是“假定结果”）：

```text
HEAD=b7d1c0f6f5ae62e989ee022a0b41910286077ec6
Tests run: 1, Failures: 1, Errors: 0, Skipped: 0
java.lang.AssertionError: stream=0 must produce a fresh business transfer ID. Actual: 0
    at org.apache.guacamole.remoteops.Fe012010LegacyStreamZeroIdentityRedTest.streamZeroMustNotBeBusinessIdentity(Fe012010LegacyStreamZeroIdentityRedTest.java:66)
```

同一旧 checkout 中执行 Gateway 与 backend 的版本化身份 fixture：

```powershell
Push-Location -LiteralPath $old
try {
  $env:PYTHONPATH = (Resolve-Path .\gateway).Path
  python .\docs\tasks\FE-012-10-red-fixture\legacy_gateway_transfer_id_red.py
  $env:PYTHONPATH = (Resolve-Path .\backend).Path
  python .\docs\tasks\FE-012-10-red-fixture\legacy_backend_transfer_id_red.py
} finally {
  Pop-Location
}
```

实际输出：

```text
HTTP_STATUS=409
ERROR_CODE=EVENT_PAYLOAD_CONFLICT
OLD_BEHAVIOR=RETURNED_EXISTING
EXPECTED_ERROR=TRANSFER_ID_REUSED
```

Java 的旧实现把两个独立 tunnel 的 `stream=0` 都写成业务 ID `0`；Gateway 因此对
不同 payload 保持 409 冲突拒绝，而旧 backend 错误地把不同 digest 当作 exact replay
返回已有记录。后者是 F10-04 的真实 RED，12 行 payload identity 修复用于恢复
`TRANSFER_ID_REUSED` fail-closed 合同；没有删除唯一约束或放宽 409。

fixture 清理同样固定且已实际执行：

```powershell
Remove-Item -LiteralPath "$old\gateway\guacamole-extension\production\src\test\java\org\apache\guacamole\remoteops\Fe012010LegacyStreamZeroIdentityRedTest.java"
Remove-Item -LiteralPath "$old\docs\tasks\FE-012-10-red-fixture\legacy_gateway_transfer_id_red.py"
Remove-Item -LiteralPath "$old\docs\tasks\FE-012-10-red-fixture\legacy_backend_transfer_id_red.py"
Remove-Item -LiteralPath "$old\docs\tasks\FE-012-10-red-fixture"
git -C $old status --short
git worktree remove $old
```

清理后旧临时 worktree 不再出现在 `git worktree list`，版本化 fixture 仍只保留在
当前任务分支的 `docs/tasks/` 下。

上述 Java 断言是身份 RED；不是 metadata 协议向量 RED。Gateway 的 409 是安全负向
保护事实，不能伪称为需要放宽的修复；backend 的 `RETURNED_EXISTING` 才是需要由
F10-04 生产修复纠正的旧行为。

### GREEN 前的保护性 Gateway/backend 断言

修复后 Gateway 仍需保持同一业务 ID 改 payload 的安全拒绝：

```text
assert conflict.value.code == "EVENT_PAYLOAD_CONFLICT"
assert conflict.value.status_code == 409
```

当前保护性回归命令与结果：

```text
$env:PYTHONPATH = (Resolve-Path gateway).Path
python -m pytest -q gateway/tests/test_extension_contract.py -k extension_transfer_ids_are_distinct_and_exact_replay_is_fail_closed
1 passed, 49 deselected
```

该测试同时证明新 UUID 的两条 START/COMPLETED 配对；冲突断言是保护性 GREEN，不
把 Gateway 已正确的拒绝行为伪称为业务修复。

### F10-03：HTTP transfer retry 的业务 ID 稳定性

新增回归：`ProductionTunnelEventListenerTest#sendTransferEventUsesBoundedRetryAndStableBusinessId`。
测试通过本地可控 HTTP endpoint 让 `sendTransferEvent` 的第一次传输前两次返回
retryable `503`，第三次返回 `200`；三次请求 body 逐字节相同，均保留同一个业务
`transfer_id`。随后对第二个业务 ID 开启持续 `503`，重试预算耗尽后抛出
`HttpGatewayClient.HttpStatusException`；耗尽传输的四至六次请求 body 仍完全相同，
只包含第二个 ID，不生成新 ID，也不影响第一条已成功传输。

固定命令与结果：

```text
docker run --rm --pull=never --platform linux/amd64 --mount type=bind,source=F:\codex_worktree\fe012-10-transfer-identity,target=/workspace --mount type=volume,source=remoteops-m2,target=/root/.m2 -w /workspace/gateway/guacamole-extension/production maven:3.9-eclipse-temurin-8@sha256:b595d84453cef0567168b65c0566743114a6a47d2ad7e7a712a20cf4f4555fd4 mvn -B '-Dtest=org.apache.guacamole.remoteops.ProductionTunnelEventListenerTest#sendTransferEventUsesBoundedRetryAndStableBusinessId' test
Tests run: 1, Failures: 0, Errors: 0, Skipped: 0
BUILD SUCCESS
```

该回归覆盖 F10-03 的 retryable 5xx 与重试耗尽路径；生产 retry 实现仍复用同一
序列化 body，不把协议 stream 或 retry 次数重新解释成业务身份。

### GREEN：新业务 ID与第二条 terminal

- Java 注入 generator 后，两个 stream=0 传输分别得到上述两个 UUID，且各自
  `[START, COMPLETE]` 使用同一 ID。
- Gateway 两个 UUID 各自落 `STARTED`/`COMPLETED` event/outbox；exact replay 幂等，
  payload conflict 仍为 `EVENT_PAYLOAD_CONFLICT`/409。
- backend 两个 UUID 各自形成 transfer record、`START`/`COMPLETED` outbox 和两条
  对应 audit；exact replay 与 `TRANSFER_ID_REUSED` 负向断言均 GREEN。
- metadata `body/blob/end/late ack -> put(stream=0)` 向量在原测试中本已 GREEN，
  本记录仅将其作为保护性回归，不伪称为本 follow-up 的 RED。

## 4. 最终门禁与发布边界

- Java 全量：`140/140 PASS`。
- Gateway 全量：`145 passed, 5 skipped`。
- Backend 全量：`370 passed, 14 skipped`。
- 受影响 Python ruff：`PASS`；FE009 合同脚本：`PASS`；`git diff --check`：`PASS`。
- Mypy 仍有未触碰的既有基线错误：Gateway `app/poc/companion.py` 5 项；Backend
  `app/workspaces/reuse.py`、`app/workspaces/service.py`、`app/api/workspaces.py` 8 项。
- 公司 Linux/amd64 Docker Compose、真实 Windows RDP、Guacamole/guacd、5 分钟会话、
  真实上传下载和现场审计：`COMPANY_PENDING`。
- 本 follow-up 未组 ZIP/JAR/镜像，未修改 evidence/company-returned，未 merge main，
  未 push GitHub；Maven 容器使用 `--rm` 自动清理，缓存卷 `remoteops-m2` 保留。
