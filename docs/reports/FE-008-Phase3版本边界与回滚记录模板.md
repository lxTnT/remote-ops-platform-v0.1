# FE-008：Phase 3 版本边界与回滚记录模板

状态：`TEMPLATE_READY / COMPANY_PENDING`

本模板用于防止试点期间无版本改动、样本混算和包外修改。模板中的 SHA、镜像摘要、包名和日期均为待填写占位，不得填入真实凭据或公司敏感配置。

## 1. 版本登记

| 字段 | 试点前基线 | 首批早期试用 | 一次受控优化 | 剩余十家冻结版本 |
|---|---|---|---|---|
| 版本标识 | `TRIAL-BASELINE-01` | `TRIAL-BASELINE-01` | `TRIAL-OPT-01` | `TRIAL-FINAL-01` |
| 来源提交 | `<SOURCE-COMMIT-SHA>` | `<SOURCE-COMMIT-SHA>` | `<SOURCE-COMMIT-SHA>` | `<SOURCE-COMMIT-SHA>` |
| 前端镜像摘要 | `<IMAGE-DIGEST>` | `<IMAGE-DIGEST>` | `<IMAGE-DIGEST>` | `<IMAGE-DIGEST>` |
| 交付包外层 SHA | `<PACKAGE-SHA256>` 或 `NOT_APPLICABLE` | `<PACKAGE-SHA256>` 或 `NOT_APPLICABLE` | `<PACKAGE-SHA256>` 或 `NOT_APPLICABLE` | `<PACKAGE-SHA256>` |
| 指标模板版本 | `<METRIC-VERSION-ID>` | `<METRIC-VERSION-ID>` | `<METRIC-VERSION-ID>` | `<METRIC-VERSION-ID>` |
| 任务脚本版本 | `<SCRIPT-VERSION-ID>` | `<SCRIPT-VERSION-ID>` | `<SCRIPT-VERSION-ID>` | `<SCRIPT-VERSION-ID>` |
| 公司浏览器基线 | `<BROWSER-BASELINE-ID>` | `<BROWSER-BASELINE-ID>` | `<BROWSER-BASELINE-ID>` | `<BROWSER-BASELINE-ID>` |
| 状态 | `PENDING` | `PENDING` | `PENDING` | `PENDING` |

规则：

- 试点前基线必须先完成 FE008-01～05 的本机门禁和公司浏览器基线；`FE-007E/r11` 只能作为已验收运行基础，不能填写为 FE-008 试点版本。
- 首批只能使用一个批准版本；首批结束后最多一次优化。若无 P0/P1 修复，保持原版本，不生成中间包。
- 任何前端代码、依赖、构建物、部署文本或安全合同变化都产生新版本边界，旧包和旧样本不自动延续。
- 现场禁止直接修改容器内文件、包外静态资源、配置或脚本；发现漂移时标记 `INVALID_VERSION` 并停止计量。
- 版本登记不填写医院名称、IP、账号、Token、Cookie、Ticket、证书内容或网络参数。

## 2. 变更评审记录

| 字段 | 内容 |
|---|---|
| 变更编号 | `FE8-CHANGE-001` |
| 旧版本/新版本 | `TRIAL-BASELINE-01` → `TRIAL-OPT-01` |
| 触发问题 | 关联 `FE8-ISSUE-XXX`，不得粘贴敏感原文 |
| 变更等级 | `P0/P1 修复 / P2 建议 / 文案` |
| 影响页面/任务 | 九类页面和 `T1/T2/T3` 中的受影响项 |
| 是否改变后端/Gateway/Guacamole合同 | 必须为 `NO`；如为 `YES`，停止 FE-008 并另立任务/ADR |
| 是否重新测试 | `YES / NO`；代码或构建变化必须为 `YES` |
| 是否重新冻结/组包 | `YES / NO / NOT_APPLICABLE` |
| 是否重新公司浏览器复验 | `YES / NO / PENDING` |
| 样本边界处理 | 旧样本保留并单独汇总；新样本从新版本起算 |
| 项目经理决定 | `APPROVE / HOLD / REJECT` |

## 3. 回滚触发与决策

### 3.1 触发条件

- 发现 P0 安全、权限、数据泄露、跨租约或状态机回退。
- P1 核心任务不可完成、失败后无法安全恢复或错误显著污染指标。
- 版本 SHA、镜像摘要、交付包 Manifest、浏览器基线或现场文件发生漂移。
- 运行中出现未经批准的包外修改，无法证明当前版本可审计。
- 受控优化未通过前端门禁、公司浏览器复验或回滚检查。

### 3.2 决策记录

| 字段 | 内容 |
|---|---|
| 回滚编号 | `FE8-ROLLBACK-001` |
| 发现时间/运行编号 | `<DATE-TIME>` / `RUN-ID` |
| 触发问题 | `FE8-ISSUE-XXX` |
| 当前版本 | `TRIAL-VERSION-ID` |
| 目标上一批准版本 | `TRIAL-PREVIOUS-VERSION-ID` |
| 决策 | `ROLLBACK / HOLD / STOP_TRIAL` |
| 批准角色 | `PROJECT-MANAGER / IT / SECURITY` |
| 执行窗口 | `<APPROVED-WINDOW>` |
| 数据卷策略 | 保留受控数据卷；不删除数据库、审计或必要映射 |
| 试点计量影响 | 当前版本样本截止时间；回滚后样本另起版本边界 |
| 状态 | `PENDING / EXECUTING / PASS / FAIL / BLOCKED` |

## 4. 回滚执行记录

1. `PRECHECK`：确认目标版本来源、完整 SHA、Manifest/镜像摘要和批准回滚窗口。
2. `STOP`：按公司现行手册停止当前版本相关服务，禁止现场编辑文件或覆盖静态资源。
3. `RESTORE`：切换到上一批准版本；保留受控数据卷和审计，不删除数据来“修复”状态。
4. `VALIDATE`：执行对应版本的 `status/validate`，核对登录、名称搜索、申请、RDP handoff、断开/释放、权限、审计和错误脱敏。
5. `BROWSER`：按公司浏览器基线重复最小 T1/T2/T3 检查；失败则保持 `BLOCKED`，不重新开放试点。
6. `RECORD`：填写下表，记录版本边界、检查结果、样本截止点和后续决定。

### 4.1 回滚结果表

| 检查项 | 结果 | 脱敏证据编号 | 备注 |
|---|---|---|---|
| 目标版本 SHA/Manifest 匹配 | `PENDING` |  |  |
| 无包外修改 | `PENDING` |  |  |
| 数据卷/审计保留 | `PENDING` |  |  |
| 服务状态正常 | `PENDING` |  |  |
| 登录和名称搜索 | `PENDING` |  |  |
| 申请与 RDP handoff | `PENDING` |  |  |
| 连接失败恢复/安全退出 | `PENDING` |  |  |
| 断开/释放最终状态 | `PENDING` |  |  |
| 普通用户/管理员权限 | `PENDING` |  |  |
| 审计与错误脱敏 | `PENDING` |  |  |
| T1/T2/T3 最小重测 | `PENDING` |  |  |
| 回滚结论 | `PASS / FAIL / BLOCKED` |  |  |

## 5. 回滚后的指标与发布边界

- 回滚前运行全部归入原版本；回滚后的验证和试用全部归入目标版本，不覆盖旧记录。
- 回滚验证 `PASS` 只表示目标版本在当前受控检查中恢复，不自动关闭原问题或批准剩余十家。
- 回滚后若需要修复，必须创建新的 `TRIAL-VERSION-ID`，重新执行测试、冻结、交付和公司浏览器复验。
- 只有项目经理确认问题分级、回滚证据和重新开放条件后，才可恢复试点；否则保持 `HOLD/BLOCKED`。
