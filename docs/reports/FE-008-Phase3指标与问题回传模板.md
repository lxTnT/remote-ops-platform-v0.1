# FE-008：Phase 3 指标定义、采集与问题回传模板

状态：`TEMPLATE_READY / COMPANY_PENDING`

本文件定义首批和十家试点统一口径。所有字段均面向脱敏聚合；不采集真实医院名称、个人姓名、账号、IP、Ticket、Cookie、Token、屏幕内容或业务数据。

## 1. 版本与样本边界

每条运行记录必须带以下字段，否则标记为 `INVALID_SAMPLE`，不进入指标分母：

| 字段 | 允许值/格式 |
|---|---|
| 运行编号 | `RUN-YYYYMMDD-序号` |
| 站点编号 | `SITE-01`～`SITE-10` |
| 角色类型 | `USER / ADMIN / SUPPORT` |
| 任务编号 | `T1 / T2 / T3` |
| 试用批次 | `BASELINE / OPTIMIZED-01 / REMAINING-10` |
| 试用版本 | `TRIAL-VERSION-ID`，与版本边界模板一致 |
| 任务脚本版本 | `SCRIPT-VERSION-ID` |
| 指标模板版本 | `METRIC-VERSION-ID` |
| 记录状态 | `VALID / INVALID_SAMPLE / PENDING_REVIEW` |

`BASELINE` 与 `OPTIMIZED-01` 样本必须分开汇总；不得把优化前后的数据直接合并为一个趋势。`REMAINING-10` 只能使用批准的最终冻结版本。

## 2. 指标定义

| 指标 | 定义/公式 | 采集边界 |
|---|---|---|
| 登录耗时 | 从登录动作开始到平台登录成功的秒数 | 单独记录，不并入接入耗时 |
| 接入耗时 | 从医院名称搜索开始到 RDP 可操作的秒数 | 不含登录耗时、VPN/MFA 人工认证耗时；失败任务记录已到达步骤 |
| 任务成功率 | 无管理员直接介入完成规定任务的有效运行数 ÷ 有效运行总数 × 100% | `INVALID_SAMPLE` 不进分母；管理员任务按任务脚本独立统计 |
| 失败率 | 未完成规定任务的有效运行数 ÷ 有效运行总数 × 100% | 必须同时给出分母和失败分类 |
| 失败分类分布 | 各 `FAILURE-CLASS` 次数 ÷ 已记录失败次数 × 100% | 允许一条运行一个主分类；复合原因放问题记录 |
| 恢复成功率 | 可恢复失败后通过页面指引完成重试或安全退出的运行数 ÷ 可恢复失败有效运行数 × 100% | 不把管理员人工修复算作用户自恢复 |
| 协助次数 | 完成一次任务所需培训/支持人员提示次数 | 只记次数，不记人员姓名或聊天内容 |
| 会话时长 | RDP 可操作到断开/释放开始的分钟数 | 不记录屏幕内容；异常终止须标原因 |
| 满意度 | 任务完成后 1～5 分 | 必须带一条脱敏原因；不采集自由文本中的业务数据 |

### 2.1 失败分类枚举

- `USER_ACTION`：搜索、提交、浏览器操作或理解错误，平台合同正常。
- `PLATFORM`：页面、API、会话状态、权限反馈或前端恢复路径问题。
- `SITE_NETWORK_VPN_MFA`：医院链路、VPN、人工 MFA 或堡垒机前置导致，需有公司侧脱敏确认。
- `WORKSPACE`：工作空间分配、VM、Guacamole/RDP 或资源状态问题。
- `UNKNOWN`：证据不足；不得猜测归因。
- `NOT_RUN`：任务未执行；不计入成功/失败分母。

## 3. 单次运行采集表

| 字段 | 填写值 |
|---|---|
| RUN-ID | `RUN-YYYYMMDD-序号` |
| SITE-ID | `SITE-XX` |
| 角色/任务 | `USER|ADMIN|SUPPORT` / `T1|T2|T3` |
| 批次/版本 | `BASELINE|OPTIMIZED-01|REMAINING-10` / `TRIAL-VERSION-ID` |
| 登录开始/成功 | `YYYY-MM-DD HH:MM` / `YYYY-MM-DD HH:MM` 或 `NOT_RUN` |
| 搜索开始 | `YYYY-MM-DD HH:MM` 或 `NOT_RUN` |
| RDP 可操作 | `YYYY-MM-DD HH:MM` 或 `NOT_REACHED` |
| 安全退出/释放开始 | `YYYY-MM-DD HH:MM` 或 `NOT_REACHED` |
| 任务结果 | `SUCCESS / FAIL / NOT_RUN / INVALID_SAMPLE` |
| 失败分类 | 见枚举；无失败填 `NONE` |
| 可恢复失败 | `YES / NO / UNKNOWN` |
| 恢复结果 | `RECOVERED / SAFE_EXIT / NOT_RECOVERED / NOT_APPLICABLE` |
| 协助次数 | 非负整数；无法确认填 `NOT_RECORDED` |
| 满意度 | `1`～`5` 或 `NOT_ASKED` |
| 满意度脱敏原因 | 不含站点、账号、网络和业务信息的一句话 |
| 记录审查 | `DRAFT / REVIEWED / REJECTED` |

## 4. 聚合日报/批次表

| 批次 | 版本 | 有效运行数 | 成功数 | 失败数 | 成功率 | 接入耗时中位数 | 接入耗时 P95 | 可恢复失败数 | 恢复成功数 | 恢复成功率 | 平均协助次数 | 满意度均值 | 备注 |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|
| `BASELINE` | `TRIAL-VERSION-ID` |  |  |  |  |  |  |  |  |  |  |  |  |
| `OPTIMIZED-01` | `TRIAL-VERSION-ID` |  |  |  |  |  |  |  |  |  |  |  |  |
| `REMAINING-10` | `TRIAL-VERSION-ID` |  |  |  |  |  |  |  |  |  |  |  |  |

聚合报告必须同时列出样本数、排除样本数及排除原因；小样本不做无依据的显著性结论。平台耗时、人工 VPN/MFA 耗时和医院链路失败必须分开说明。

## 5. 问题回传模板

### 5.1 问题单

| 字段 | 填写值 |
|---|---|
| 问题编号 | `FE8-ISSUE-001` |
| 发现批次/版本 | `BASELINE|OPTIMIZED-01` / `TRIAL-VERSION-ID` |
| 运行/任务 | `RUN-ID` / `T1|T2|T3` |
| 站点编号/角色 | `SITE-XX` / `USER|ADMIN|SUPPORT` |
| 严重度 | `P0 / P1 / P2` |
| 发生次数/影响样本 | 非负整数 |
| 失败分类 | `USER_ACTION / PLATFORM / SITE_NETWORK_VPN_MFA / WORKSPACE / UNKNOWN` |
| 前置条件 | 脱敏描述，不含地址、账号或业务数据 |
| 复现步骤 | 编号步骤，只写页面动作和固定状态词 |
| 预期结果 | 依据 FE-008 合同的可观察行为 |
| 实际结果 | 固定错误码/文案、状态和下一步，不粘贴原始日志 |
| 是否涉及安全/权限/数据 | `YES / NO / UNKNOWN` |
| 临时安全处置 | `STOP_TRIAL / SAFE_EXIT / HOLD_SITE / NONE` |
| 可用规避方式 | 仅写批准的页面入口；禁止包外修改或手工改 Cookie |
| 证据引用 | 仅填脱敏证据编号；原始证据留公司受控侧 |
| 责任角色/截止窗口 | 角色和日期，不填个人联系方式 |
| 决定 | `FIX_BEFORE_TRIAL / CONTROLLED_WINDOW / DEFER_P2 / ACCEPT_BLOCKED` |
| 状态 | `OPEN / IN_REVIEW / FIXED_PENDING_RETEST / CLOSED / BLOCKED` |

### 5.2 回传流程

1. 先判断是否涉及安全、权限、数据泄露、跨租约或不可恢复任务；是则标为 P0/P1，停止扩展样本。
2. 补齐运行编号、版本、任务、步骤和固定错误分类；缺少证据时使用 `UNKNOWN`，不猜测。
3. 只回传问题单和聚合指标；公司受控侧保留原始日志，回传内容不得包含敏感字段。
4. 项目经理按 P0/P1/P2 分级决定是否进入一次受控优化；P2 不生成中间修复包。
5. 修复后必须使用新版本标识重新测试；旧版本问题单和新版本验证结果分开关联。

## 6. 数据质量检查

- 版本、脚本和指标模板三者不匹配：`INVALID_SAMPLE`。
- 缺少开始/结束边界、成功结果或失败分类：`PENDING_REVIEW`，不得补填估算值。
- 同一运行重复提交：保留一个 `RUN-ID`，其余标记为重复，不重复计数。
- 站点真实名称、账号、Cookie、Ticket、Token、IP、网络参数或业务数据进入文本：立即脱敏后再提交，并记录数据质量问题，不把原文带回 Git。
