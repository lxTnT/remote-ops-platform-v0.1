# Ubuntu 原生候选构建入口（TOOL-BUILD-001 T1）

## 2026-10-21 当前采用状态：继续full

T2试点真实auto192.536597487秒，对照同代码shadow113.475665685秒，性能目标未达；证据已独立接收。当前日常继续full，本批不部署rc.4、不追加工具优化或benchmark；原候选和资格依赖保留，来源/完整性门禁不变。详[实测裁定](../reports/TOOL-BUILD-002-auto实测与采用裁定-20261021.md)。下方shadow/auto待执行说明均为历史，不能据此续跑。

## 2026-10-21 当前真实格式适用说明

S0真实shadow完整构建117.14秒后，T2来源reader误拒BuildKit runtime+attestation并存图；修正919已独立双轴及真实原archive/retag消费验证。原native COMPLETE和资格BLOCKED分别保留，见[实际接收](../reports/TOOL-BUILD-002-真实shadow与OCI修正接收-20261021.md)。

当前[任务C1](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)只以匹配修正字节的新freeze做shadow/no reference资格，复用原窗口保护和已校正后验逻辑；不重放旧run、不开auto或业务维护。full默认兼容保持，真实shadow/auto收益和日常采用待后续结果，以下为原执行快照。

## 2026-10-21 TOOL-BUILD-002适用状态

累计b637最小源码已独立Spec/Standards接受；当前只在[任务C](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)绑定真实shadow资格。沿下述原参数额外指定`--reuse-mode shadow`且不传reuse reference，完整四自建制品仍BUILT；full默认/T1兼容保持。资格是隔离builder材料，不是另一个产品候选，不改公司业务运行。

实际资格/耗时及后续auto收益尚未通过，不把CLI支持或合成IO测试视为日常已启用。后续auto需真实资格result SHA与明确来源目录成对绑定，由PM冻结唯一产品来源；不反造旧T1资格、pull或手工拼包。以下T1状态为历史，首版合同见[设计](../design/TOOL-BUILD-002-T2最小复用方案-20261021.md)。

## 2026-10-08适用说明

T1已完成真实验收并作为日常默认：同一固定clean源码native一次，无legacy前置；A0历史源码无native时只用其原入口。T2跨提交组件复用仍未启用。下方描述的实现初始状态仅历史；当前工具验证边界仍见原真实接收报告。

参见[FE-014运行说明](FE-014-root持久化控制说明.md)与[受控验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)。

状态：T1 R2 本机实现候选待独立复审；Linux/现有 Docker daemon 独立构建与一次迁移对照仍待 PM 分配窗口验证。适用平台为 `linux/amd64`；T1 只生成完整候选输入，不发布正式 ZIP、不部署业务服务。R2 合同为 2026-10-04 PM 冻结的“一次迁移对照与日常独立构建”；本机逻辑通过不代表公司通过。

## 入口和支持范围

```text
python3 tools/build-native-candidate.py \
  --source-commit <40 位冻结提交 SHA> \
  --image-tag <新候选 tag> \
  --output-directory /var/lib/remote-ops-builder/candidates/<新目录> \
  --api-baseline-image <现有 API baseline> \
  --gateway-baseline-image <现有 Gateway baseline>
```

入口要求当前 Git worktree clean 且 `HEAD` 等于 `--source-commit`。日常不传 reference 参数，模式为 `validation_profile=native`，legacy 对照状态为 `NOT_REQUESTED`。新提交只构建 native 一次，不要求先运行旧入口。

迁移对照时，在上述命令追加 `--legacy-reference /受控绝对路径/approved-reference.json` 和 `--legacy-reference-sha256 <预先批准的 64 位 SHA-256>`，模式为 `migration-compare`。工具先执行相同的 native 基础校验，再复用最终视图追加对照。两参数只能同时省略或非空成对提供；半对、空值、错误路径/hash/source/baseline/批准记录均拒绝，不退化为 native。reference 是源码之外的已批准 JSON；核对绝对路径、普通文件、单链接身份、读取前后身份和 schema。`APPROVED` 不能代替 PM 外部批准凭证。tracked `native-build.json` 只记录静态合同。

所有 baseline、官方镜像、Maven 镜像和缓存必须已存在于现有 daemon；工具不会 pull、联网补依赖、选择隐式 HEAD、覆盖已有 tag 或覆盖已有输出目录。Frontend、生产 JAR、API/Gateway 离线 rebase 和五个固定官方镜像一次生成，T2 组件复用保持关闭。

`--plan` 也要求完整提交、clean worktree 和 HEAD 身份正确；源身份错误直接拒绝。通过后只读检查 Git、Docker/Maven/cache、baseline、五个官方镜像、Node/npm 和输出目录，并一次列出所有缺项；不创建 run/output、容器或镜像。Windows 只能使用这个计划和纯逻辑测试，不能把计划结果写成 Linux 构建通过。

## 运行阶段和结果

阶段固定为：

```text
PLAN → SOURCE → JAR → IMAGES → EXPORT_VALIDATE → PUBLISH → COMPLETE
```

每次运行拥有一个 32 位 run ID、独占 run 目录和一个轻量 JSON journal。Maven 使用 `docker create` 后立即登记完整容器 ID，再 start/wait/inspect；API/Gateway wheel、源码 manifest、验证脚本和 rebase provenance 均来自同一 Git archive。三个 custom image 用完整 immutable ID 执行 `image save`，随后只调用既有 `tools/rewrite-docker-archive-tag.py`，最后才计算 TAR SHA-256。官方 image 保留固定 upstream tag，并记录 daemon ID、repo digest 和平台。

输出目录只在八项 archive、Manifest、生产 JAR 及各自 hash/validation 校验完成后通过 Linux `renameat2(..., RENAME_NOREPLACE)` 发布。生产 JAR 的可移交路径固定为 `jar/remote-ops-guacamole-extension-0.1.0.jar`，同目录包含 `JAR.sha256` 和 `validation.json`。renameat2、文件系统或锁不支持时固定失败；不得退回 `os.rename`、`os.replace`、`mv` 或 copy-delete。最终有效 image 视图会单次核对 entrypoint、preflight、source manifest 和 Frontend 目录/资源的 mode 与 owner。

`result.json` 至少记录 `schema_version`、`run_id`、`source_commit`、`input_digest`、各阶段状态、制品 hash、owned objects、cleanup 状态、primary failure 和 supplemental evidence 状态。`UNKNOWN` 不会被自动重试。只有输入摘要、baseline/official ID、native 入口/模块字节、工具和阶段 receipt 完全一致时，`--resume-run <run-id>` 才会接续；接续会重新核对受控 Git archive、owner marker、八项 archive 和最终 tag，输入或产物变化固定拒绝。

API/Gateway 预期独立来自冻结 Git archive：完整复制源码文件和每层目录、Git 执行位确定的 0644/0755、目录 0755、root:root、普通文件 nlink=1；PF/entry/runtime 为 0555，verifier/source manifest 为 0644。文件 bytes 和完整 manifest JSON 语义均绑定冻结输入。原安装包 verifier、有效 Config 和 RootFS 前缀检查仍执行。

Frontend 预期来自本 run 实际 dist 完整路径/bytes，优先覆盖固定 nginx baseline 的同名公开文件；只有已记录且未覆盖的 baseline 文件可保留。default.conf 绑定冻结 nginx.conf，主配置保留 baseline 原件及元数据；有效 Config、默认运行设置、端口、healthcheck、labels 和 RootFS 前缀独立校验。baseline 用固定完整 ID 的无网 owned 只读探针；最终完整公开树和两个配置只采集一次，compare 复用该视图。

私有 run 的 `validation/*-view.json` 保留三个组件的 expected/actual 原件及摘要，journal/result 记录 profile 和对照状态，旧 Manifest 保持精确 11 字段。profile/ref 纳入 snapshot/digest，切模式或丢 reference 不允许 resume；证据漂移也拒绝。一次迁移窗口可用现有 native 原件做离线比较，无需重建 native；正式默认切换由 PM 接收真实结果后裁定。换服务器仍需重新确认 daemon/cache/baseline ID、Linux 锁与 no-replace 能力及清理证据。

## 本机和公司门禁边界

本机 Windows 只运行 Python 逻辑、真实文件/Git 检查、严格 Docker adapter、JAR/归档 fixture 和静态门禁。Linux `flock`、`renameat2`、真实 Docker create/commit/save、一次 legacy/native 对照、八 TAR load/消费和公司验收不在本机结果中。完成本地实现不等于现有 daemon 构建、部署、业务运行或正式发布通过；这些结果由后续固定 VM 任务分别登记。
