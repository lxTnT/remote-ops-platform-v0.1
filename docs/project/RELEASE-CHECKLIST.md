# 阶段发布与验收硬门禁

本清单适用于 DEV、INT、FE、QA 及后续所有阶段。未满足任一发布门禁时，不得向公司环境传输交付包，也不得把阶段标记为完成。

## 一、开发前

- D-104 公司现有主机升级按 `docs/development/公司日常迭代规则.md` 执行：使用现有 daemon 实际加载并核对身份；独立 daemon/clean-install 不作为当前发布硬门禁，迁移或对外分发另行验证。
- 公司候选迭代按 D-103 和公司手册第 0 节传输 commit 绑定源码，在隔离 builder 构建和验证，无需正式 ZIP；本清单的冻结、组包、正式验收门禁在发布时继续完整执行。
- 所有任务先按 `CHANGE-AND-ARTIFACT-POLICY.md` 记录 `CHANGE_CLASS`、变化模块、变化接口、可能受影响制品和公司复验等级。无法证明为低等级时必须升级，不得按代码行数降级。
- 任务书必须列出范围、非范围、验收标准、现场验证项和回滚方式。
- 验收标准必须映射到自动化测试、部署脚本或公司现场检查，不能只写在说明文字中。
- 明确本阶段允许修改的目录；跨阶段目录、共享文档和项目台账须单独审查。
- 项目经理必须在开发开始前完成范围评估：明确设计方案、依赖、外部组件、现场门禁、交付物边界和暂不解决的问题；未完成评估不得进入实现。
- 在设计、功能或交付边界仍可能变化时，只能使用临时构建目录验证，不得生成或传输正式交付 ZIP。

## 二、代码完成后

- 按变更分级和接口依赖运行任务书对应的自动化测试、静态检查、迁移检查和安全扫描；不得用“改动小”跳过分类，也不得无依据要求未受影响模块重复全量门禁。
- 对每一项验收标准记录 `PASS`、`PENDING` 或 `BLOCKED`，不得用相近检查替代原标准。
- 检查 `git diff <阶段基线> -- <既有阶段路径>`，确认既有阶段未被意外修改。
- 代码审查、规格审查和交付审查必须分别完成。
- `RC-PATCH` 可在一次批量审查中分别形成 Spec 与 Standards 结论；出现公共接口、部署/回滚或关键安全边界变化时立即升级并按更高等级复审。

## 三、发布冻结

只有以下内容全部完成后才能冻结发布提交：

1. 代码和测试已合入主线；
2. 项目状态、风险、任务书和本地知识库镜像已更新；
3. 共享文档仍保持阶段无关；
4. 所有待验证项已明确标记，不得伪造现场通过。

冻结后取得完整 commit SHA。之后不得再修改代码、文档、台账或打包脚本；如必须修改，当前交付包立即失效，必须重新冻结并重打包。

公司验收完成后的**验收凭证提交**不属于上述交付包源码变更，但必须同时满足以下条件：

1. 只修改任务/ADR/验收矩阵/公司手册中的状态与非执行性验收摘要，以及项目状态、风险、决策、路线图和本地知识库镜像；不得修改任何命令、验收合同、代码、测试、迁移、部署脚本、打包脚本或交付物；
2. 明确记录已执行包的文件名、外层 SHA-256、包内 `SOURCE-COMMIT.txt` 和公司脱敏结论，不把凭证提交自身写成包的 `SOURCE-COMMIT`；
3. 原始公司证据继续保留在 `evidence/local-only`，Git 只记录脱敏结论；
4. 验收凭证提交不得触发重打包，也不得把已经验收的包重新绑定到凭证提交；
5. 凭证提交后的仓库文档可以比包内“执行前 PENDING 快照”更新，但必须明确它是对原冻结包的验收结论；若发现需要修改包内执行内容、合同或运行时代码，立即停止关闭流程，原包按普通源码变更规则失效并重新冻结、重打包和验收。

这样，发布包永远绑定发布冻结 SHA；公司验收后的 Git 提交只证明“哪个包、哪个 SHA 在何种边界下通过”，不会反向改变已执行物料。

发布冻结前必须确认本阶段没有待实施的已承诺设计或功能；“provider 已实现但外部 gateway 尚未实现”这类半成品不得进入最终交付包。

### 动态交付物状态规则

项目状态、路线图、任务书和知识库镜像记录范围、门禁和公司验收状态，不记录“当前 ZIP 已生成/尚未生成”这类会在构建动作后立即过期的动态文字。交付物是否存在、是否有效，只以同一目录下的 ZIP、外层 `.zip.sha256`、包内 `SOURCE-COMMIT.txt`、镜像 `MANIFEST.json` 和最终 SHA 复核为准。冻结提交后不得为了补写“已生成”而追加台账提交；公司执行完成后可按上文生成验收凭证提交。除此之外，只要冻结提交后的变更影响包内执行内容或合同，就必须重新走本清单并以新 SHA 重建唯一包。

## 四、交付包生成

- 每个阶段只生成一个最终 ZIP，另附一个外层 SHA-256 校验文件。
- ZIP 中的 `SOURCE-COMMIT.txt`、镜像源提交、Manifest 和外层 SHA 必须对应同一个冻结提交。
- 自动检查 ZIP 不含嵌套 ZIP、真实凭据、敏感环境数据、其他阶段目录或 `docs/project`。
- 自动解包扫描最终 ZIP 内所有部署文本（`*.sh`、Compose YAML、配置模板）：必须为 LF（Unix）换行，并执行 `tools/validate-delivery-package.ps1`；任何 CRLF、`set: pipefail` 或 `invalid option name` 风险都必须在个人电脑阶段阻断。
- 自动检查阶段入口、Ubuntu 手册、部署脚本、回滚说明和结果回传说明完整存在。
- 交付包生成后再次验证主线没有新提交；有新提交则包作废。

### 组件级制品复用过渡规则

- 组件复用只允许按 `CHANGE-AND-ARTIFACT-POLICY.md` 的 Manifest v2、冻结输入摘要、制品 SHA、工具链和来源包自动验证；不得人工判断“源码没改”后直接复制。
- Manifest v2 工具落地前，现有镜像和 JAR 继续绑定同一冻结 HEAD；REL-001A 只改变分类与审查计划，不授权复用。
- 工具落地后，ZIP 的 `SOURCE-COMMIT.txt` 仍绑定本次冻结提交；复用制品同时记录自己的首次构建提交和当前冻结提交下相同的输入摘要。
- Manifest v2 工具落地后，非执行性项目文档变化不要求重建未受影响制品；若文档进入 ZIP，仍须以最终冻结提交重建 ZIP 并复核包内文档。过渡期继续按上一条旧规则处理。

### FE-009A v0.7.0-r2 独立试点补充

- FE-009A 使用 `ReleaseFamily FE-009`，正式包名固定为 `FE-009-remote-ops-v0.7.0-r2.zip`，必须包含 frontend image，并将 `SOURCE-COMMIT`、Manifest、JAR、image tag、各自 SHA 绑定到同一冻结提交。
- 当前入口唯一为 `docs/tasks/FE-009A-重连后撤销死信与资源管理闭环.md`、`docs/adr/ADR-0061-FE-009A撤销代际与受控恢复.md`、`docs/reports/FE-009A-验收矩阵.md` 和 `docs/development/FE-009A-公司补验执行手册.md`；ADR-0058/0060 与旧 FE-009 任务/报告仅作历史/基础说明，旧 FE-009 公司手册不得作为执行入口。
- 包内必须排除 FE-010 POC、`docs/project`、evidence、旧 FE-009 公司执行手册及其他正式 ZIP。
- FE-010 当前为 `DEFERRED / POC_BLOCKED`，不再作为 FE-009 联合出包门槛；FE-009 包是独立受控试点包，不代表公司环境 PASS。
- FE-009A 当前台账状态为 `LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING`；Backend `271 passed / 11 skipped / 5 warnings`、Gateway `74 passed / 2 skipped / 1 warning`、Frontend `15 files / 113 passed`，真实 MySQL 8.4、Java/Maven、Compose daemon、公司浏览器/Guacamole/RDP 和 rollback 仍为 `PENDING`。
- builder、validator、PS5.1 合同和生产 JAR 来源绑定必须在冻结提交上复核；包级有效性只以冻结 SHA、包内 Manifest/SOURCE-COMMIT、JAR/image SHA 和 validator 结果判定。
- FE-009B 当前台账状态为 `LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING`；Backend `291 passed / 11 skipped / 5 warnings`、Gateway `74 passed / 2 skipped / 1 warning`、Frontend `15 files / 114 passed`，Ruff check/mypy、涉及文件 format、typecheck/lint/format:check/build、Shell 合同、当前包 JAR realpath/SHA、无 binder legacy-r2 rollback 编排和临时目录 `r3→r2→r3` 回归通过。Backend 全量 format 仅剩既有无关迁移 `0014/0015` 漂移，未重排无关文件。Java/Maven、真实 MySQL 8.4、Compose daemon、公司浏览器/Guacamole/RDP 和公司 rollback 仍为 `PENDING`。
- FE-009B 当前公司入口为任务书、ADR-0062、验收矩阵和 `FE-009B-公司补验执行手册.md`；r2 仅作 FE-009A 历史支持。当前状态为 `PACKAGE_BUILDER_READY / COMPANY_PENDING`，Java/运行时补验和冻结复审仍是关闭条件；本次实现未修改 `evidence/local-only`。

### FE-009C v0.7.0-r3 受控试用补充

- 当前入口为 FE-009C 任务书、ADR-0064、验收矩阵、公司受控试用执行手册、运维快速使用手册和脱敏反馈模板；FE-009A/FE-009B 为继承支持，FE-010 排除。
- 当前状态为 `LOCAL_GATES_PASS / PACKAGE_PENDING / COMPANY_PENDING`。本机 Backend `307 passed / 12 skipped / 5 warnings`、Gateway `74 passed / 2 skipped / 1 warning`、Frontend `15 files / 115 passed`；Ruff/mypy、受影响文件 format、typecheck/lint/format:check/build、33 个部署 Shell 的 `bash -n`、Windows PowerShell 5.1、validator 合同和 FE-009B JAR/rollback 回归通过。
- Backend 全量 format 仅剩既有无关迁移 `0014/0015` 漂移，未重排无关文件；公司 Java/Compose、真实 MySQL/PVE、浏览器/Guacamole/RDP、rollback、包级 smoke 和受控试用保持 `PENDING`。
- FE-009C 申请前按需刷新必须保持 900 秒 fail-closed、DEDICATED≤1、POOL≤2、只读 PVE、事务外 provider I/O 和刷新后原租约事务重校验；不得以本机 fake/SQLite/模板替代公司证据。

### FE-012 v0.9.0-r1 累计内部试用发布补充

- FE012-05B/FIX-01～04 已合入 `main` 并完成 Spec/Standards 双轴复审；旧 FE-009 validator 的真实源码树
  敏感扫描误报已修复，白名单仅接受 Java 源文件中的非引号 `setting(*_PROPERTY|*_ENV)` 标识符解析器引用，硬编码/引号值
  继续 fail-closed。`test-fe009-validator.ps1` 正向/负向回归必须保持 PASS。
- FE012-07 使用专用 `tools/build-fe012-package.ps1` 和 `tools/validate-delivery-package.ps1` 生成
  唯一 `FE-012-remote-ops-v0.9.0-r1.zip`。包内必须包含 backend/gateway/frontend、正式 `deploy/p2-003`
  （不含 `fe012-04-poc`）、生产扩展 JAR、linux/amd64 离线镜像、FE012 任务/ADR/报告/公司手册；必须
  排除 evidence、`.agents`、`docs/project`、POC 目录、真实凭据和嵌套 ZIP。
- 根 `SOURCE-COMMIT.txt`、镜像 `SOURCE-COMMIT.txt`/`MANIFEST.json`、JAR Manifest/sidecar、根
  `MANIFEST-SHA256.txt` 与外层 `.zip.sha256` 必须绑定同一个完整冻结 SHA；部署文本和根 Manifest 必须
  UTF-8 无 BOM、LF-only。冻结后任何包内代码、脚本、合同或文档变化都使包失效，必须重新冻结和重建。
- 公司唯一执行入口为 `docs/development/FE-012-公司累计试用执行手册.md`。公司只导入包内镜像，不 pull/build；
  现场必须完成人工累计浏览器、真实 Windows RDP/RDPDR、原生 Guacamole 文件选择器上传/下载、四策略、
  并发/磁盘/kill switch、审计/清理和 rollback/redeploy。未取得脱敏证据的字段保持 `COMPANY_PENDING`。

### FE-012 r5 回滚基线与 r6 累计候选发布补充（2026-09-09）

- r1～r4 均为历史失败/失效制品，不得覆盖。FE-012-19 分为两个独立发布阶段：RB-BASELINE 每个冻结只生成
  `artifacts/fe012-r5/FE-012-remote-ops-v0.9.0-r5.zip`；CONTROLLED-RELEASE 每个冻结只生成
  `artifacts/fe012-r6/FE-012-remote-ops-v0.9.0-r6.zip`。r5 只作批准回滚基线，r6 才是正式试用候选。
- FE012-14 已通过本机 transfer-status 失败恢复、旧 monitor 代次/取消隔离、decorated socket 恢复和
  固定拒绝归因门禁；FE012-15 已通过到期 revoke-worker 真实入口、只读 Provider/TLS stub、刷新预算/新鲜度
  及 DEDICATED/POOL 负向门禁。ADR-0067 将只读 Proxmox 出口边界扩展到 API 与 revoke-worker，两者必须在
  公司按包内手册核对 `proxmox-egress` 成员、CA/Token 存在性和真实 PVE 可达性。
- r5、r6 各自构建前必须在其冻结 SHA 上重建生产 JAR 和八项 `linux/amd64` 镜像，根 `SOURCE-COMMIT.txt`、镜像
  `SOURCE-COMMIT.txt`/`MANIFEST.json`、JAR Manifest、根 `MANIFEST-SHA256.txt` 与外层 `.zip.sha256`
  四联一致；`ADR-0066` 与 `ADR-0067` 均必须入包，FE-012-04 POC runtime/manifest/JAR/镜像必须排除。
- r6 公司入口必须包含 FE012-14/15 字段：状态失败恢复和拒绝原因、旧 monitor 隔离、worker PVE 出口、刷新预算、
  DEDICATED/POOL 到期复用与 PVE 异常 fail-closed。公司真实 Windows/RDPDR、审计、目录清理、到期复用和
  rollback/redeploy 未取得脱敏证据前，r6 仍为 `COMPANY_PENDING / RELEASE_BLOCKING`，不得标记
  正式试用 PASS。

## 五、公司环境验收

- 公司 Ubuntu、预生产、医院网络和生产环境必须分别记录证据。
- 本地或离线验证不得代替公司现场验证。
- 现场结果必须保留脱敏日志、版本、状态和失败原因；没有证据时保持 `PENDING`。
- 只有现场验收、风险关闭条件和回滚检查全部满足后，才能关闭任务。

## 六、项目经理最终签核顺序

```text
规格矩阵通过
  → 代码/测试审查通过
  → 主线冻结
  → 单一 ZIP 生成
  → ZIP/Manifest/SHA 复核
  → 公司环境执行
  → 脱敏证据回传
  → 更新状态并关闭风险
```
