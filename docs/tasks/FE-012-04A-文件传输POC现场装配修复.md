# FE-012-04A：文件传输 POC 现场装配修复

状态：`LOCAL_PASS / POC_PACKAGE_READY / COMPANY_PENDING / NON-DELIVERY`

最后更新：2026-08-30

任务基线：`2559dbdc5903a00348665da119cccf04650d0e54`

候选验证物：`FE-012-04-POC-NON-DELIVERY-v0.5.0.zip`

验证源码：`45075df3d9f6820746c7750d87d247487a4404aa`

候选包 SHA-256：`4ba4eab7b096fd0e72a59c2382317713a7cdc2bc483aa4c2aafd42ad7892f15b`

变更分级：`RC-CRITICAL / POC_ONLY`

## 1. 背景与现场结论

公司使用 `FE-012-04-POC-NON-DELIVERY-v0.4.0.zip` 在批准的隔离环境执行后回传：外层 SHA、
源码提交、Manifest、四镜像离线加载、prepare、preflight 和本机合同均通过，但真实 Windows RDP
矩阵被运行时装配缺陷阻断。12 字段只有 `POC_PACKAGE_OR_SOURCE_MATCH=PASS`，其余业务字段均为
`PENDING`，`POC_RESULT=PENDING`；不得把本任务或本机修复写成公司 POC PASS。

现场报告列出 DEF-POC-01～05。开发侧源码复核确认前四项成立；第五项包含两个叠加缺口：POC 使用
无权限的 `new SimpleUser(username)`，Web UI 按 `permission=READ` 过滤连接；同时动态连接未设置
`parentIdentifier=ROOT`，Guacamole 1.6 的 REST tree 无法把已取回的连接挂到 ROOT。默认 ROOT 组本身
并未缺失。修复必须同时授予且仅授予当前 opaque lease 连接 READ、声明 ROOT 父组，并用真实 REST
tree 烟测证明，不能只验证 `getConnectionDirectory()`。

权威 API 参考：

- `https://guacamole.apache.org/doc/1.6.0/guacamole-ext/org/apache/guacamole/net/auth/AbstractUserContext.html`
- `https://guacamole.apache.org/doc/1.6.0/guacamole-ext/org/apache/guacamole/net/auth/simple/SimpleUser.html`
- `https://guacamole.apache.org/doc/1.6.0/guacamole-ext/org/apache/guacamole/net/auth/simple/SimpleObjectPermissionSet.html`

## 2. 目标

修复 v0.4.0 的五个真实 Compose/Guacamole 装配缺陷，建立能在隔离栈自动证明“数据库可用、redeem
可达、opaque 用户只能看见自己的连接、ROOT tree 可浏览”的运行时烟测，重新生成独立的非交付
v0.5.0 POC 验证物，供公司从全新目录和全新命名卷重跑 12 字段矩阵。

本任务不实现 FE012-05 正式文件传输，不修改正式 P2-003 Compose/数据库，不生成最终
`FE-012-remote-ops-v0.9.0-r1.zip`。

## 3. 必修缺陷

### DEF-POC-01：Guacamole 到 MySQL 的网络

- `guacamole` 必须显式加入隔离 db 网络并继续使用服务名 `mysql`；
- MySQL 不发布宿主机端口，不加入 operator/RDP 网络；
- 增加解析和 TCP/健康证据，禁止依赖现场 `docker network connect`。

### DEF-POC-02：MySQL password file 翻译

- POC entrypoint 必须 fail-closed 读取 `/run/secrets/mysql_password`，拒绝缺失、空值和换行污染；
- 只在容器进程环境中导出官方 Guacamole 1.6 能识别的 `MYSQL_PASSWORD`，不得打印、写 URL、写
  日志或写包内文件；
- 保留 redeem/activity secret 的既有权限和读取合同；增加入口脚本正负测试。

### DEF-POC-03：Guacamole schema 初始化

- 从包内锁定的 Guacamole 1.6 镜像生成或携带与该镜像匹配的 MySQL schema，并通过
  `/docker-entrypoint-initdb.d` 只初始化全新 POC 卷；
- 初始化输入必须进入 Manifest/SHA 合同，不能从网络临时下载，也不能在现场手工执行 SQL；
- 重跑时不得覆盖已有数据；必须验证 23 张核心表或等价、稳定的 schema 完整性信号；
- v0.5.0 使用新的显式 Compose project/volume 命名，不能隐式复用公司保留的 v0.4.0 数据卷。

### DEF-POC-04：companion redeem 的确定性网络路径

- `guacamole` 访问 `https://companion:<port>` 时只能解析到并走
  `fe012-04-poc-extension-control`；
- 不允许 companion 与 guacamole 同时共享 `enable_icc=false` 的 operator-ingress 网络而让 Docker
  DNS 返回不可达地址；宿主 loopback 两个 HTTPS 入口仍必须可用；
- 增加 Compose 拓扑 validator 和运行期 hostname/TLS/redeem 检查，禁止现场摘除/重接网络。

### DEF-POC-05：ROOT tree READ 权限

- opaque lease 用户只获得当前动态连接 ID 的 READ 权限，不获得 UPDATE/DELETE/ADMINISTER，也不获得
  其他连接、用户、组或共享 profile 权限；
- 默认 ROOT group 或显式等价实现必须包含当前连接，且
  `connectionGroups/ROOT/tree?permission=READ` 返回该连接；
- 增加 Java 单测覆盖 ROOT identifiers、有效权限、错误连接不可见和无额外权限；
- 增加真实 Guacamole REST 烟测：handoff → token → ROOT tree，断言恰好出现当前
  `poc-connection`。仅验证 `getConnectionDirectory().get()` 不再满足门禁。

## 4. 防返工门禁

1. 新增一个可由 Agent 无人值守执行的快速装配合同测试，v0.4.0 五项均为红，修复后全绿；
2. 新增隔离 Compose 运行烟测，至少证明：MySQL schema ready、Guacamole 启动无 JDBC 错误、
   companion redeem TLS 可达、REST token 成功、ROOT tree 含且仅含当前连接；
3. `preflight.sh`/`validate.sh` 必须覆盖上述静态与可运行合同；若 Docker daemon 不可用，本轮只能标记
   `LOCAL_RUNTIME_PENDING`，不得以静态 PASS 替代；
4. 包验证器同时校验 v0.5.0 新命名、schema 输入、网络拓扑、entrypoint secret 翻译、JAR profile、
   Manifest UTF-8/LF/final-LF 和公司 12 字段仍全部 `PENDING`；
5. 精确 ZIP 必须在独立解压目录执行 PowerShell/Python 包门禁、空白 Docker daemon 四镜像离线加载、
   Linux/amd64 平台校验以及完整运行烟测；
6. 不得保留 `[DEBUG-*]` 日志、真实输入、secret、CA 私钥、cookie、ticket、catalog 凭据或公司证据。

### 历史红灯记录

以下记录用于证明本任务确实经过“先红后绿”及两次返工门禁，不代表公司现场验收结果：

- 原始 v0.4.0 / `d7206f7` 装配合同：5 项失败，分别对应 DEF-POC-01～05；
- 父级红灯复现：14 个测试中 1 个失败；
- `smoke-runtime-assembly` 形状红灯复现：11 个测试中 1 个失败；
- 本轮补充静态/负向合同在基线 `31340240533e3008e88046ce3ad4809e5d012a29` 上先得到
  18 个测试、6 个失败，随后由实现修复至 18 个全通过。
- 最终 Guacamole→MySQL DNS/TCP 正向合同补齐后，装配合同为 19 个全通过。

上述红灯均为个人开发环境的可重复合同证据；公司 Windows RDP 12 字段仍须按第 9 节从全新
v0.5.0 目录重跑，不能由这些记录代填 `PASS`。

## 5. 允许修改范围

- `deploy/p2-003/fe012-04-poc/**`；
- `gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/poc/**`；
- `gateway/guacamole-extension/production/src/test/java/org/apache/guacamole/remoteops/poc/**`；
- `gateway/guacamole-extension/production/pom.xml`，仅当 POC 测试/构建确有必要；
- `docs/tasks/FE-012-04A-文件传输POC现场装配修复.md`；
- `docs/tasks/FE-012-内部试用运行闭环与租约级文件传输.md`、`docs/project/{STATUS,BACKLOG,ROADMAP}.md`，
  仅用于准确记录本机/包/公司状态。

执行 Agent 必须在开始时进一步列出实际 ownership；未列出的路径不得修改。

## 6. 禁止事项

- 不读取或修改 `evidence/local-only/**`，不接触公司 VPN、PVE、Ubuntu/Windows VM 或真实凭据；
- 不修改正式 `deploy/p2-003/docker-compose.yml`、正式数据库迁移、生产 API/UI 或 FE012-05；
- 不降低 HTTPS、secret 文件权限、非 root UID/GID、目录隔离、audit fail-closed 或 kill-switch 合同；
- 不使用匿名 Guacamole、HTTP、手工 cookie/storage、现场 JAR 重建、网络 attach 或 SQL 灌库作为通过路径；
- 不复用 v0.4.0 的公司现场卷，不删除公司保留数据；
- 不合并、推送、生成正式交付 ZIP、标记公司 PASS 或启动 FE012-05。

## 7. 验收矩阵

| ID | 验收项 | 本机 | 包 | 公司 |
| --- | --- | --- | --- | --- |
| 04A-01 | Guacamole 显式 db 网络，MySQL 无宿主端口/跨域网络 | PASS | PASS | PENDING |
| 04A-02 | password file 安全翻译，缺失/空值/换行负向门禁 | PASS | PASS | PENDING |
| 04A-03 | 全新卷自动完成匹配 Guacamole 1.6 的 schema | PASS | PASS | PENDING |
| 04A-04 | companion hostname 只走 extension-control，TLS redeem 稳定 | PASS | PASS | PENDING |
| 04A-05 | opaque 用户只获当前连接 READ，ROOT tree 可见 | PASS | PASS | PENDING |
| 04A-06 | handoff→token→ROOT tree 真实 Compose 烟测 | PASS | PASS | PENDING |
| 04A-07 | 既有文件传输协议、方向、并发、audit、cleanup 单测无回退 | PASS | PASS | PENDING |
| 04A-08 | 精确 v0.5.0 ZIP、Manifest、四镜像、SOURCE-COMMIT 一致 | PASS | PASS | PENDING |
| 04A-09 | 公司重新完成原 12 字段真实 Windows RDP 矩阵 | 不适用 | 不适用 | PENDING |

本机和包门禁全部通过，只能把任务推进到 `LOCAL_PASS / POC_PACKAGE_READY / COMPANY_PENDING`。
只有公司 12 字段全部有真实证据且 `POC_RESULT=PASS`，才能解锁 FE012-05。

### 本机与包验证记录（2026-08-30）

- Java POC/default profile 各 59 个测试通过；Gateway Python 30 个通过、2 个跳过；装配合同 19 个通过；
- 精确 ZIP 的 PowerShell/Python 验证器、Manifest、SOURCE-COMMIT 与外层 SHA 一致；
- 全新隔离 Compose 卷自动初始化 23 张表，Guacamole→MySQL DNS/TCP、JDBC 日志、companion TLS
  redeem、handoff→token→READ ROOT tree 全部通过，ROOT 仅含 `poc-connection`；
- 空白 Docker daemon 仅从包内归档载入 4 个锁定的 linux/amd64 镜像；
- 最终 Spec 与 Standards 均 PASS。上述证据仍不是公司 Windows RDP 12 字段结果。

## 8. 提交与交接

- 使用独立 worktree/分支，基线必须是本任务书记录的提交；
- 先提交红测试，再做最小完整修复；commit 原子且引用 `FE-012-04A`；
- 执行 Agent 只提交实现，不合并、不推送、不生成正式包；允许生成忽略目录中的非交付候选用于验证；
- 交接必须列出：红灯复现、修改文件、focused/full/Compose/ZIP 门禁、候选包路径和 SHA、残余
  `LOCAL/PACKAGE/COMPANY` 状态，以及未执行的公司 POC。

## 9. 公司重验边界

开发侧复审、主线整合和精确非交付包验证完成后，公司必须从全新目录使用 v0.5.0 新命名资源重跑。
v0.4.0 runtime/卷由公司保留或按原手册另行批准清理，不得作为 v0.5.0 PASS 证据。公司仍使用原
12 字段模板；任何缺证据字段保持 `PENDING`，任何一项真实失败则 `POC_RESULT=FAIL`。
