# FE-012-04E：Docker tmpfs 运行时一致性与原样执行收口

状态：`SCOPE_FROZEN / IMPLEMENTED_LOCAL_GATES_PASS / PACKAGE_CANDIDATE_PASS / COMPANY_BLOCKED / NON-DELIVERY`

最后更新：2026-08-31

任务基线：`299bf2d18c8cd9c06716ccddd0f8807711bddb81`

候选验证物：`FE-012-04-POC-NON-DELIVERY-v0.5.4.zip`

变更分级：`RC-CRITICAL / POC_ONLY`

## 1. 公司证据与判定

公司对 v0.5.3（SHA
`5e065eb903237f4f9e70bd11890d1b0625cc78c0ad8cdd4d89e97f47b2767a5f`，SOURCE
`299bf2d18c8cd9c06716ccddd0f8807711bddb81`）完成包身份、Manifest 97/97、load-images、
prepare、preflight、deploy 和 status 验证；这些字段 PASS。`validate` 在运行时装配段按
fail-closed 停止，浏览器/RDP/四策略矩阵未开始，12 字段只有 `POC_PACKAGE_OR_SOURCE_MATCH=PASS`，
其余保持 `PENDING`。

DEF-POC-11 的决定性事实：

1. v0.5.3 guacd 使用服务级短语法 `tmpfs: [/tmp, /home/guacd]`；
2. 公司 Docker 29.1.3 / Compose 2.40.3 将该写法表示在 `HostConfig.Tmpfs`，容器 `.Mounts`
   只有 `/transfer` bind；
3. v0.5.3 runtime validator 却要求 `.Mounts` 恰有 `/tmp`、`/home/guacd`、`/transfer` 三项；
4. 同目标短语法与长语法并存被 Compose 拒绝；公司隔离实验证明长语法 `type: tmpfs` 会正确
   出现在 `.Mounts`；
5. prepare 仍未生成 `connection.poc-connection.parameter.port=3389`，公司每轮需要手工补参，
   使“原样执行”合同不成立。Guacamole 默认端口虽为 3389，本 POC 仍固定显式值以消除现场变更。

因此 v0.5.3 判定为 `COMPANY_BLOCKED / POC_RESULT=PENDING`，不是公司 PASS；FE012-05 继续阻断。

## 2. 根因与流程缺口

- 产品装配根因：Compose tmpfs 声明和 runtime inspect validator 选择了不同的 Docker 表示层；
- 测试根因：`test_guacd_mounts.py` 手工构造 tmpfs 位于 `.Mounts` 的理想 JSON，没有从候选
  Compose 启动真实容器读取 inspect；
- 发布根因：v0.5.3 builder 明示 POSIX/runtime 段 `SKIPPED/PENDING`，台账仍过早写成
  `PACKAGE_READY`；
- 可复现性缺口：catalog 缺少显式 `port=3389`，必须现场修改且会被下一次 prepare/deploy 覆盖。

## 3. 目标

1. guacd 的 `/tmp` 与 `/home/guacd` 统一使用 Compose `volumes` 长语法 `type: tmpfs`；不声明
   host source，不与服务级 `tmpfs:` 混用；
2. 保持 `read_only: true`、`cap_drop: ALL`、`no-new-privileges:true`、受控 `/transfer` bind、
   guac-backend + rdp-egress 精确网络集合不变；
3. 静态 validator 与 runtime validator 使用同一长语法/inspect 合同，并对短语法、缺失、重复、
   宽泛 HOME、host-backed HOME、错误 Source、额外/缺失网络及安全降级 fail-closed；
4. prepare 固定写入且只写入一次 RDP `port=3389`，preflight、Python validator、assembly/package
   测试同步验证；禁止公司现场补参；
5. 新增候选 ZIP 真实 Docker runtime 硬门禁：必须从解压后的候选物启动精确 guacd 服务并验证真实
   `docker inspect`，不得用手工 JSON 代替；
6. 统一隔离至 v0.5.4，生成绑定最终冻结提交、Manifest、JAR、四镜像和外层 SHA 的唯一非交付 POC 包。

## 4. 已确认的 TDD seam

### 4.1 Compose 静态 seam

- 公共输入：候选源码/ZIP 内 `docker-compose.yml`；
- 公共输出：`fe012_04_validator.validate_compose()` 与 assembly/package validator 判定；
- RED：当前短语法通过静态检查，长语法不被识别；新增测试必须先证明此错误合同；
- GREEN：只接受 guacd `volumes` 中两个无 source 的 `type: tmpfs` target，以及唯一受控 bind。

### 4.2 真实 Docker runtime seam

- 公共输入：从候选 ZIP 解压出的精确 Compose、包内 guacd image archive、临时非敏感运行目录；
- 执行：加载候选镜像，只启动 `guacd --no-deps`，使用唯一版本化测试 project，读取真实
  `docker inspect`，调用包内 `validate_guacd_mounts.py`；
- 公共输出：真实 `.Mounts`、`HostConfig` 和 `NetworkSettings.Networks` 的 PASS/FAIL；
- 必须在 `finally` 清理本轮容器和网络，不删除命名卷、其他 project 或 Docker 全局资源；
- RED：v0.5.3 短语法候选在公司等价 inspect 形态下稳定 FAIL；
- GREEN：v0.5.4 长语法在本机 Linux Docker 上实际形成三条精确 mount 并 PASS；
- Docker daemon 不可用、真实 runtime gate `SKIPPED` 或 cleanup 不完整时，builder 必须失败且不得产出
  `PACKAGE_READY` 候选。

### 4.3 Catalog seam

- 公共输入：`scripts/prepare.sh` 的受控 input files；
- 公共输出：生成的 `runtime/catalog/connection-catalog.properties`；
- RED：当前产物没有 `connection.poc-connection.parameter.port=3389`；
- GREEN：该行恰好一次，缺失、重复、非 3389 均被 prepare/preflight/Python/package 门禁拒绝。

## 5. TDD 纵向切片

### Slice A：显式 RDP port

先对 prepare 产物写 RED，再增加固定 `port=3389`；同步 preflight、catalog validator、assembly 和
runbook。不得新增可由公司任意输入的端口开关。

### Slice B：Compose 长语法 tmpfs

先让当前短语法在新合同测试中 RED；最小改为两个 `type: tmpfs` 长语法 target。真实 `/transfer`
bind 保持第三项，其他服务不改变。

### Slice C：静态与 fixture 负向合同

更新静态解析与单元 fixture，覆盖短语法、重复 target、source、bind/volume 替换、宽泛 `/home`、
移除 read-only/cap-drop/NNP、错误 transfer Source 和网络集合；禁止“同时接受两套表示”。

### Slice D：候选 ZIP 真实 Docker 门禁

新增 PowerShell 5.1 兼容入口，由 builder 在 ZIP 形成后从 ZIP 解压运行；使用候选 image archive 与
Compose，不读取源码目录产物。必须证明：实际 guacd `.Mounts` 恰为两个 tmpfs + 一个受控 bind，
网络恰为两项，清理后无本轮容器/网络残留。故意回退短语法时该门禁必须 RED。

### Slice E：v0.5.4 发布合同

project、volume、两张 ingress、guacd/companion tag、image manifest、包名、SOURCE、文档全部版本化；
默认/POC Java、Gateway Python、POC tools、Compose、Shell、PowerShell、Manifest/LF 与候选 ZIP runtime
门禁全 PASS 后才能标记 `PACKAGE_READY`。

## 6. 明确排除

- 不修改 FE012-05 正式实现或生成 `v0.9.0-r1`；
- 不改变 FE012-04D 已完成的 metadata Java 行为；
- 不关闭 read-only、cap-drop、NNP，不增加宽泛或持久 HOME；
- 不让 runtime validator 同时兼容短/长 tmpfs 表示；
- 不把 fixture、真实凭据、IP、医院、用户名、密码、CA 或文件内容写入 Git/ZIP/日志；
- 不以本机真实 Docker PASS 代签公司 Windows/RDP/四策略字段；
- 不修改或复用 v0.5.3 现场目录、network、volume、catalog 或报告。

## 7. 本机硬门禁

- Java default/POC profile 全量；Gateway Python 全量；POC tools 全量；
- Compose config、Shell syntax、PowerShell AST parser、`git diff --check`；
- catalog port 正负 mutation；tmpfs 长语法正负 mutation；
- 从候选 ZIP 加载精确 guacd image、启动精确 Compose service、真实 inspect、validator、cleanup；
- builder 不得出现 runtime `SKIPPED/PENDING` 后仍成功；
- Spec/Standards 双轴审查无硬 finding；
- 最终组包前更新任务书/STATUS/BACKLOG/ROADMAP，形成最终冻结 SHA，再唯一重建并复验。

## 8. 公司重验

公司使用全新 v0.5.4 目录/project/network/volume：

1. 双端 SHA、SOURCE、Manifest、load-images、prepare、preflight、deploy、status、validate；
2. 确认 catalog 原生包含唯一 `port=3389`，禁止编辑 catalog 或重启绕行；
3. 确认 guacd inspect 三条 mount、两个精确网络及全部 hardening；
4. 执行 smoke-rest-tree 后进入 Windows RDP；
5. drive 根/嵌套目录稳定至少 60 秒；
6. NO_FILE、UPLOAD_ONLY、DOWNLOAD_ONLY、BOTH 每项 fresh handoff；
7. 完成 12 字段。任一 FAIL 立即停止，不修改包继续。

## 9. 验收矩阵

| ID | 验收项 | 本机 | 精确包 | 公司 |
| --- | --- | --- | --- | --- |
| 04E-01 | catalog 固定唯一 `port=3389` 且原样执行 | PASS | PENDING | PENDING |
| 04E-02 | guacd 两个长语法 tmpfs 与既有加固静态合同 | PASS | PENDING | PENDING |
| 04E-03 | 候选 ZIP 真实 Docker inspect/cleanup 硬门禁 | PASS | PASS（临时候选精确包） | PENDING |
| 04E-04 | v0.5.4 Manifest/JAR/四镜像/SOURCE/外层 SHA 一致 | PENDING | PENDING | PENDING |
| 04E-05 | 公司四策略、真实 Windows 文件传输 12 字段 | 不适用 | 不适用 | PENDING |

## 10. 发布判定规则

- 源码与模拟 fixture PASS：`LOCAL_GATES_PASS`；
- 候选 ZIP 真实 Docker runtime 未实际执行或为 SKIP：最多 `PACKAGE_CANDIDATE`；
- 候选 ZIP 的真实 Docker gate、包级 validator 与双轴审查全部 PASS：`PACKAGE_READY`；
- 公司完整 12 字段全部 PASS：`COMPANY_PASS`，届时才可评估解锁 FE012-05；
- v0.5.4 产生后，v0.5.3 永久保留为 `COMPANY_BLOCKED` 历史，不覆盖、不修改、不复用。

## 11. FE-012-04E 实现记录（执行候选）

- 分支：`codex/fe012-04e-runtime-contract`；基线：`2ecf53b`；本轮补丁提交：
  `e916da4e957f09b523d8b359b7c2fe53b70e5209`；实现仅限 FE012-04 POC。
  装配、validator、builder/package tooling、必要 POC Gateway 测试和本任务书。
- TDD RED：新增合同首先证明短语法 `tmpfs:`、缺失/重复/host source、错误
  `/transfer` source、`create_host_path`、安全降级、catalog 缺 port 和缺 runtime gate
  会被旧门禁放过或无法执行；新增 Docker Desktop drive/slash/VM Source 规范化测试先以
  `guacd /transfer source is not the controlled runtime directory` 失败。
- TDD GREEN：Compose 仅保留 `/tmp`、`/home/guacd` 两个无 source 的长语法 `type: tmpfs`
  及唯一受控 `/transfer` bind；prepare/preflight/Python/assembly/package 固定唯一
  `connection.poc-connection.parameter.port=3389`；runtime validator 精确检查三 mount、
  hardening 和两网络，且对 Docker Desktop 允许的受限 Source 表示做规范化等价比较，期望值
  仍来自独立解析的本轮 runtime 目录；package validator 强制调用候选 ZIP runtime gate。
- 本机静态/单元门禁：POC tools `50/50`；Gateway `106 passed/4 skipped`；Java default
  `79/79`；Java POC `79/79`；Compose config PASS；Git Bash `16` 个脚本语法 PASS；
  PowerShell AST `4` 个脚本 PASS；`git diff --check` PASS。Java 行为未改动；公司
  Windows/RDP 12 字段保持 `PENDING`。
- 本轮临时候选 ZIP（仅系统 Temp，不是交付物）在提交
  `e916da4e957f09b523d8b359b7c2fe53b70e5209` 上构建，builder、包级 validator 与真实
  Docker runtime gate PASS；ZIP SHA-256 为
  `22c25aeac2754640f1b94751786ac1d871cd495396c5e38264377b4aa3e6e072`。gate 从 ZIP
  解压目录加载包内镜像，只启动 guacd，真实 inspect 的三 mount、hardening、两网络均
  通过，finally 精确清理后无本轮容器/网络残留。
- builder 失败路径已改为临时候选 ZIP/SHA，只有包级 validator、最终提交和 clean-tree
  全部通过后才提升为正式名称；新增负向合同测试证明 runtime gate 失败路径清理候选物，
  不会提前留下正式 ZIP/SHA。runtime cleanup 的 down、容器残留、两张网络残留检查现在
  各自 best-effort 并聚合错误；清理失败保留无敏感信息的诊断 stage 路径。
- 对同一候选 ZIP 做的合法短语法回退（只将 guacd 两个 tmpfs 改回服务级 `tmpfs:`，保留
  独立 `/transfer` bind）使真实 runtime gate 以 exit `1` 稳定 RED，且清理后无容器/网络
  残留；证明门禁没有同时接受短/长两套表示。
- 候选 ZIP、正式包、主线整合和公司验证不在本执行器范围；最终 `PACKAGE_READY` 由主代理
  在双轴审查、主线冻结和重新组包后判定。上述临时 ZIP 和短语法变体均已清理，不进入 Git
  或 `evidence/`。
