# FE-009B：PATCH 空值与版本化 JAR 回滚安全收口

状态：`SCOPE_FROZEN / LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING`

候选版本：`v0.7.0-r3`（只有实现、双轴审查、全量门禁和发布冻结全部通过后才允许组包）

优先级：P1 / RELEASE_SAFETY

固定点：`1c7833258a9f8a0c96380de3b0ccf28e18a87c6e`（FE-009A `v0.7.0-r2` 冻结源码）

## 1. 背景与证据

公司使用 FE-009A r2 完成 DEDICATED/POOL 各三次固定重连释放序列，历史
`NEW_SESSION_AFTER_DISCONNECT` 死信不再阻塞当前 release，9 个租约均进入 `RELEASED`；
current fence、worker delivery、A→B→A 幂等、Gateway 409、MySQL 8.4、Java/Compose 和
rollback 均取得现场 PASS。`CONCURRENT_RETRY` 因公司环境无法安全制造稳定故障窗口保持
`PENDING`，不构成新的运行时缺陷，也不授权增加生产故障注入接口。

回传同时暴露三个收口项：

1. 管理员 API 显式提交 `guacamole_connection_id=null` 会清空配置，现场已导致一个实例无法
   连接 RDP；前端虽省略空编辑值，但 API/公司 AI 调用仍可误清空。
2. r1/r2 共用 `/etc/remote-ops/p2-003/extensions/remote-ops-guacamole.jar`，后部署版本会覆盖
   前一版本 JAR，rollback 需要人工绕行，不能证明版本物料相互隔离。
3. POOL 页面“成员”实际统计池内工作空间实例，文案容易被理解为环境或用户数量。

公司报告的计数应统一表述为：18 个验收项中 17 `PASS`、1 `PENDING`；总体结果单独为
`PENDING`。若把总体字段也计入，则为 19 个字段中 17 `PASS`、2 `PENDING`。

## 2. 冻结决策与安全不变量

### 2.1 PATCH 三态语义

1. 对 `compatibility_key`、`vm_ip`、`guacamole_connection_id` 三个受保护配置字段：
   - 字段未提交：保留原值；
   - 显式 `null`：同样保留原值；
   - 空字符串或纯空白：按 no-op 保留原值；
   - 非空新值：替换并记录固定字段级审计，不回显旧值。
2. `WorkspacePoolPatch.compatibility_key` 采用相同省略/null/空白保留、非空替换语义；非空
   替换仍受已有成员 `409` 保护，并记录 `compatibility_key` 字段级审计。
3. `pool_id` 与 `dedicated_environment_id` 的 `null` 保留现有 XOR/切换语义；不得因本修复破坏
   DEDICATED/POOL 转换合同。
4. `vm_name`、`proxmox_node`、`proxmox_vm_id` 等不允许为空的字段若显式 `null`，固定返回
   `422`，不得进入数据库后才产生 `500`，也不得静默清空。
4. r3 不在通用 PATCH 中提供“清空受保护配置”能力。未来确需清空时必须另立独立、二次确认、
   可幂等和可审计的受控操作；不得把 `null` 重新解释为删除。
5. 活动 lease/session/intent/claim 的现有 `409` fail-closed 门禁保持不变。

### 2.2 版本化 JAR 与回滚

1. 运行时 JAR 必须绑定当前解压包内的 `extensions/remote-ops-guacamole.jar`，不得复制或引用
   跨版本共享的固定宿主 JAR 文件。
2. 提供受控、幂等的绑定命令，只更新当前包 `.env` 中
   `GUACAMOLE_EXTENSION_JAR_HOST_PATH`；命令不得打印 `.env`、Secret 或路径外内容。
3. preflight/validate 必须 `realpath` 校验 JAR 位于当前包目录、不是逃逸 symlink、SHA 与包内
   sidecar/Manifest 一致；旧共享路径、其他版本目录、缺失或篡改 JAR均 fail-closed。
4. rollback 必须先停止当前版本；执行者须显式提供已批准的上一包目录、批准标记和该包
   `MANIFEST-SHA256.txt` 的 SHA。若上一包没有 binder，则只能使用当前包内经 Manifest 校验的
   `--legacy-r2` 窄模式绑定，且上一包 `SOURCE-COMMIT.txt` 必须精确为
   `1c7833258a9f8a0c96380de3b0ccf28e18a87c6e`，再按 `deploy → status → validate`；不得删除数据库卷、审计、
   outbox、release fence 或 retry 记录。
5. 不在脚本中猜测上一版本目录，不跨目录递归删除，不自动覆盖历史包。

### 2.3 UI 与并发验证边界

1. POOL 表头和说明改为“池内实例”“可复用实例”；API 字段 `member_count`、
   `ready_member_count` 为兼容性保持不变。
2. 仅做上述文案和必要错误反馈，不进行全站视觉、布局或交互重构。
3. `CONCURRENT_RETRY` 使用 Backend 真实 service/事务 seam 的确定性并发测试证明同一幂等键只产生
   一次 re-arm/审计副作用；不得增加生产故障注入 API，不把 mock/local PASS 写成公司现场 PASS。

## 3. 串行 TDD 切片

### FE009B-01：PATCH null 红测与最小修复

- 先补 API 红测：三个受保护字段已有值时提交显式 `null`、空字符串和纯空白，响应成功但值保持、审计不得谎称已清空。
- 补非空替换、字段省略、POOL/DEDICATED XOR、活动事实 `409`、不允许空字段 `422` 回归。
- 最小实现必须基于 `model_fields_set` 区分省略、显式 null 与非空替换；不得在 ORM 层全局吞掉 null。

### FE009B-02：版本化 JAR 绑定与回滚合同

- 先补 Shell/PowerShell 合同红测：共享路径、其他版本路径、symlink 逃逸和错误 SHA 必须失败。
- 实现受控 JAR 绑定命令、preflight/validate 校验和公司手册的当前/上一版本切换步骤。
- 在临时目录执行 r3→r2→r3 路径回归，并用无 binder 的 legacy-r2 fixture 实际编排 rollback；不得修改真实公司输入或生成正式 ZIP。

### FE009B-03：POOL 文案和恢复并发回归

- 前端红测固定“池内实例/可复用实例”，不再只显示含糊“成员”。
- Backend 并发回归固定同一 retry 幂等键唯一副作用，保留 A→B→A 测试。
- 不增加生产故障注入入口；公司 `CONCURRENT_RETRY` 状态保持 `PENDING` 并说明环境限制。

### FE009B-04：全量、文档与发布准备

- 运行 Backend/Gateway/Frontend/Java、Ruff/mypy、前端静态门禁、迁移、Shell 和 Windows
  PowerShell 5.1 合同；记录最终真实计数。
- 更新任务、ADR、验收矩阵、项目台账和本地知识库镜像；公司原始 evidence 不修改、不提交。
- 完成独立 Standards/Spec 双轴审查后取得冻结 SHA。冻结前不得生成正式 ZIP；若组包，版本只能为
  `v0.7.0-r3`，原 r2 保留为公司核心 PASS 的历史基线，不得混包。

## 4. 验收矩阵

| ID | 验收项 | 本机最低证据 | 公司最低证据 |
|---|---|---|---|
| FE009B-01 | 受保护 PATCH null 保留 | 省略/null/替换三态红绿测试；审计不泄密 | API 与管理员页各验证一次，配置不丢失 |
| FE009B-02 | 非空字段 null 拒绝 | `vm_name/proxmox_*` 显式 null 固定 422 | 错误输入无 500、无配置变化 |
| FE009B-03 | DEDICATED/POOL XOR 不回归 | 两向切换、活动事实 409、分配回归 | 各创建/编辑一次并成功分配 |
| FE009B-04 | 包内版本化 JAR | 共享/越界/symlink/错误 SHA 负测 | 当前包 preflight/validate 绑定本包 JAR |
| FE009B-05 | rollback 版本隔离 | 临时目录 r3→r2→r3 合同回归 | r3→r2→r3，JAR Manifest/SHA 各自匹配 |
| FE009B-06 | POOL 计数文案 | 前端行为测试与现有 API 计数回归 | 浏览器显示“池内实例/可复用实例” |
| FE009B-07 | 管理员 retry 并发 | 同 key 并发唯一 re-arm/审计；A→B→A | 保持 PENDING，除非公司有安全可重复 seam |
| FE009B-08 | 全量与冻结 | 全量门禁、双轴审查、单一 SHA 绑定 | 包/部署/回滚固定字段回传 |

每项只能使用 `PASS / PENDING / BLOCKED`。本机、Fake、SQLite、模板或临时目录证据不能替代公司
MySQL 8.4、Compose、Guacamole/RDP、浏览器和 rollback。

## 5. 允许修改范围

- `backend/app/api/workspaces.py`、对应 schema/service/model 与直接相关测试；
- `frontend/src/components/WorkspaceResources.vue` 及其测试、必要 API 类型；
- `deploy/p2-003/.env.example`、Compose、preflight/validate/rollback/受控绑定脚本；
- `tools/` 中 FE-009 发布合同、builder/validator/PS5.1 测试；
- `docs/adr/ADR-0062-*`、本任务、FE-009B 报告/公司手册、项目台账和本地知识库镜像。

禁止修改/生成：`evidence/local-only/**`、公司回传、真实配置/凭据、`artifacts/`、正式 ZIP/镜像；
禁止 FE-010、多会话协作、PVE 写操作、VPN/MFA/堡垒机自动化和全站 UI 重构。

## 6. 实施与停止条件

1. 独立 worktree/分支实施；先读 V0.2、RELEASE-CHECKLIST、ADR-0061/0062 和本任务。
2. 严格 RED → GREEN；不得先改生产代码再补测试。
3. 不覆盖其他会话改动；提交按 Backend、部署合同、前端/文档保持可审查。
4. 若修复需要改变 lease/revoke/409/witness 合同、增加生产故障注入、自动删除历史版本或读取公司
   敏感输入，立即停止并标 `BLOCKED`。

## 7. 本机实现结果（2026-08-21）

- FE009B-01～05、07 已完成本机红绿回归；protected-null 纯 no-op 不新增
  `WORKSPACE_INSTANCE_UPDATED` 审计，只有非空替换/实际字段更新产生字段级审计。
- protected 配置字段收到数字/对象时固定返回 `422`，数据与审计均保持不变；binder 默认只绑定自身包，
  legacy-r2 仅接受显式窄模式、固定批准 source commit、完整同包 Manifest/sidecar/JAR 和路径边界。
- Backend 全量：`291 passed / 11 skipped / 5 warnings`；Gateway 全量：`74 passed / 2 skipped /
  1 warning`。Ruff check/mypy、涉及文件 format、Shell 语法、FE-009B 部署安全合同、临时目录
  JAR `r3→r2→r3` 绑定/校验负测、无 binder legacy-r2 rollback 编排与 delivery validator 均通过。
  Backend 全量 format 仅剩既有无关迁移 `0014/0015` 漂移，未重排无关文件。
  生产 JAR 的 Docker Maven `clean test
  package`、Manifest 绑定及 `SOURCE_COMMIT=3e4ba288860c46d47af4e2063473afcc07090631` 均 PASS（本机）。
- FE009B-06 的 Vue 行为测试已通过：Frontend `15 files / 114 passed`，typecheck/lint/format:check/build
  均通过；公司 Java/Compose/运行时、真实 MySQL 8.4、公司浏览器/Guacamole/RDP、现场 rollback
  和正式包冻结仍为 `PENDING`。
- 公司 Java/Compose/运行时、现场 rollback 和正式包冻结仍为 `PENDING`；任务状态保持
  `PACKAGE_BUILDER_READY / COMPANY_PENDING`。
