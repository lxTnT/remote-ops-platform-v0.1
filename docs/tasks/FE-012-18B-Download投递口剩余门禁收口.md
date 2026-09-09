# FE-012-18B：`Download` 投递口剩余门禁收口任务书

## 1. 状态与目标

- **状态**：`SCOPE_FROZEN / 18A_SOURCE_CONSOLIDATED / 18B_COMPANY_POSITIVE_OBSERVED / SOURCE_IDENTITY_PENDING / NEGATIVE_GATES_PENDING / ROLLBACK_PENDING / 18D_NOT_STARTED / NO_PACKAGE / RELEASE_BLOCKING`。
- **任务基点**：`6def9218848cab7cf5c0272560c7e9b59bb73099`。
- **决策**：[ADR-0069](../adr/ADR-0069-FE-012-Download投递口与租约下载准入.md)。
- **目标**：在一个由本整理分支构建的临时组合中，关闭租约共享区、`Download` 投递、负向安全、清理和回滚门禁；先证明是否仍存在 18B 生产缺陷，没有匹配 RED 时以证据收口，不引入猜测性代码。
- **边界**：本任务不启动 18D，不合入或推送 `main`，不生成正式 JAR/镜像集合、ZIP、Manifest 或交付包。

## 2. 已锁定事实

1. FE-012-18A Java socket/租约/代次链已按原顺序整理到本分支；相关定向测试通过，默认 Maven 相对基线只新增 6 项通过测试，既有 POC 失败集合不变。
2. FE-012-18A-FIX-01 已修复 `runuser` 丢失 transfer 补充组：Java 保持 `1001:1001`，仅保留受控 `1000` 补充组，Guacamole `/transfer` 只读。
3. 公司现场已观察到租约共享区 CRUD 和 `Download` 投递的浏览器下载、字节一致、事件/审计、清理及 RDP 存活。
4. 该证据来自混合临时候选：API 镜像与 Guacamole JAR/脚本不是同一整理提交，不能作为最终源码身份门禁。
5. 历史 `69523f0` 的“延迟创建 Download”随后被 `a9f923f` 恢复；成功 API 保留预创建。历史 `949a249` 的 Java basename 放行未进入成功运行 JAR。两者均不是本任务默认输入。

## 3. 已确认测试 seam

- backend：`prepare_lease_directory()` 的租约根、固定投递口、组权限和清理合同；
- Java：production decorated Reader/Writer、socket/租约/连接代次、方向、路径与逐流拒绝；
- 公司运行态：真实 BOTH 租约、Windows Explorer、Guacamole Shared Drive/浏览器下载事件、API/outbox/审计和清理；
- 部署：候选源码提交、JAR、API 镜像、Compose、入口脚本及回滚对象的一一对应。

新增测试只能落在上述 seam。不得用浅层 mock、数据库直接改写或只检查容器配置代替真实行为。

## 4. 强制顺序

### 4.1 源码和运行身份收敛

1. 从本任务基点工作，不合并 `codex/fe012-18-final-order-2`；逐项审查后只重放仍有证据支持的最小差异。
2. 构建临时 JAR 和 API 候选，二者绑定同一整理提交；Compose、入口脚本和运行文件哈希必须可回滚。
   已批准的 P2-003L HTTP 实现作为运行依赖整理进本分支；任务基点不是最终构建提交。必须在测试修正提交后从干净源码重新构建，不得使用被测试运行修改过的临时源码目录冒充精确提交产物。
3. 当前 VM 无活动测试租约后，才允许替换候选服务；记录重启服务集合，禁止顺带启动 18D force-recreate 试验。

**完成标准**：源码提交、JAR、API 镜像、Compose 和实际容器身份一一对应；混合候选不进入 GREEN 判定。

### 4.2 建立或证伪 18B RED

在 fresh BOTH 租约中使用合成小文件执行：

1. 租约共享区创建、写入、读取、重命名和删除；
2. 写入或移动到 `Download`，捕获浏览器下载事件并核对字节数和 SHA-256；
3. 同步核对 decorator `START/COMPLETED`、outbox `DELIVERED`、审计 `SUCCESS` 和 RDP 在线；
4. 捕获 guacd、Java 准入和服务端文件状态的同窗脱敏时间线。

若本整理分支的无新增代码候选全部通过，则 18B 没有剩余生产 RED，直接进入负向和回滚门禁。若失败，RED 必须精确命中用户症状和单一边界；只有稳定、秒级、无人值守的最小重放命令存在后才能修改生产代码。

**完成标准**：得到一个匹配现场失败的确定性 RED，或得到同一源码候选下正向合同全部通过的证伪记录。

### 4.3 最小 GREEN

仅在 4.2 得到 RED 时执行。每次只改一个 seam，并按 RED→GREEN 循环：

- 预创建投递口只有在 `FILE_OPEN_IF`/实际 RDPDR 证据证明不兼容时才调整；
- basename 特殊准入只有在 guacd 已持有文件且源项确实先消失的 RED 下才允许；
- Java 仍须绑定当前 socket、租约、连接代次和下载方向，路径型名称继续拒绝；
- 不使用 root Java、`0777`、关闭 realpath、全局允许 stream 0 或 Guacamole 可写 `/transfer`。

**完成标准**：原始 RED 与回归测试转绿，生产 diff 只覆盖被证实的单一边界。

### 4.4 负向、清理和回滚

至少验证：路径型 `file` 名称、symlink/realpath 逃逸、跨租约/跨 socket/过期代次、禁用方向、kill switch、同方向并发、Guacamole 只读挂载、异常关闭及清理。每个拒绝只终止文件流，RDP 保持在线且无越权字节。

释放租约后，合成源、投递项、浏览器下载副本和租约目录均不得残留。随后恢复候选前组件，核对身份和健康，再重新部署同一候选并复跑定向门禁。

**完成标准**：负向、清理、回滚和重部署全部有脱敏直接证据，无用户文件变化。

## 5. 本机与公司门禁

- Java 定向测试和默认 Maven 基线对照；
- backend 受影响定向测试及既有全量失败对照；
- Compose config、Bash 语法、PowerShell AST、`git diff --check`；
- Spec/Standards 双轴审查无未关闭 P0/P1/P2；
- 公司真实浏览器/RDPDR、事件/审计、负向、清理、回滚和重部署。

本机没有 Docker/Java 的项目 Windows 工作机可使用公司 VM 临时源码目录运行测试，但不得覆盖部署目录或把 VM 临时输出提交 Git。

## 6. 停止条件

### 2026-09-09 候选回归记录

- 输入：`4c342d41f4c6dc1c82ea57fe1b29d7186666a88e` 加本次 worker 测试环境隔离修正。该测试显式使用 HTTPS 时同时设置 Secure Cookie，避免继承 HTTP 容器的 `false` 值；不修改生产逻辑。
- 公司 VM 隔离测试容器、禁用网络、仅挂载临时源码，未挂载部署凭据：Backend 全量 `409 passed / 11 skipped`；Gateway 全量 `166 passed / 4 skipped / 1 failed`。
- Gateway 唯一失败为 `test_lease_pool_rejects_a_symlink_placeholder`：父目录权限检查先拒绝，未达到测试预期的 symlink 检查。基点 `5e4c901` 在同一验证镜像中复现相同失败，相关生产文件和测试文件无差异。记录为既有失败，不宣称全量 PASS，不在本任务顺带修改 POC。
- Windows 实际执行 pytest：浏览器 Origin/Nginx 校验 `21 passed`；`git diff --check` 通过。
- 以上是源码回归，不是公司浏览器验收。运行服务未替换；`SOURCE_IDENTITY_PENDING / NEGATIVE_GATES_PENDING / ROLLBACK_PENDING / 18D_NOT_STARTED` 保持不变。正式候选须从包含测试修正的干净提交重新归档构建。

- 运行候选无法绑定同一整理提交；
- RED 与公司错误层级或固定原因不一致；
- 需要历史 `949a249` 或其他路径放宽但没有源项消失证据；
- 需要修改 18D、数据库模型、guacd fork 或全局安全门禁；
- RDP 断开、审计缺失、跨租约可见、清理失败或用户文件可能受影响。

命中停止条件后只登记脱敏证据，不叠加下一候选。

## 7. 回传字段

```text
TASK_SLICE=FE-012-18B
BRANCH=codex/fe012-18-ordered-company
TASK_BASE=6def9218848cab7cf5c0272560c7e9b59bb73099
IMPLEMENTATION_COMMIT=<NONE或40位SHA>
SOURCE_IDENTITY=PASS|FAIL
RED_RESULT=REPRODUCED|DISPROVED|PENDING
TARGETED_GREEN=PASS|FAIL|NOT_REQUIRED
FULL_REGRESSION=PASS|FAIL|BASELINE_FAILURES_ONLY
ROOT_CRUD=PASS|FAIL|PENDING
DOWNLOAD_DROP_ZONE=PASS|FAIL|PENDING
DECORATOR_AUDIT=PASS|FAIL|PENDING
NEGATIVE_GATES=PASS|FAIL|PENDING
CLEANUP=PASS|FAIL|PENDING
ROLLBACK_REDEPLOY=PASS|FAIL|PENDING
SPEC_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
STANDARDS_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
UNRESOLVED=<NONE或脱敏问题>
SLICE_RESULT=LOCAL_PASS|COMPANY_PASS|COMPANY_FAIL|BLOCKED
```

18B `COMPANY_PASS` 后才允许冻结 18D 现场执行任务；本任务完成仍不授权主线合并、推送或正式组包。
