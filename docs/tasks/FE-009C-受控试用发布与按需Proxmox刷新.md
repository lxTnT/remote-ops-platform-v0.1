# FE-009C：受控试用发布与按需 Proxmox 刷新

状态：`SCOPE_FROZEN / LOCAL_GATES_PASS / PACKAGE_PENDING / COMPANY_PENDING`

候选版本：`FE-009-remote-ops-v0.7.0-r3.zip`

变更等级：`RC-CRITICAL`

固定基线：`f57d8dbda11b71dc0dc614fe1046fdee7d2ae438`

## 1. 目标

将已经通过公司核心验证的 FE-009A 与本机完成的 FE-009B 收口为首个运维人员受控试用版本，并关闭“Proxmox 快照超过 900 秒后必须由管理员手工刷新，否则普通用户无法申请工作空间”的试用阻断。

本任务不放宽快照 fail-closed：系统只把管理员原本执行的只读状态刷新编排到申请前；刷新成功后仍进入既有租约事务重新校验，刷新失败、VM非运行态或状态未知时仍不得分配。

```text
CHANGE_CLASS=RC-CRITICAL
CHANGED_MODULES=backend workspace/proxmox, frontend acquisition UI, delivery/docs
CHANGED_INTERFACES=existing acquire HTTP behavior and WorkspaceRequestModal states
RUNTIME_ARTIFACTS=API image, Frontend image, final ZIP; Java behavior unchanged
COMPANY_REVALIDATION=FULL_FOR_AFFECTED_ALLOCATION_AND_ROLLBACK_SEAMS
ESCALATION_REASON=workspace allocation safety and rollback are critical boundaries
```

## 2. 固定产品范围

### 2.1 FE-009B继承

- 受保护实例字段 `compatibility_key`、`vm_ip`、`guacamole_connection_id` 的 omitted/null/blank/whitespace 均保留，非空合法值才替换；非字符串固定 422。
- 必填字段显式 null 固定 422；DEDICATED/POOL XOR和运行态409不变。
- Pool `compatibility_key` 使用相同保护。
- 当前包 JAR realpath/SHA/Manifest/sidecar绑定；rollback在停机前验证批准的r2来源与物料；`r3→r2→r3`可恢复。
- POOL文案为“池内实例数/可复用实例”。
- retry同键并发只产生一次副作用；公司不增加故障注入接口。

### 2.2 申请时按需刷新

1. 申请开始时先读取候选快照。
2. 若已有新鲜、`RUNNING`、可分配候选，不访问Proxmox，直接进入既有申请事务。
3. 若没有上述候选，仅从快照缺失或过期的候选中选择刷新目标：DEDICATED最多1个，POOL最多2个；新鲜但`STOPPED/UNKNOWN/ERROR`的候选不反复刷新。
4. Proxmox外部I/O必须发生在租约/实例占用锁事务之外；每次调用继续使用现有10秒超时，单次申请最多20秒刷新预算。
5. 刷新完成后必须重新读取数据库并调用既有租约分配事务；不得直接使用外部响应创建租约。
6. 普通用户不能指定node、VM ID、provider URL或刷新目标，也不能获得管理员刷新接口权限。
7. 刷新失败、VM非运行态、返回异常或重新校验失败继续使用固定脱敏申请错误并fail-closed；不得回显PVE地址、Token、VM ID或原始异常。
8. 相同申请幂等键重试不得创建第二份租约；两个用户并发申请同一过期实例不得超卖。
9. 管理员手工刷新保留为故障处理工具，但不再是正常申请前置步骤。

### 2.3 试用级视觉收口

- 申请期间显示“正在确认工作空间状态”，禁止重复提交。
- 刷新/申请失败显示固定脱敏原因、安全重试和就近反馈；重试复用同一申请幂等键。
- 统一申请相关按钮、loading、禁用态、错误态、焦点和危险操作样式。
- 当前占用人、租约状态、释放中和POOL术语保持醒目且可读。
- 不改变导航、页面信息架构、权限、接口路径或业务状态机；不引入新组件库。

### 2.4 受控试用物料

- 公司AI部署与定向补验手册；
- 运维人员快速使用手册；
- 管理员异常处理和rollback手册；
- 已知限制与脱敏反馈模板；
- 试用晋级、停止和回滚条件。

同一r3 ZIP先完成公司smoke；通过后原字节制品直接开放给3–5名运维人员、2–3家代表医院、运行5个工作日，不重新打包。

## 3. 明确非范围

- Proxmox周期刷新worker、主动监控和告警平台；
- PVE start/stop/shutdown/snapshot/clone/revert/config 写操作；Windows VM 保持 `ALWAYS_ON`；
- FE-010多人协作、匿名分享或控制权交接；
- 用户—医院细粒度权限、手动飞书即时同步、生产故障注入接口；
- 完整视觉重构、统一工作台、导航重做、新组件库；
- REL-001B Manifest v2和组件制品复用；
- 新数据库迁移、Gateway协议变化或Guacamole Java行为变化。

发现实现必须触碰上述范围时立即停止并标`BLOCKED`，不得静默扩围。

## 4. TDD seams

仅在以下已确认public seam写测试：

1. `POST /api/v1/remote-environments/{environment_id}/leases`：用户可观察HTTP状态、固定错误、租约数量和实例占用结果；
2. `WorkspaceRequestModal`与`PlatformApi.acquireLease`：loading、禁用、错误、安全重试和幂等键；
3. Compose/PowerShell/validator：配置、包入口、JAR/rollback和禁止新增PVE写权限。

不对私有函数、内部调用次数或生产数据库内部字段做实现耦合测试。必要的provider fake只能模拟只读状态响应，不成为生产故障注入接口。

## 5. 实现切片

### Slice A：DEDICATED过期快照

红测：一个DEDICATED实例快照过期；普通用户通过申请HTTP seam无需管理员刷新即可取得唯一租约。实现最小两阶段编排后转绿。

### Slice B：失败与新鲜快照

红测：新鲜RUNNING不调用provider；PVE失败、STOPPED、UNKNOWN、malformed仍拒绝且无租约。实现后转绿。

### Slice C：POOL与并发

红测：POOL只刷新最多2个过期候选，一旦找到可分配候选停止；同键重试和双用户并发不超卖。实现后转绿。

### Slice D：前端状态

红测：确认状态期间按钮禁用；失败可重试且复用同一申请幂等键；成功保持既有handoff流程。实现后转绿。

### Slice E：交付与试用

补公司手册、运维手册、反馈模板、包合同和FE-009B继承回归；完成双轴审查后才冻结并构建一次最终JAR/镜像/ZIP。

## 6. 验收标准

| ID | 本机标准 | 公司/试用标准 |
|---|---|---|
| FE009C-01 | DEDICATED过期/缺失快照按需刷新后唯一申请 | 超过900秒无需管理员操作即可真实申请/RDP |
| FE009C-02 | 新鲜RUNNING不访问provider | 新鲜实例申请延迟不增加外部刷新 |
| FE009C-03 | STOPPED/UNKNOWN/失败/malformed固定拒绝且无租约 | PVE不可达或VM停止不分配、不泄密 |
| FE009C-04 | POOL最多刷新2个并停止于首个安全候选 | POOL过期后自动恢复申请且不超卖 |
| FE009C-05 | 同键重试与双用户并发唯一租约/槽位 | 受控并发无第二租约或第二RDP |
| FE009C-06 | modal loading/禁用/错误/重试/焦点行为测试 | 普通运维无需工程师指导即可完成申请 |
| FE009C-07 | FE-009B PATCH/JAR/rollback/POOL/retry回归 | r3→r2→r3、连接和配置均正常 |
| FE009C-08 | 无迁移、无worker、无PVE写调用、敏感扫描PASS | Token/地址/VM/异常无回传泄露 |
| FE009C-09 | Backend/Frontend及相关Gateway/PS5.1/Shell/validator门禁PASS | 同一ZIP smoke PASS后直接晋级试用 |
| FE009C-10 | 试用手册、已知限制、反馈/停止/rollback模板完整 | 3–5人、2–3医院、5工作日受控试用 |

每项只能记录`PASS / PENDING / BLOCKED`。本机Fake、SQLite、模板或临时包不得替代公司PVE、MySQL、Compose、浏览器、RDP和rollback证据。

## 本机实现与门禁记录（2026-08-21）

实现代码提交：`db867f8aa56481a2ec1d363da731f57810d3df00`（继承 `d48202a9720070232e6f4dfb6d99ae5e04169fe2` 的测试标准修正）。

- Backend：全量 `307 passed / 12 skipped / 5 warnings`；workspace lease 受影响集 `41 passed / 1 warning`；Proxmox adapter `17 passed / 3 skipped / 1 warning`；Ruff check、mypy 和受影响文件 format PASS。
- 本次补修使同幂等键的可重试 `VM_EXTERNAL_STATUS_UNSAFE` 失败可安全 reopen，成功后仍 replay 同一租约；provider 单次调用硬上限为 10 秒，单次申请刷新预算硬上限为 20 秒，且 provider I/O 不持租约/实例锁。
- Backend 全量 format 仅报告既有无关迁移 `0014/0015` 漂移，未重排无关文件；该基线差异不改变本任务文件结果。
- Gateway：`74 passed / 2 skipped / 1 warning`；Ruff check、mypy、format PASS。
- Frontend：`15 files / 115 passed`；typecheck、lint、format:check、build PASS。
- Shell `bash -n`：33 个部署脚本 PASS；PowerShell 5.1 解析 7 个相关脚本及 FE-009 r3 version/JAR/guarded-publish contract PASS；validator 正向/错误版本/重复文档/历史入口/敏感扫描/来源绑定 fixture PASS；FE-009B JAR/rollback 回归 PASS。
- 本机门禁结果为 `LOCAL_GATES_PASS`；公司 Java/Compose/真实 MySQL/PVE、浏览器/Guacamole/RDP、公司 rollback、包级 smoke 和 3–5 人受控试用仍为 `PENDING`。

## 7. 允许修改范围

- `backend/app/api/workspaces.py`
- `backend/app/workspaces/`、`backend/app/proxmox/`、必要的`backend/app/core/config.py`
- 对应`backend/tests/`
- `frontend/src/components/WorkspaceRequestModal.vue`及对应测试、必要的共享样式/API类型
- `.env.example`、`deploy/p2-003/.env.example`、`deploy/p2-003/docker-compose.yml`仅用于现有API按需刷新配置；不得新增worker或PVE写权限
- FE-009C任务/ADR/报告/公司与运维手册、项目台账、本地知识库镜像
- FE-009打包/validator/PS5.1合同仅用于纳入FE-009C入口和最终r3固定版本
- `tools/validate-p2-003d.ps1` 是本次 Compose 新增预算变量的必要共享合同；仅增加 `APP_PROXMOX_REFRESH_BUDGET_SECONDS` 的环境模板存在性与 API 转发校验，不承担打包或运行时行为。

其他目录默认禁止。共享文件变更须在提交说明中逐项解释。

## 8. 门禁与构建顺序

1. 每个slice红→绿，禁止先批量写实现；
2. Backend受影响测试及全量、Ruff、mypy、changed-file format；
3. Frontend定向及全量、typecheck、lint、format:check、build；
4. Gateway现有安全回归、PS5.1、Shell、Compose、敏感和validator合同；
5. Spec/Standards双轴审查；
6. 更新最终计数和PENDING边界后冻结完整SHA；
7. 仅此时构建一次生产JAR、离线镜像和唯一r3 ZIP；
8. 复核SOURCE-COMMIT、Manifest、JAR、image tag和外层SHA；
9. 公司smoke通过后同一ZIP直接晋级受控试用。

任何冻结后代码、执行文档或包合同变化均使候选失效。非执行性验收凭证按RELEASE-CHECKLIST处理。

## 9. 回滚与停止条件

- rollback固定目标为批准的r2，且所有来源/JAR/Manifest校验必须在r3停机前完成；
- 出现越权、超卖、错误释放、无法申请、PVE写调用、敏感泄露、长期RELEASING或rollback失败，立即停止试用并回滚；
- 普通UX建议进入后续版本，不得现场修改r3；
- 任一代码修复产生r4，不覆盖r3物料。
