# FE-004B：r1 公司补测缺陷与 UX 闭环

## 状态

`READY_FOR_IMPLEMENTATION / COMPANY_PENDING`

适用报告：`FE-004-R1-PRE-VALIDATION-REPORT-20260811.md`。本任务与 FE-004A 合并进入下一次冻结，全部范围完成后只生成一个 `FE-004-remote-ops-v0.4.0-r2.zip`。

## 目标

修复 r1 预补测发现的所有 DEF 缺陷，并落实全部 UX 建议或记录明确的安全/审计边界说明，使管理员、普通运维人员和会话释放流程在正式前端中可理解、可恢复、可审计。

## 必须修复的缺陷

### DEF-1：UTC 时间序列化

由 FE-004A 负责：API 输出带 `Z` 的 UTC RFC3339；前端按用户本地时区展示；覆盖会话、目录、同步、看板、审计和用户管理。

### DEF-2：force-release 后租约卡在 `RELEASING`

- 明确 revoke outbox、revoke-worker、disconnect event 和 `complete_release` 的状态闭环。
- 成功撤销且外部会话已断开后，租约必须进入 `RELEASED` 或 `FORCE_RELEASED`，实例回到可分配状态。
- provider 暂时失败时保持 `RELEASING` 并显示可解释的处理中状态，不得静默假报已释放；达到不可恢复条件必须有固定错误码和管理员可见告警。
- 增加成功、重试、worker 重启/幂等、超时和最终失败的后端及前端回归测试。

### DEF-3：force-release 后 RDP 连接仍可操作

- 不能只撤销浏览器票据；必须证明受控 Gateway/Guacamole 路径会触发当前远程会话断开，或在无法确认断开时 fail closed 并保留 `RELEASING`。
- 事件顺序必须支持 disconnect 回调到达前后两种情况，不得释放槽位后留下可操作远程桌面。
- 公司现场使用测试 VM 验证：强制释放后远程桌面不可继续操作，租约、实例、Gateway/Guacamole 会话状态最终一致。

### DEF-4：医院区域显示飞书 option ID

- 同步层必须将飞书单选/查找字段的显示文本映射为区域名称；不能把 option ID 当作用户可见文本。
- 兼容纯文本、单选对象、查找对象和空值；未知结构必须记录固定脱敏错误并保持同步可诊断。
- 后端同步回归覆盖真实 API 常见字段形状；前端区域筛选使用显示文本。

## 必须落实的 UX 建议

| 编号 | 建议 | r2验收要求 |
|---|---|---|
| UX-1 | 审计日志 UUID 查询改为用户名或下拉选择 | 支持管理员从脱敏用户列表选择操作者；后端仍按稳定 ID 查询，不在界面主输入框暴露 UUID |
| UX-2 | 动作/用户增加下拉提示 | 用户和动作均有明确选项；保留必要的文本搜索时必须有稳定提示 |
| UX-3 | FAILURE/SUCCESS 颜色区分 | 失败使用明确红色语义，成功使用绿色语义，并兼顾非颜色提示 |
| UX-4 | RELEASING 禁止重复强制释放 | 状态为 `RELEASING` 时隐藏或禁用按钮，展示处理中提示和固定重试/刷新入口 |
| UX-5 | 强制释放弹窗按钮样式统一 | 取消、确认、加载、失败状态使用统一组件样式和键盘可达行为 |
| UX-6 | 增加退出登录 | 调用现有 logout API，清理前端非凭据状态并回到登录页；失败时不伪造已退出 |
| UX-7 | 用户删除功能/边界说明 | 不得破坏审计和外键；若继续只支持停用，页面必须明确“用户不可硬删除，使用停用保留审计”，不得只留下模糊按钮 |
| UX-8 | 医院列表增加区域筛选 | 使用同步后的显示文本区域，支持清空、组合搜索和分页保持一致 |
| UX-9 | 医院列表默认每页 20 条 | 后端/前端分页合同一致；不足 20 条时不制造空卡片 |
| UX-10 | 补充分页信息 | 显示当前页、总页数/总条数和可用的上一页/下一页状态 |

## 明确的产品边界

- 用户删除默认不采用硬删除；原因是审计、租约、事件和外键需要保留历史。必须把“停用代替删除”的设计意图写入用户管理页面和手册。
- 不增加跨医院权限模型，不改变本地账号、飞书同步或 OAuth 延期决策。
- 不改变 Guacamole、医院堡垒机、RDP 证书例外的既有安全边界。
- 不在公司现场手工改数据库、catalog、Compose、Nginx、镜像或前端静态文件。

## 允许修改范围

 - `backend/app/`、`backend/tests/`：释放状态、revoke worker、同步字段映射、管理查询合同。
 - `gateway/app/`、`gateway/tests/`、`gateway/guacamole-extension/production/`：仅限 DEF-2/DEF-3 的 extension-key 内部 session-status 合同、活动 tunnel fail-closed 关闭与回归测试。
 - `gateway/db/`、Gateway 数据库迁移：仅在 Memory/SQL store 为同一内部状态合同保持一致所必需时修改。
 - `frontend/src/`、前端测试和样式：上述 UX、状态提示、退出登录、区域筛选和分页。
- `deploy/p2-003/`、`tools/`：仅在修复改变运行时合同时更新门禁、Manifest、组包和验证脚本。
- FE-004A/B 任务书、公司手册、验收矩阵、项目台账和本地知识库镜像。

DEF-2/DEF-3 的扩围以 `ADR-0048` 为唯一设计边界。不得把 Gateway revoke 成功解释为远程会话已经断开，也不得向 extension 返回 lease、用户或凭据数据。

 ## 本机验收标准

1. DEF-1～DEF-4 均有红测→绿测，且后端/前端全量门禁通过。
2. force-release 成功、失败、重试、worker 重启、disconnect 先后顺序和远程会话断开均有可重复测试。
3. Feishu 区域对象、文本、空值和未知结构均有同步回归；不得记录真实 option ID。
4. UX-1～UX-10 均有组件/接口测试或明确的页面验收断言；UX-7 的停用边界有文档和测试。
5. 代码、任务书、台账、知识库完成后进行规格/规范双轴审查；范围冻结前不生成 r2。

## 公司补验标准

- 使用 r2 新解压目录执行 preflight、load-images、deploy、status、validate。
- 完整复验管理员看板、审计、用户管理、普通用户会话、退出登录、区域筛选、分页、状态提示和权限拒绝。
- 对受控测试租约执行 force-release，核对租约终态、实例状态、revoke outbox、Gateway/Guacamole 会话和 RDP 不可操作。
- 复验 r2 所有时间字段、P2-004 `EXPLAIN`、rollback/redeploy；r1 PASS 不可替代 r2证据。
- 只回传固定检查名、状态、HTTP 状态/固定错误码和脱敏说明。

## 交付与关闭

- FE-004A/B 代码、测试和文档全部冻结后，基于同一最新完整 SHA 只生成一个 r2 ZIP。
- 任一源提交发生后，旧 r2 候选立即失效并必须重新构建。
- DEF-1～DEF-4、UX-1～UX-10、公司完整浏览器矩阵和 rollback/redeploy 全部 PASS 后，才允许关闭 FE-002、P2-004、FE-003、FE-004A、FE-004B 和 FE-004。
