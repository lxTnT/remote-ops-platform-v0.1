# FE-012-18A-FIX-01：Guacamole 降权后补充组权限修复任务书

## 1. 任务状态与目标

- **任务类型**：FE-012-18A 公司运行时根因修复；不是发布或正式交付包任务。
- **状态**：`SCOPE_FROZEN / ROOT_CAUSE_RUNTIME_CONFIRMED / IMPLEMENTED / COMPANY_VALIDATED / NO_PACKAGE / RELEASE_BLOCKING`。
- **上游任务**：[FE-012-18](FE-012-18-16A-16D公司证据修复闭环.md)。本任务只修复 Shared Drive 菜单下载命中的 Guacamole Java 文件系统读取权限。
- **执行顺序**：本任务属于 18A，必须先完成 RED→GREEN、双轴审查、公司验证和回滚；完成前不得启动新的 18B/18D 工作。
- **目标**：Guacamole Java/Tomcat 进程在保持非 root、`/transfer` 只读和租约目录 `root:<受控GID>/0770` 的条件下，保留受控补充组并能对租约内现有下载源执行 `stat/realpath/read` 证明；Shared Drive 菜单下载随后取得浏览器字节、审计和 RDP 存活证据。
- **发布边界**：只允许原子源码修改和临时公司验证候选；不得合入或推送 `main`，不得生成正式 ZIP、正式镜像集合、发布 Manifest 或正式交付包。

开发前登记：

```text
CHANGE_CLASS=RC-CRITICAL
CHANGED_MODULES=Guacamole受控入口脚本；Compose运行身份合同；Ubuntu运行态校验与对应测试；本任务文档
CHANGED_INTERFACES=Guacamole Java进程的补充组与只读transfer访问合同；无对外HTTP或业务数据模型变化
RUNTIME_ARTIFACTS=Guacamole入口脚本临时候选；现有Guacamole扩展JAR、API、Gateway、guacd保持基线
COMPANY_REVALIDATION=TARGETED_18A_PLUS_TRANSFER_IDENTITY_NEGATIVE_GATES
ESCALATION_REASON=触碰生产容器降权、补充组、租约目录读取和文件传输安全边界
ALLOWED_DIRECTORIES=deploy/p2-003/scripts/guacamole-entrypoint.sh；deploy/p2-003/docker-compose.yml；deploy/p2-003/scripts/ubuntu-validate.sh；直接相关测试；本任务与必要状态文档
```

## 2. 已确认根因

### 2.1 公司运行时证据

2026-09-09 对当前公司栈执行只读检查，结果如下：

```text
GUACAMOLE_CONTAINER_CONFIG_USER=0:0
GUACAMOLE_CONTAINER_GROUP_ADD=1000
GUACAMOLE_JAVA_UID=1001
GUACAMOLE_JAVA_GID=1001
GUACAMOLE_JAVA_GROUPS=1001
LEASE_DIRECTORY_MODE=0:1000:0770
JAVA_LEASE_TRAVERSE_WITH_CURRENT_GROUPS=FAIL
JAVA_LEASE_READ_WITH_CURRENT_GROUPS=FAIL
JAVA_LEASE_TRAVERSE_WITH_SUPPLEMENTARY_GID_1000=PASS
```

现有 Compose 给 Guacamole 容器声明了补充组 `1000`，但受控入口脚本以 root 完成 Secret 准备后，通过 `runuser --user guacamole` 启动官方入口。实际 Java/Tomcat 进程只保留 `1001:1001`，Docker 注入的补充组 `1000` 在二次降权时丢失。

租约目录由 backend 按 `root:1000/0770` 创建；guacd 以 `1000:1000` 运行，因此 Windows RDPDR 可以看见和操作租约文件。Guacamole Java 扩展以 `1001:1001` 运行，无法遍历租约目录，也无法证明其中现有文件。

### 2.2 与公司错误的因果对应

Shared Drive 菜单下载的 server `body` 会进入 `LeaseTransferPathResolver.resolveDownload()`，逐段检查现有源文件并执行 realpath/租约边界证明。Java 进程缺少目录执行权限时，现有文件检查失败，解释器将该流拒绝为固定原因 `FILE_TRANSFER_PATH_UNAVAILABLE`；拒绝只终止文件流，因此浏览器无下载而 RDP 继续在线。

这也解释了此前的不对称现象：真实文件 I/O 由具备 GID `1000` 的 guacd 执行，RDPDR 与部分上传路径可以正常工作；Shared Drive 菜单下载还要求 Java 扩展读取并证明现有源文件，故在 Java 权限边界失败。

### 2.3 既有验证缺口

- FE-012-17 的 UID/GID 证据证明了 guacd 写入身份和 transfer 挂载，不等于证明 Guacamole Java 进程能读取租约目录。
- `ubuntu-validate.sh` 当前只检查 Docker `HostConfig.GroupAdd` 含 `1000`，没有检查实际 Java/Tomcat 进程的 `/proc/<pid>/status`，因此产生配置层假绿。
- 本机 Java 测试使用当前测试用户拥有的临时目录，没有复现 Linux `1001` 读取 `root:1000/0770` 的数字权限隔离。
- 已撤回的重复根分隔符候选在本机命中 `FILE_TRANSFER_FILENAME_INVALID`，与公司 `FILE_TRANSFER_PATH_UNAVAILABLE` 不同，不得复用为本任务修复。

## 3. 范围与非目标

### 3.1 范围内

- 修复受控入口脚本的降权方式，使官方 Guacamole Java 进程以 UID/GID `1001:1001` 运行时保留唯一受控 transfer 补充组；
- 使 transfer GID 的来源与 Compose/backend 目录 GID 合同一致，并在启动前 fail-closed 校验组存在、目标用户存在和参数为批准值；
- 将 Ubuntu 校验从“配置包含 GroupAdd”提升为“实际 Java 进程 Groups 包含受控 GID”；
- 增加 Linux 权限 RED/GREEN、错误 GID、组不存在、补充组丢失和只读挂载回归；
- 用临时 Guacamole-only 候选完成公司 Shared Drive 菜单下载及回滚验证。

### 3.2 非目标

- 修改 `LeaseTransferInterpreter`、`LeaseTransferPathResolver`、流身份、路径归一化或审计业务语义；
- 修改 guacd 1.6.0、Windows RDPDR、API、Gateway、数据库或 18D 容器收敛；
- 将 Guacamole 改为 root 运行，或把租约目录改为 `0777`、对所有用户可读；
- 把 `/transfer` 改为 Guacamole 可写，改变 guacd 的唯一协议写入职责；
- 合并主线、发布冻结、正式组包或扩大到其他 FE-012 分片。

若 GREEN 必须修改上述非目标模块，停止实现并先更新范围/决策；不得静默扩大修改面。

## 4. 强制执行顺序

### 4.1 工作区和基线锁定

1. 读取 `AGENTS.md`、本任务书、FE-012-18 总任务书和公司交接说明。
2. 记录实现分支、clean task base、入口脚本 SHA、Compose SHA、运行 Guacamole 容器/镜像/JAR SHA 和当前 Java UID/GID/Groups。
3. 当前工作树如有其他未提交修改，使用独立 worktree/分支实施本任务，不覆盖或夹带现有 18B/Java/backend 修改。
4. 确认公司当前无活动测试 RDP 后再安排任何 Guacamole 重启；本机写任务和测试不需要重启公司服务。

**完成标准**：基线身份可一一对应；本任务 diff 不包含来源不明修改、真实 IP、租约 ID、账号、Token、Cookie、文件名或业务数据。

### 4.2 建立权限 RED

必须先得到以下三个可重复 RED，且失败点与公司 `FILE_TRANSFER_PATH_UNAVAILABLE` 的权限前置条件一致：

1. **进程身份 RED**：现有入口启动后的 Java/Tomcat `/proc/<pid>/status` 中 `Groups` 不含受控 transfer GID。
2. **目录访问 RED**：构造一次性测试目录 `root:<受控GID>/0770` 和现有小文件；以现有 `runuser --user guacamole` 身份执行目录 traverse/read，稳定失败。
3. **校验器 RED**：构造“Docker GroupAdd 正确、实际 Java Groups 缺失”的容器检查输入，证明现有校验错误通过，新断言应失败。

RED 使用临时目录或专用测试容器，不写生产 transfer 卷，不依赖真实文件名。每个 RED 必须记录命令、退出码和固定断言。

**完成标准**：至少一条秒级、确定性、无人值守命令同时证明“现有降权丢组”和“0770 租约文件不可证明”；仅做静态文本匹配不满足本门禁。

### 4.3 最小 GREEN

优先修复受控入口脚本：在读取 Secret、复制受控文件和解析组身份完成后，以非 root `guacamole` 用户启动官方入口，并显式保留唯一批准的 transfer 补充组。实现必须满足：

- Java/Tomcat 的 UID/GID 仍为 `1001:1001`；
- 实际 `Groups` 包含受控 transfer GID，且不引入额外特权组；
- 组名/数字映射在 Secret export 之前完成；Secret 不进入命令行、日志、宿主写入或额外 helper 子进程；
- 受控 GID 缺失、映射歧义、用户缺失或降权失败时容器启动失败；
- `/transfer` 对 Guacamole 保持只读，guacd 保持 `1000:1000` 和读写；
- 租约目录保持 `root:<受控GID>/0770`，不改变 backend 所有权合同。

同步修改 `ubuntu-validate.sh`：保留 Compose/HostConfig 检查，同时新增实际 Java/Tomcat 进程 UID/GID/Groups 和租约目录访问检查。校验器不得通过 `docker exec` 默认 root 身份代替真实 Java 进程身份。

**完成标准**：三个 RED 全部转绿；生产 diff 只覆盖入口身份传播、运行态校验及其直接测试。

### 4.4 本机与公司前置门禁

至少执行：

1. `bash -n deploy/p2-003/scripts/guacamole-entrypoint.sh`；
2. `bash -n deploy/p2-003/scripts/ubuntu-validate.sh`；
3. 入口脚本 Secret/降权/信号转发合同测试；
4. Ubuntu validator 正负合同测试；
5. `docker compose ... config`，确认 Guacamole `/transfer:ro`、guacd `/transfer:rw` 和受控 GroupAdd；
6. Linux 临时目录权限 RED→GREEN，覆盖错误 GID、缺组和无额外写权限；
7. 直接受影响的 FE-012 部署/validator 回归；
8. `git diff --check`；
9. Spec 审查与 Standards 审查，无未关闭 P0/P1/P2。

没有 Docker/Linux 运行时的 Windows 本机只能完成静态和合同检查；真实 UID/GID/Groups、目录权限和进程检查必须在公司 Ubuntu VM 完成，状态分别记录，不得合并成“全量 PASS”。

### 4.5 公司临时候选验证

1. 确认测试租约已释放，备份当前入口脚本并记录 SHA；记录当前 Guacamole JAR SHA，JAR 本任务不得改变。
2. 安装临时入口脚本候选，只重启 Guacamole；API、Gateway、guacd 不重启、不 force-recreate。
3. 启动后立即核对 Java/Tomcat UID/GID/Groups、Guacamole `/transfer` 只读、guacd `/transfer` 读写、两容器使用同一受控卷。
4. 申请新鲜 BOTH 测试租约；记录租约目录数值权限，确认 Java 身份可 traverse/read、不可通过 Guacamole 写入 transfer 挂载。
5. 在 Shared Drive 根目录使用合成小文件执行菜单第二次点击/双击，捕获浏览器下载事件并核对字节数和 SHA-256。
6. 核对 decorator `DOWNLOAD START/COMPLETED`、outbox `DELIVERED`、审计 `SUCCESS` 和 RDP 会话在线。
7. 执行下载关闭或非本租约目标的负向门禁，确认逐流拒绝、RDP 存活且没有越权文件内容。
8. 释放测试租约，核对合成文件和投递口无遗留；只保存脱敏结果。

首次失败即停止并保存脱敏时间线，不叠加路径、Java 协议、目录模式或 API 变量。

**完成标准**：公司真实栈的权限身份、浏览器字节、事件/审计、负向门禁、清理和 RDP 存活全部有直接证据。

本轮执行结果（2026-09-09，脱敏）：

- RED 已在基线入口和一次性容器权限探针中复现：Java 实际组缺少受控 transfer GID，`root:<GID>/0770` 目录的当前身份访问失败，显式补充组访问成功；校验器旧合同的假绿也已由本机 RED 固化。
- 候选只重启 Guacamole；API、Gateway、guacd 和数据库未重启。候选实际 Java/Tomcat 身份为 `1001:1001`，实际组集合为 `1000 1001`；Guacamole `/transfer` 为只读、guacd 为读写且使用同一卷；候选权限探针通过。
- Shared Drive 菜单下载已捕获浏览器下载事件，下载字节数与合成源文件 SHA-256 一致；服务端核对到 `DOWNLOAD/COMPLETED`、字节数、decorator 两阶段 `DELIVERED`、审计两阶段 `SUCCESS`，下载期间 RDP 保持在线。
- 负向门禁通过：无效 transfer GID 和缺失 `guacamole` 用户的临时容器均 fail-closed；Guacamole 身份对只读 `/transfer` 的写入失败；既有跨租约、symlink/realpath、关闭和路径遍历回归覆盖未改动的 Java 协议/JAR。
- 回滚门禁通过：恢复基线入口后 Java 组回到 `1001`，当前身份目录访问按预期失败，显式补充组访问成功；随后已重新安装候选并再次通过候选探针。回滚验证临时目录和测试脚本已删除。
- 测试租约、RDP 会话、合成文件和本机下载副本均已清理；服务端对应租约状态为 `RELEASED`，租约目录和合成文件不存在。
- `ubuntu-validate.sh` 全量执行在既有的“API runtime image revision differs from Manifest source commit”镜像来源门禁处停止；该栈的既有混合镜像来源未由本任务修改，故记录为 `BASELINE_FAILURES_ONLY`，不覆盖本任务的直接候选证据。

## 5. 验收矩阵

| ID | 验收项 | 自动化/静态 | 公司真实栈 |
| --- | --- | --- | --- |
| PERM-R01 | 现有降权后 Java Groups 缺少 transfer GID，目录访问 RED | REQUIRED | CONFIRMED |
| PERM-R02 | 配置 GroupAdd 正确但实际进程缺组时 validator RED | REQUIRED | CONFIRMED（现有 validator 缺口） |
| PERM-G01 | Java/Tomcat 保持非 root 且实际 Groups 仅增加批准 transfer GID | REQUIRED | PASS |
| PERM-G02 | Java 身份可遍历/读取 `root:<GID>/0770` 租约现有文件 | REQUIRED | PASS |
| PERM-G03 | Guacamole `/transfer` 只读、guacd `/transfer` 读写且卷来源一致 | REQUIRED | PASS |
| PERM-G04 | Shared Drive 菜单下载产生浏览器文件且 SHA-256 一致 | fixture/contract | PASS |
| PERM-G05 | decorator、outbox、审计完整，RDP 会话保持在线 | regression | PASS |
| PERM-N01 | 错误/缺失 GID、补充组丢失、用户缺失均 fail-closed | REQUIRED | PASS |
| PERM-N02 | Guacamole 无 transfer 写权限，不扩大到 `0777` 或 root 运行 | REQUIRED | PASS |
| PERM-N03 | 跨租约、symlink/realpath、下载关闭和路径遍历继续拒绝 | regression | PASS |
| PERM-B01 | 候选/基线脚本 SHA、运行身份和回滚对象一致 | REQUIRED | PASS |
| PERM-C01 | 测试租约释放、合成文件清理、用户文件未改变 | N/A | PASS |

所有 `PERM-G*`、`PERM-N*`、`PERM-B01` 和 `PERM-C01` 均通过后，才能把本任务标记为 `COMPANY_PASS`；仅看到 Java Groups 含 `1000` 不能代替浏览器下载闭环。

## 6. 回滚与停止条件

回滚顺序：停止新的测试租约 → 释放活动测试 RDP → 恢复变更前入口脚本并校验 SHA → 重启 Guacamole → 核对基线 JAR 未变、容器健康和诊断默认关闭 → 记录回滚后的实际 Java 身份。API、Gateway、guacd 和数据库不在本任务回滚范围。

命中以下任一条件立即停止：

- 实际 Java/Tomcat 进程身份无法唯一定位；
- 修复需要 root Java、`0777`、Guacamole 可写 transfer 卷或额外特权组；
- Secret 出现在命令行、环境转储、日志或宿主临时文件；
- RED 不能证明补充组丢失与 `0770` 目录访问失败；
- 补组后 Java 目录访问仍失败，或公司错误仍为 `FILE_TRANSFER_PATH_UNAVAILABLE`；
- 需要修改 Java 协议、API/Gateway、guacd 或 18D 才能继续；
- RDP 异常断开、跨租约可见、审计缺失、清理失败或用户文件可能受影响；
- 无法恢复变更前入口脚本和运行身份。

停止后状态改为 `EVIDENCE_INSUFFICIENT` 或 `BLOCKED_SCOPE_DECISION`，不得继续叠加猜测性修复。

## 7. 提交与回传

实现必须使用独立分支/worktree，保持原子提交：

1. RED 与 validator 缺口测试；
2. 入口脚本和运行态校验最小修复；
3. 必要的任务状态与本地知识库镜像收口。

不得提交 `evidence/`、`.agents/`、`skills-lock.json`、真实配置、凭据、原始日志或业务数据。不得合并或推送 `main`，是否推送功能分支由项目经理另行确认。

完成后按以下字段回传：

```text
TASK_SLICE=FE-012-18A-FIX-01
BRANCH=<独立功能分支>
TASK_BASE=<40位SHA>
IMPLEMENTATION_COMMIT=<40位SHA>
CHANGED_FILES=<脱敏相对路径>
PROCESS_IDENTITY_RED=PASS|FAIL
DIRECTORY_ACCESS_RED=PASS|FAIL
VALIDATOR_RED=PASS|FAIL
TARGETED_GREEN=PASS|FAIL
FULL_REGRESSION=PASS|FAIL|BASELINE_FAILURES_ONLY
JAVA_UID_GID_GROUPS=PASS|FAIL
TRANSFER_MOUNT_CONTRACT=PASS|FAIL
SHARED_DRIVE_MENU_DOWNLOAD=PASS|FAIL|PENDING
DECORATOR_AUDIT=PASS|FAIL|PENDING
NEGATIVE_GATES=PASS|FAIL|PENDING
CLEANUP=PASS|FAIL|PENDING
ROLLBACK=PASS|FAIL|PENDING
SPEC_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
STANDARDS_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
UNRESOLVED=<NONE或脱敏问题>
SLICE_RESULT=LOCAL_PASS|COMPANY_PASS|COMPANY_FAIL|BLOCKED
```

本轮回传记录（2026-09-09）：

```text
TASK_SLICE=FE-012-18A-FIX-01
BRANCH=codex/fe012-18-repair
TASK_BASE=33da2ba0f9aa70910fae8a22ad39cd8969c339e2
IMPLEMENTATION_COMMIT=9442ef5c399ae3f91c4b078ecc01b38808a2b167
CHANGED_FILES=deploy/p2-003/docker-compose.yml; deploy/p2-003/scripts/guacamole-entrypoint.sh; deploy/p2-003/scripts/ubuntu-validate.sh; tools/test-fe012-18a-supplemental-group.sh; tools/test-p2-003h-guacamole-runtime.ps1; tools/test-p2-003h-runtime.ps1
PROCESS_IDENTITY_RED=PASS
DIRECTORY_ACCESS_RED=PASS
VALIDATOR_RED=PASS
TARGETED_GREEN=PASS
FULL_REGRESSION=BASELINE_FAILURES_ONLY
JAVA_UID_GID_GROUPS=PASS
TRANSFER_MOUNT_CONTRACT=PASS
SHARED_DRIVE_MENU_DOWNLOAD=PASS
DECORATOR_AUDIT=PASS
NEGATIVE_GATES=PASS
CLEANUP=PASS
ROLLBACK=PASS
SPEC_REVIEW=P0:0/P1:0/P2:0/P3:0
STANDARDS_REVIEW=P0:0/P1:0/P2:0/P3:0
UNRESOLVED=ubuntu-validate 全量执行被既有混合镜像来源门禁阻断；本任务未修改 API、Gateway、guacd、数据库或镜像来源。
SLICE_RESULT=COMPANY_PASS
```

## 8. 完成定义与后续顺序

本任务只有在权限 RED→GREEN、受影响回归、双轴审查、公司 Shared Drive 菜单下载、负向门禁、清理和回滚全部通过后才完成。完成后先更新 FE-012-18A/FE-012-18 状态，再由项目经理决定是否继续 18B 剩余门禁；18A、18B 均闭合且获得确认后才能启动 18D。

本任务完成不授权合并或推送 `main`，也不授权生成正式交付包。正式制品必须等待 FE-012-18 全部切片关闭后的独立发布冻结任务。
