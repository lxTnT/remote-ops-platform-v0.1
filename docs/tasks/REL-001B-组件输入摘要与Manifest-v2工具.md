# REL-001B：组件输入摘要与 Manifest v2 工具

状态：`SCOPE_FROZEN / LOCAL_GATES_PASS / REUSE_DISABLED / COMPANY_NOT_REQUIRED`

优先级：P1（发布流程与制品来源安全）

## 1. 变更分类

```text
CHANGE_CLASS=RC-RELEASE
CHANGED_MODULES=release-tooling,artifact-provenance,delivery-validator
CHANGED_INTERFACES=Manifest v2 schema; artifact input identity; shadow comparison report
RUNTIME_ARTIFACTS=none（本任务不生成或复用正式镜像/JAR）
COMPANY_REVALIDATION=NONE（首次启用复用前另行冻结并执行定向验证）
ESCALATION_REASON=修改构建/validator合同，但不改变当前生产包和运行时
```

## 2. 目标

建立一个深模块，把 Git 冻结提交、显式输入清单、规范化 `path + blob SHA` 摘要、
Manifest v2 来源校验、撤销门禁和 shadow mode 比较收口在同一接口后面。调用方不自行枚举
工作树、不自行比较 SHA，也不能人工声明制品可复用。

REL-001B 首轮只计算和验证，不启用正式复用；现有整仓冻结 HEAD 绑定继续生效。

## 3. 模块接口与 seam

外部 seam 位于 `tools/P2ArtifactIdentity.psm1`，只暴露三个操作：

1. `Get-P2ArtifactInputIdentity`：给定仓库、完整提交 SHA 和 `artifact_id`，从受跟踪描述文件
   解析输入，返回有序输入列表和 `sha256:<64hex>` 摘要；
2. `Assert-P2ArtifactManifestV2`：对 Manifest v2、当前冻结提交、包目录、来源包身份、工具链
   和撤销登记执行统一 fail-closed 校验；
3. `Compare-P2ArtifactBindingShadow`：比较旧整仓绑定与组件输入身份，只输出差异和
   `SHADOW_MATCH|SHADOW_DIFFERENT|SHADOW_REJECTED`，不得改变 builder 的构建/复用决策。

Git 是本模块的本地依赖。生产和测试都通过提交对象读取 blob；测试使用临时 Git 仓库，
不增加只为 mock Git 的浅层 adapter。

## 4. Manifest v2 最小合同

根对象：

```text
schema_version=2
release_source_commit=<40 hex>
artifacts=<非空、artifact_id 唯一数组>
```

每个制品必须包含：

```text
artifact_id
artifact_type=docker-image|jar
artifact_version
release_source_commit
artifact_source_commit
artifact_source_digest=sha256:<64 hex>
artifact_sha256=<64 hex>
artifact_path=<safe package-relative file path>
toolchain_identity=<非空对象，键排序后比较>
build_status=BUILT|REUSED
approval_status=APPROVED|LOCAL_ONLY
reused_from_package=null|{package_name,package_sha256}
```

`REUSED` 必须提供来源包；`BUILT` 必须将来源包置空。旧 Manifest 不含
`schema_version=2` 时继续走现有整仓绑定，不允许静默升级或复用。

## 5. 显式输入描述

在 `tools/artifact-inputs/` 为以下四类制品建立受跟踪 JSON 描述：

- `backend-image`
- `gateway-image`
- `frontend-image`
- `guacamole-extension-jar`

描述文件只允许固定 schema、受跟踪根目录和受跟踪文件；路径必须是仓库相对 POSIX 路径，
拒绝绝对路径、`..`、反斜杠、重复路径、空选择器和未匹配选择器。摘要输入为：

```text
<path>\t<git-blob-sha>\n
```

路径按 ordinal 排序，内容以 UTF-8/LF 编码后计算 SHA-256。不得读取工作树字节、mtime、
未跟踪文件或平台目录枚举结果。

## 6. Fail-closed 规则

以下任一情况固定拒绝：

- 提交、blob、描述文件、制品文件或来源包不存在；
- 输入摘要、制品 SHA、来源包 SHA、工具链或 release commit 不一致；
- artifact 字段缺失、重复、未知或格式不合法；
- `REUSED` 缺少来源包，或 `BUILT` 填写来源包；
- 来源制品或来源包命中撤销登记；
- 来源状态为公司 FAIL、BLOCKED、UNKNOWN 或没有批准状态；
- 当前输入选择器与来源记录不同；
- Manifest 为旧版却请求组件复用。

不确定时返回拒绝，不自动回退为“可复用”；调用方可选择整仓重建。

## 7. Shadow mode

- 只在非关键候选或测试 fixture 上运行；
- 同时记录旧整仓结论、组件摘要结论和差异原因；
- 不复制、不 retag、不发布任何镜像/JAR，不生成正式 ZIP；
- 至少证明一次“仅非执行文档变化时组件摘要不变”和一次“任一真实输入变化时摘要变化”；
- shadow 报告不得写入真实凭据、机器路径或公司信息。

## 8. 允许修改路径

- `tools/P2ArtifactIdentity.psm1`
- `tools/artifact-inputs/*.json`
- `tools/artifact-revocations.json`
- `tools/test-rel001b-artifact-identity.ps1`
- `tools/test-rel001b-contracts.ps1`
- `tools/new-rel001b-manifest-v2.ps1`
- `tools/validate-delivery-package.ps1`（仅增加 Manifest v2 可选校验，旧包保持兼容）
- `tools/test-fe009-contracts.ps1`（只增加 REL-001B 静态合同）
- `docs/tasks/REL-001-变更分级与组件级制品复用.md`
- `docs/tasks/REL-001B-组件输入摘要与Manifest-v2工具.md`
- `docs/reports/REL-001B-验收矩阵.md`
- `docs/project/{STATUS,BACKLOG,RISKS,DECISIONS,RELEASE-CHECKLIST}.md`
- `docs/knowledge-base/{05-后续阶段,06-决策与风险,08-项目日志与复盘}.md`

除上述路径外不得修改。特别禁止修改现有镜像/JAR、FE-009C 源码、公司 evidence、
正式交付包、ReleaseFamily 分支和运行时状态机。

## 9. 验收矩阵

| ID | 验收项 | 本机证据 | 当前状态 |
|---|---|---|---|
| REL001B-01 | 四类描述可从任意完整提交稳定解析 | PS5.1 正向测试 | PENDING |
| REL001B-02 | 文档变化摘要不变，源码/lockfile/构建脚本变化摘要改变 | 临时 Git 仓库红绿测试 | PENDING |
| REL001B-03 | 路径穿越、未跟踪/缺失选择器、重复输入固定拒绝 | 负向测试 | PENDING |
| REL001B-04 | Manifest v2 字段、SHA、工具链、来源包和状态完整校验 | 正负测试 | PENDING |
| REL001B-05 | 撤销 SHA、公司 FAIL/BLOCKED/UNKNOWN 固定拒绝 | 负向测试 | PENDING |
| REL001B-06 | 旧 Manifest 保持旧整仓绑定，不静默启用复用 | 兼容回归 | PENDING |
| REL001B-07 | shadow mode 零差异与真实输入差异均可解释 | shadow fixture | PENDING |
| REL001B-08 | Windows PowerShell 5.1、LF、diff-check、敏感扫描通过 | 全量门禁 | PENDING |
| REL001B-09 | Spec 与 Standards 双轴审查通过 | 审查报告 | PENDING |

## 10. 回滚与启用条件

本任务默认 `REUSE_DISABLED`。删除/停用 REL-001B 调用后，现有 builder 和 validator 继续要求
所有制品绑定冻结 HEAD。只有验收矩阵全部 PASS、shadow mode 至少一次通过、双轴审查无硬
finding，并另行接受“首次复用启用”决策后，才能把组件复用接入正式 builder。
