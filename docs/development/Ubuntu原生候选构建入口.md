# Ubuntu 原生候选构建入口（TOOL-BUILD-001 T1）

状态：T1 核心修复候选待独立复审；Linux/现有 Docker daemon 等价构建仍待独立 VM 窗口验证。适用平台为 `linux/amd64`；T1 只生成完整候选输入，不发布正式 ZIP、不部署业务服务。

## 入口和支持范围

```text
python3 tools/build-native-candidate.py \
  --source-commit <40 位冻结提交 SHA> \
  --image-tag <新候选 tag> \
  --output-directory /var/lib/remote-ops-builder/candidates/<新目录> \
  --api-baseline-image <现有 API baseline> \
  --gateway-baseline-image <现有 Gateway baseline> \
  --legacy-reference /受控绝对路径/approved-reference.json \
  --legacy-reference-sha256 <预先批准的 64 位 SHA-256>
```

入口要求当前 Git worktree clean 且 `HEAD` 等于 `--source-commit`。`--legacy-reference` 是源码之外的已批准 JSON 对照输入；执行时必须同时提供预先固定的 SHA-256，工具会核对绝对路径、普通文件、单链接身份、读取前后身份和 JSON schema。输入中的 `APPROVED` 只作一致性检查，不能代替外部批准凭证。tracked `native-build.json` 只记录该输入合同，不记录某次运行的动态结果。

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

API/Gateway 还要求同提交批准的 legacy 受控源、verifier 和完整最终 metadata 清单（路径/type/mode/uid/gid/文件 hash）。reference 的 baseline ID 用于依赖/RootFS 继承，reference image ID 用于同提交最终内容对照，两者分别校验。

## 本机和公司门禁边界

本机 Windows 只运行 Python 逻辑、真实文件/Git 检查、严格 Docker adapter、JAR/归档 fixture 和静态门禁。Linux `flock`、`renameat2`、真实 Docker create/commit/save、一次 legacy/native 对照、八 TAR load/消费和公司验收不在本机结果中。完成本地实现不等于现有 daemon 构建、部署、业务运行或正式发布通过；这些结果由后续固定 VM 任务分别登记。
