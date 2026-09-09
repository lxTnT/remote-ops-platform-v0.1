# FE-012-18D：API 容器替换收敛任务书

## 1. 状态与边界

- **状态**：`COMPANY_PASS / RED_DISPROVED / REVIEW_PASS / 18A_PASS / 18B_PASS / NO_PACKAGE / RELEASE_BLOCKING`。
- **任务基点**：`d7eb6ec8d839eaf76899566312a7b68a6d48bc8b`。
- **上游约束**：[FE-012-18 总任务书](FE-012-18-16A-16D公司证据修复闭环.md)和[公司工作机交接说明](../development/FE-012-18-公司工作机Codex开发交接说明.md)。
- **目标**：用真实 Compose 和同一活动 RDP 租约建立 API 替换的分层 RED；只在 RED 命中 Gateway→API 收敛边界时做最小修复，并证明恢复有界、失败期间 fail-closed、既有 RDP 不被误杀。
- **发布边界**：本任务只产生源码、测试、临时验证镜像和脱敏台账；不合并或推送 `main`，不生成正式 JAR、镜像集合、ZIP、Manifest、tag 或交付包。

```text
CHANGE_CLASS=RC-CRITICAL
CHANGED_MODULES=Gateway控制API客户端、Guacamole状态监控合同、Compose诊断脚本、任务与项目台账
CHANGED_INTERFACES=Gateway到API的DNS/TLS/health/transfer-status收敛合同、既有租约状态轮询与临时503语义
RUNTIME_ARTIFACTS=临时Gateway镜像与真实Compose API force-recreate验证；不生成正式制品
COMPANY_REVALIDATION=FULL
ESCALATION_REASON=涉及活动RDP租约、容器代次、内部DNS/TLS、健康检查、503和故障恢复
```

## 2. 已知事实

1. 历史 r4 回传曾出现 API 恢复后约 6.5 分钟、48 次 transfer-status 失败；它只证明症状，没有证明根因。
2. FE-012-17 的 8 秒和 51 秒观察没有复现该长尾；API force-recreate 曾观察到约 27 秒的 DNS/health/container-generation 窗口。
3. 当前 Gateway `ControlClient` 每次请求建立窄 HTTP 调用并把网络/TLS/5xx 统一映射为有界 `CONTROL_API_UNAVAILABLE/503`；是否存在恢复后旧 DNS/IP 或连接滞留，必须由真实运行时间线决定。
4. 旧 6.5 分钟长尾保持 `PENDING`。本任务最多关闭可重放的 force-recreate/8 秒/51 秒场景；没有同等长尾证据时不得把历史问题写成已解决。

## 3. 顺序执行

### 3.1 冻结 RED 输入

1. 确认工作分支基于任务基点且工作树只包含本任务变更；记录运行 API/Gateway 镜像 ID、容器代次摘要和 restart count。
2. 确认没有遗留测试租约；申请 fresh `BOTH` 租约并连接 RDP，在根共享区创建一个合成小文件以证明会话可交互，不启动文件传输。
3. 开启既有脱敏 `STATUS_POLL` 诊断，只记录租约摘要、HMAC 后的 DNS/IP、容器代次摘要、health、HTTP 状态和相对时间；不记录实际 IP、URL、租约、ticket、Cookie、Secret 或文件名。

**完成标准**：同一活动 RDP 的基线 transfer-status 连续 3 次为健康，API/Gateway 容器身份和观察起点已记录，诊断输出不含敏感原值。

### 3.2 真实 force-recreate RED

1. 观察循环启动后，只对 `api` 执行一次使用当前精确镜像的 Compose `--force-recreate --no-deps`；Gateway、Guacamole、guacd、数据库和 RDP VM 不重启。
2. 每 2 秒记录 API container state/health、Gateway 内 DNS 摘要、Gateway→API `/health`、Gateway transfer-status、API control route 和 Java `STATUS_POLL` 状态转换。
3. 记录 API 新容器首次 running、首次 healthy、Gateway 首次恢复、Java 首次恢复和连续 3 次稳定健康的相对时间；确认 DNS 摘要最终只对应当前 API 容器。
4. 在观察窗口内持续确认 RDP 画面可交互，租约未进入终态，合成文件仍可读取。

RED 定义：满足任一项即命中：

- API 已 healthy 后，Gateway→API health 或 transfer-status 连续 3 个 2 秒采样仍失败；
- API force-recreate 后 60 秒内不能形成连续 3 次端到端健康；
- 恢复后仍命中旧 DNS 摘要/旧容器，或必须重启 Gateway/Guacamole 才恢复；
- 故障期间误报 200/允许传输，或杀死既有 RDP/租约。

**完成标准**：得到一条命中上述定义且可重复的分层 RED，或得到当前候选在同一活动租约下全部不命中的 `RED_DISPROVED` 记录。单次 503 或 API 尚未 healthy 期间的失败不是 RED。

### 3.3 8 秒与 51 秒对照

在同一脚本合同下分别让 API 停止 8 秒和 51 秒后启动；每轮前必须恢复连续 3 次健康，轮后使用与 3.2 相同的 post-healthy 和 60 秒预算。每轮只改变停机时长，RDP 和 Gateway 保持原代次。

**完成标准**：两轮均形成完整时间线；失败必须明确归属 API 未就绪、DNS、TLS、Gateway route、API route 或 Java monitor，不用总耗时替代分层归因。

### 3.4 最小 GREEN

只有 3.2 或 3.3 命中 RED 才修改生产代码。首选 seam 是 Gateway 控制客户端的单次请求连接/DNS 生命周期；修复必须保持每次调用的既有 timeout、TLS CA、拒绝 redirect、错误码和 fail-closed 语义。允许有界重建一次请求资源；不增加无限循环、后台常驻重试、全局 DNS 绕过、TLS 降级、Gateway 自动重启或 5xx→200 转换。

先写确定性测试重放“旧目标失败、API 新目标健康、下一次调用必须命中新目标”；再做最小实现并复跑原 RED。若 RED 被证伪，本节结果为 `NOT_REQUIRED`，不得提交猜测性生产改动。

**完成标准**：原 RED 转绿且负向合同保持；生产 diff 只覆盖被证实的连接收敛 seam。

### 3.5 回归、回滚与清理

1. 运行 Gateway 定向/全量测试、相关 Java monitor 测试、诊断脚本合同、Compose config、Shell/PowerShell 语法和 `git diff --check`；既有失败必须与基线逐项对照。
2. 若部署了临时修复镜像，先恢复任务前 Gateway 镜像并复核身份/健康，再重新部署同一修复候选复跑定向门禁；只重启实际变化的服务。
3. 断开并释放测试租约，确认 `RELEASED`、`DIRECTORY_CLEANED`、工作空间可复用；删除精确合成文件和临时诊断输出，不触碰用户文件。
4. Spec/Standards 双轴审查必须无未关闭 P0/P1/P2；P3 必须明确登记处置。

**完成标准**：回归、回滚/重部署、租约释放和清理均有脱敏证据，工作树只剩本任务可审查变更。

## 4. 公司执行结果（2026-09-09）

### 4.1 分层时间线

- fresh `BOTH` 租约连接真实 Windows RDP；共享根目录可交互，并成功读回 8 字节合成文本。API、Gateway 初始均为 healthy，restart count 为 0，基线连续 3 次端到端健康。
- API `--force-recreate --no-deps` 后容器代次变化，Gateway 与 Guacamole 代次不变。API 首次 healthy 后约 `7270 ms` 形成连续 3 次端到端健康；从首次故障样本到稳定健康约 `14640 ms`。Java `STATUS_POLL` 明确记录 `TRANSFER_STATUS_UNAVAILABLE → TRANSFER_STATUS_HEALTHY`，Gateway route 为 `503 → 200`，API route 恢复为 200。
- 8 秒停止对照中，API 首次 healthy 后约 `7400 ms` 形成连续 3 次健康；Java/Gateway/API 依次形成 `FAILED/503/无 API route → SUCCESS/200/200`，RDP 未断开。
- 51 秒停止对照中，计划停机窗口内持续 fail-closed；API 首次 healthy 后约 `7300 ms` 形成连续 3 次健康。从首次失败到稳定约 `70700 ms`，其中包含计划内 51 秒停机，不能用该总时长替代 post-health 判定。Java 状态从失败恢复为健康，Gateway/API route 回到 200，RDP 未断开。
- 三轮中 DNS 摘要在各自观察窗口内稳定；Compose 复用了 API 网络地址，但旧容器已被替换且恢复不依赖 Gateway/Guacamole 重启，因此没有旧目标滞留。故障期间没有误报成功或允许传输。

观察器以 2 秒为采样周期；下表保留可审计的状态转换点，转换点之间的采样保持上一状态。`A/B` 是本轮观察器生成的容器代次摘要，不是原始容器 ID；Gateway 和诊断期 Guacamole 在三轮内始终保持各自同一代次。Gateway→API health 是从 Gateway 网络命名空间独立请求 `/health` 的结果，不以 API 容器 healthcheck 代替。

| 场景 / 相对时间 | API state/health | Gateway DNS/代次 | Gateway→API health | Gateway transfer-status | API control route | Java `STATUS_POLL` | RDP |
| --- | --- | --- | --- | --- | --- | --- | --- |
| force / T+21770 ms | 新代次 B starting | 地址摘要稳定；Gateway A 不变 | unavailable | 503 | unavailable | `FAILED / TRANSFER_STATUS_UNAVAILABLE` | 在线可交互 |
| force / T+29140 ms | B healthy | 同上 | 200 | 恢复采样开始 | 200 | 恢复采样开始 | 在线可交互 |
| force / T+36410 ms | B healthy | 同上 | 连续 3 次 200 | 连续 3 次 200 | 连续 3 次 200 | `SUCCESS / TRANSFER_STATUS_HEALTHY` | 在线可交互 |
| stop-8s / T+17790 ms | stopped/missing | 地址无旧目标命中；Gateway A 不变 | unavailable | 503 | unavailable | `FAILED / TRANSFER_STATUS_UNAVAILABLE` | 在线可交互 |
| stop-8s / T+35470 ms | 当前代次 starting→healthy | 同上 | 200 | 恢复采样开始 | 200 | 恢复采样开始 | 在线可交互 |
| stop-8s / T+42870 ms | healthy | 同上 | 连续 3 次 200 | 连续 3 次 200 | 连续 3 次 200 | `SUCCESS / TRANSFER_STATUS_HEALTHY` | 在线可交互 |
| stop-51s / T+17900 ms | stopping | 地址无旧目标命中；Gateway A 不变 | unavailable | 503 | unavailable | `FAILED / TRANSFER_STATUS_UNAVAILABLE` | 在线可交互 |
| stop-51s / T+21490 ms | stopped/missing | 同上 | unavailable | 503 | unavailable | FAILED 保持 | 在线可交互 |
| stop-51s / T+73990 ms | starting | 同上 | unavailable | 503 | unavailable | FAILED 保持 | 在线可交互 |
| stop-51s / T+81300 ms | healthy | 同上 | 200 | 恢复采样开始 | 200 | 恢复采样开始 | 在线可交互 |
| stop-51s / T+88600 ms | healthy | 同上 | 连续 3 次 200 | 连续 3 次 200 | 连续 3 次 200 | `SUCCESS / TRANSFER_STATUS_HEALTHY` | 在线可交互 |

收尾复核的当前运行身份摘要为 API container `6d3dceee16f9` / image `0989e0936b3e`、Gateway container `cdc4f8944811` / image `2ed3f64e6621`，二者均 healthy、restart count 0。force-recreate 前后的 API 代次摘要明确为 `A→B`，旧 A 已不存在；网络地址被 Compose 复用不等于旧目标复用，Gateway 未重启且下一采样链命中 B 并恢复。

### 4.2 诊断、清理与回归

- 首轮观察发现 JVM 默认未启用结构化诊断；在无活动租约时用临时 Compose override 开启 `remoteops.transfer.diagnostics`，重建 Guacamole 后以 fresh 租约完整重放。重放结束即移除 override，并用基础 Compose 重建 Guacamole；运行容器不再携带临时 JVM 选项。
- 两条测试租约均按页面流程断开并释放为 `RELEASED`，受控目录均不存在，实例复用状态为 `READY`。审计结果为 `DIRECTORY_ALREADY_ABSENT`：释放流程检查时目录已由受控清理链移除；这与现场目录缺失证据一致，不是清理失败。合成内容和全部临时脚本/override 已精确删除。
- 无生产代码变化，因此最小 GREEN 与修复镜像回滚/重部署均为 `NOT_REQUIRED`。现有同源 API/Gateway 镜像保持不变；临时诊断配置的应用与恢复均通过。
- 初次使用本机 Python 3.14 执行 Gateway 全量测试时因缺少项目依赖在 collection 阶段停止；随后使用一次性 Python 3.12 虚拟环境按 `gateway[dev]` 锁定依赖重跑，结果为 `166 passed / 5 skipped`。本轮 `compileall`、观察脚本 `bash -n`、Compose `config --quiet` 和 `git diff --check` 通过。

```text
TASK_SLICE=FE-012-18D
BRANCH=codex/fe012-18-ordered-company
TASK_BASE=d7eb6ec8d839eaf76899566312a7b68a6d48bc8b
IMPLEMENTATION_COMMIT=NONE
FORCE_RECREATE_RED=DISPROVED
STOP_8S=PASS
STOP_51S=PASS
POST_HEALTH_RECOVERY_MS=7270
END_TO_END_RECOVERY_MS=14640
OLD_TARGET_REUSED=NO
RDP_SURVIVED=PASS
TARGETED_GREEN=NOT_REQUIRED
FULL_REGRESSION=PASS
ROLLBACK_REDEPLOY=NOT_REQUIRED
CLEANUP=PASS
CLEANUP_AUDIT_REASON=DIRECTORY_ALREADY_ABSENT
CLEANUP_TERMINAL_STATE=RELEASED_DIRECTORY_ABSENT_READY
HISTORICAL_6M30S=NOT_REPRODUCED_STILL_PENDING
SPEC_REVIEW=P0:0/P1:0/P2:0/P3:0
STANDARDS_REVIEW=P0:0/P1:0/P2:0/P3:0
UNRESOLVED=历史6.5分钟长尾仍待同等条件复现
SLICE_RESULT=COMPANY_PASS
```

## 5. 停止条件

- 需要修改数据库模型、租约状态机、Guacamole 协议准入、18A/18B 文件传输边界或 PVE 控制；
- 无法保持同一活动 RDP，观察输出包含敏感原值，或 force-recreate 会影响非测试租约；
- RED 只能通过重启 Gateway/Guacamole、关闭 TLS/readiness、无限重试或放宽 503 才能转绿；
- 需要生成正式制品、合并/推送 `main` 或扩大到旧 6.5 分钟长尾之外的未证实根因。

命中停止条件时恢复任务前运行身份、释放测试租约并只登记脱敏证据。

## 6. 回传字段

```text
TASK_SLICE=FE-012-18D
BRANCH=codex/fe012-18-ordered-company
TASK_BASE=d7eb6ec8d839eaf76899566312a7b68a6d48bc8b
IMPLEMENTATION_COMMIT=<NONE或40位SHA>
FORCE_RECREATE_RED=REPRODUCED|DISPROVED|PENDING
STOP_8S=PASS|FAIL|PENDING
STOP_51S=PASS|FAIL|PENDING
POST_HEALTH_RECOVERY_MS=<整数或PENDING>
END_TO_END_RECOVERY_MS=<整数或PENDING>
OLD_TARGET_REUSED=YES|NO|PENDING
RDP_SURVIVED=PASS|FAIL|PENDING
TARGETED_GREEN=PASS|FAIL|NOT_REQUIRED|PENDING
FULL_REGRESSION=PASS|FAIL|BASELINE_FAILURES_ONLY|PENDING
ROLLBACK_REDEPLOY=PASS|FAIL|NOT_REQUIRED|PENDING
CLEANUP=PASS|FAIL|PENDING
HISTORICAL_6M30S=REPRODUCED|NOT_REPRODUCED_STILL_PENDING
SPEC_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
STANDARDS_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
UNRESOLVED=<NONE或脱敏问题>
SLICE_RESULT=LOCAL_PASS|COMPANY_PASS|COMPANY_FAIL|BLOCKED
```

18D 完成只关闭本分片；旧 6.5 分钟状态、正式发布冻结、16C native-load 和最终交付包仍由后续独立任务处理。
