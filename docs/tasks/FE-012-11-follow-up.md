# FE-012-11 follow-up：RDPDR 共享名 ASCII 合同实现记录

## 1. 状态与边界

- **状态**：`LOCAL_IMPLEMENTED / REVIEW_PASS / MAIN_INTEGRATED / COMPANY_PENDING`
- **任务书**：`FE-012-11-v0.9.0-r3-RDPDR共享名兼容性修复.md`
- **执行基线**：`25418b843e06350f1c8d5132ecb8cae3e5fd0623`
- **适用分支**：`codex/fe012-11-rdpdr-drive-name`
- **实现提交**：`eba1b75` → `358bd5c` → `6d2902f`；已快进合并本地 `main`，集成 SHA 为
  `6d2902ff9fb84bd6560ac45eec15a8848ee300ea`
- **目标**：生产路径统一使用精确 ASCII `RemoteOps-Files`，旧中文、空值、控制字符、空白伪装和任意漂移值 fail-closed
- **未执行**：未组 ZIP/JAR/镜像，未修改 `evidence/`，未 push，未连接公司 Windows/RDPDR 环境

本次只触及 FE-012-11 允许的 backend/Gateway/生产 Java 合同及直接回归测试，并携带
FE-012-10 的 stream=0 与业务 `transfer_id`、外来流存活/审计回归；POC-only companion、
历史 POC 测试、Compose、挂载、权限、方向、租约/审计状态机、前端和发布脚本未修改。

## 2. 实现内容

1. backend `DRIVE_NAME` 改为 `RemoteOps-Files`，两个 Guacamole 生产响应模型精确校验该值。
2. Gateway 增加跨响应模型的批准值合同；HTTP ControlClient 对缺失或非法 transfer 合同统一
   返回 `CONTROL_API_VERSION_MISMATCH`（503），不以本地默认掩盖实际 HTTP 缺失/错误字段。
   In-process legacy test double 仍使用安全的 `NO_FILE` 方向默认，不启用传输能力。
3. Gateway service 与 Java `LeaseDrivePolicy`/`RedeemResult` 使用同一精确 ASCII 值；Java
   不再 trim 输入，非打印 ASCII 或非批准值直接抛 `IllegalArgumentException`。
4. 新增 backend/Gateway/Java 跨层合同测试，覆盖四种方向、opaque drive-path、disabled policy、
   旧中文/空值/控制字符/前后空白/任意盘名边界；生产 stream epoch 回归中的盘名同步为新合同。

## 3. TDD 与验证记录

### 3.1 RED

在生产修复前执行新增定向合同测试：

```text
backend: 5 failed (旧中文输出与非法值未被拒绝)
gateway: 5 failed (旧中文默认与非法值未被拒绝)
Java: 主机无 mvn，先记录为未执行；随后用 Maven 容器复跑
```

失败均来自当前基线的非 ASCII/宽松值，未通过修改断言或吞异常绕过。

### 3.2 GREEN 与全量门禁

```text
backend FE-012-11: 9 passed, 1 warning
gateway FE-012-11: 5 passed
Java Maven container (maven:3.9-eclipse-temurin-8): 145 passed, 0 failed, 0 skipped
gateway full pytest: 150 passed, 5 skipped, 1 warning
backend full pytest: 379 passed, 14 skipped, 5 warnings
gateway affected ruff: PASS
backend affected ruff: PASS
FE-009 contract script: PASS
git diff --check: PASS
```

Java 测试使用 Docker Maven 容器执行了 `mvn test`，没有执行 `package`，因此不产生正式
交付 JAR。Gateway mypy 保留既有基线错误 5 个，均在 `app/poc/companion.py`；backend
mypy 保留既有基线错误 8 个，均在 `app/workspaces/reuse.py`、`app/workspaces/service.py`
和 `app/api/workspaces.py`。本次新增的生产合同变更未引入新的 mypy 错误。

### 3.3 Standards 复审修正

复审发现生产 `LeaseTransferStreamEpochTest` 中有 7 处散落的批准值字面量，违反任务书
§8 的唯一常量约束。已将这 7 处改为复用生产 seam `LeaseDrivePolicy.DEFAULT_DRIVE_NAME`；
`LeaseDrivePolicyContractTest` 仍保留独立的 `RemoteOps-Files` 期望值，避免合同测试与实现
自比。该修正不改变生产行为，仅收敛测试的常量来源。

复审后的回归结果：

```text
LeaseTransferStreamEpochTest: 7 passed, 0 failed
Java full Maven test: 145 passed, 0 failed, 0 skipped
git diff --check: PASS
```

### 3.4 Spec 复审 P2 覆盖补强

复审指出原合同测试没有直接走 Gateway `ControlClient` 的公共 HTTP seam，也没有一个单一
入口同时核对 backend、Gateway 和生产 Java 的批准常量。未改变生产逻辑，补充测试现在用
受控 JSON response opener 逐项覆盖 `authorize` 与 `transfer_policy`：缺失、旧中文、任意
漂移和控制字符值均必须转换为 `CONTROL_API_VERSION_MISMATCH`/503；另增加 AST/源码合同
检查，独立核对三层常量均为 `RemoteOps-Files` 且批准值为可打印 ASCII。

这是对已在 `eba1b752` 修复的 fail-closed 行为补齐公共 seam 证据，属于 test-only 的覆盖
修正；当前生产实现已正确时该补测基线直接 GREEN，不虚构额外生产 RED。

复审后的实际结果：

```text
FE-012-11 Gateway contract tests: 14 passed, 0 failed
Gateway full pytest: 159 passed, 5 skipped, 1 warning
Java full Maven test: 145 passed, 0 failed, 0 skipped
Gateway affected ruff + format: PASS
git diff --check: PASS
```

## 4. 公司验证待办

本机结果仅为 `LOCAL_PASS`，不能证明 Windows RDPDR。主线整合后仍须从新的冻结 SHA 生成候选包，
公司侧执行任务书 §6.2：BOTH 下确认 `\\tsclient` 共享名精确为 `RemoteOps-Files` 并完成
open/read/write；UPLOAD_ONLY 下完成 open/read，向共享写回文件按下载方向安全拒绝且隧道存活；
随后复验 transfer audit 配对、清理和复用。ASCII 名完整但 BOTH 下 open/read/write 仍失败时，H1
即被证伪，不得在本任务内继续修改 Compose、权限、Windows 策略或 FreeRDP 参数。

## 5. 交接

- 实现与 follow-up 提交 SHA：代码提交链为 `eba1b75`、`358bd5c`、`6d2902f`；主线集成 SHA
  为 `6d2902ff9fb84bd6560ac45eec15a8848ee300ea`。提交只包含上述 11 个实现/测试文件及本记录。
- 工作树在每次提交后应保持 clean；PACKAGE 与 COMPANY 均为 `PENDING`，
  `ROLLBACK_TARGET=BLOCKED` 不因本任务自动解除。
