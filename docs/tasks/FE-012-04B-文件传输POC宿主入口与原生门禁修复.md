# FE-012-04B：文件传输 POC 宿主入口与原生门禁修复

状态：`LOCAL_PASS / POC_PACKAGE_READY / COMPANY_PENDING / NON-DELIVERY`

最后更新：2026-08-30

任务基线：`d9851d535ec056d37e17bd9f5bac4d66f30ea5bc`

候选验证物：`FE-012-04-POC-NON-DELIVERY-v0.5.1.zip`

变更分级：`RC-CRITICAL / POC_ONLY`

## 1. 背景与现场结论

公司按 v0.5.0 runbook 从全新目录、全新 Compose project 和命名卷执行时，确认
DEF-POC-01～04 已获得运行时修复证据，但在 `smoke-rest-tree.sh` 的宿主 HTTPS 就绪探测处被
DEF-POC-06 阻断。`companion` 和 `guacamole` 只挂 `internal: true` 网络，同时声明 loopback
`ports`；Docker 保留 HostConfig 声明却不建立有效宿主端口映射，导致 `docker port` 为空、
`NetworkSettings.Ports` 无绑定、宿主 curl 失败。公司按 fail-closed 要求停止，文件传输 12 字段
只有 `POC_PACKAGE_OR_SOURCE_MATCH=PASS`，其余保持 `PENDING`，`POC_RESULT=PENDING`。

个人电脑上的同镜像差分实验已重现相同行为：仅 internal 网络时 HTTP 000，普通 bridge 时 HTTP
200。此前本机运行目录旁存在未入包的 `local-smoke-proxy.py`，且 v0.5.0 没有断言 8184/8443
必须由本次 Compose 的精确容器发布；因此包外代理可以污染烟测。v0.5.0 的原生运行时 PASS 声明
作废，不得作为 v0.5.1 证据继承。

v0.5.1 首次精确包运行进一步确认：把两个服务同时加入一张 `ICC=false` 入口网会让 Guacamole 对
`companion` 的解析落到不可达入口路径，导致 handoff 后 token 兑换返回 403。故任务范围在实现中
收敛为两张单成员入口网；这不是扩大业务范围，而是同时满足原生端口发布与唯一内部控制路径的必要
拓扑修正。

另有文档缺陷：包外公司 AI 提示词误用了 FE-010 协作字段族。FE-012-04 的权威字段必须是本任务
第 8 节列出的文件传输字段族。

## 2. 目标

1. 恢复只服务于宿主 loopback HTTPS 的非 internal 单成员 ingress；
2. 保持数据库、guacd、扩展控制和 RDP egress 的既有隔离边界；
3. 在 REST smoke 前证明端口映射属于本次 Compose 的精确 `companion`/`guacamole` 容器；
4. 防止旧容器、旧网络、宿主代理或其他 listener 伪造烟测 PASS；
5. 统一任务书、包内 runbook/template、包外公司提示词的文件传输 12 字段；
6. 生成绑定新源码、Manifest 和外层 SHA 的 v0.5.1 非交付 POC 包。

## 3. 范围内修改

### 3.1 网络拓扑

- 新增 `fe012-04-poc-companion-ingress` 与 `fe012-04-poc-guacamole-ingress` 两张非 internal bridge；
- 固定 `com.docker.network.bridge.enable_ip_masquerade=false`；
- 固定 `com.docker.network.bridge.enable_icc=false`；
- 每张入口网只包含对应的一个服务，两个浏览器服务不得共享入口网；
- 两个宿主端口继续只绑定 `127.0.0.1`；
- `extension-control` 仍是两服务按 `companion` hostname 通信的唯一内部控制路径；
- MySQL 不加入 ingress/RDP 网络，guacd 不加入 ingress/db/extension-control 网络。

### 3.2 原生运行时门禁

- 新增包内 runtime ingress gate；
- 通过 Compose 解析精确容器 ID，不按模糊名称猜测；
- 对 `companion:8443` 和 `guacamole:8443` 检查 `docker inspect` 的宿主绑定分别等于
  `127.0.0.1:${FE012_04_POC_COMPANION_BIND_PORT}` 与
  `127.0.0.1:${FE012_04_POC_BIND_PORT}`；
- 确认两个容器分别加入自己的单成员 ingress，且运行时网络 options 与静态合同一致；
- 该门禁必须在任何 127.0.0.1 curl 前运行；失败立即停止；
- 门禁不得打印 Token、Cookie、密码、证书或真实 RDP 输入；
- `deploy.sh` 对四个精确服务使用 `--force-recreate`，不允许旧容器保留额外网络。

### 3.3 防污染合同

- 静态合同必须在删除任一 ingress、设为 internal、共享/扩大成员、放宽 masquerade/ICC 时变红；
- 运行时合同必须在端口未发布、发布到非 loopback、端口由错误容器/进程占用时变红；
- 精确包验证只能调用包内脚本，不启动或依赖包外代理；
- 从全新解压目录和 v0.5.1 独立 project/命名卷运行；不得复用 v0.5.0 容器、网络或数据卷。

### 3.4 文档与版本

- v0.5.1 的 Compose project、MySQL 命名卷和清理指令全部版本化；
- 公司 AI 提示词只列文件传输 12 字段；
- v0.5.0 标记为 `POC_BLOCKED / INVALIDATED_BY_DEF_POC_06`；
- 所有本机和包结果只允许推进至 `POC_PACKAGE_READY / COMPANY_PENDING`。

## 4. 明确排除

- 不实现 FE012-05 正式文件传输；
- 不生成最终 `v0.9.0-r1`；
- 不改变文件传输业务策略、事件协议、目录模型或 Windows 配置；
- 不修改正式 P2-003 运行栈；
- 不把本机 Docker 或模拟 RDP 结果写成公司字段 PASS；
- 不要求公司手工改网络、手工灌 SQL、重建 JAR 或运行包外代理。

## 5. 红灯与回归测试

修复前必须有 agent 可运行的确定性红灯，至少覆盖：

1. 当前 v0.5.0 Compose 的两个浏览器服务仅挂 internal 网络；
2. validator 错误禁止非 internal 单成员 ingress；
3. 缺少当前容器端口归属门禁；
4. 部署没有 `--force-recreate`；
5. 公司提示词字段与包内模板不一致。

修复后原红灯全部转绿，并在最小 Docker 差分实验中证明 internal-only 负例仍被捕获、修复拓扑正例
可由宿主访问。

## 6. 本机与包门禁

- Java POC/default profile 全量；
- Gateway Python 文件传输测试；
- 装配合同与负向 fixture；
- Shell 语法、PowerShell 5.1 validator、Python validator、Manifest UTF-8/LF/final-LF；
- 精确 v0.5.1 ZIP 外层 SHA 与 `SOURCE-COMMIT.txt`；
- 从精确 ZIP 全新解压、全新 project/卷、无包外代理执行 prepare/preflight/load-images/deploy/status/validate；
- 运行时 ingress ownership、MySQL 23 表、Guacamole→MySQL DNS/TCP、TLS redeem、
  handoff→token→READ ROOT tree 全通过；
- 空白 Docker daemon 只从包内归档载入四个锁定镜像；
- Spec/Standards 双轴审查；
- 验证结束只清理本任务精确 v0.5.1 资源，不触碰其他项目。

## 7. 验收矩阵

| ID | 验收项 | 本机 | 精确包 | 公司 |
| --- | --- | --- | --- | --- |
| 04B-01 | 两张 ingress 非 internal、各仅一成员、masquerade/ICC 均关闭 | PASS | PASS | PENDING |
| 04B-02 | 两个 loopback 端口由本次精确容器发布 | PASS | PASS | PENDING |
| 04B-03 | internal-only、错误成员、错误端口归属负向门禁 | PASS | PASS | 不适用 |
| 04B-04 | force-recreate 阻断旧容器/额外网络污染 | PASS | PASS | PENDING |
| 04B-05 | 原 DEF-POC-01～05 无回退，ROOT tree 烟测可达 | PASS | PASS | PENDING |
| 04B-06 | 文件传输 12 字段在任务、模板和提示词完全一致 | PASS | PASS | PENDING |
| 04B-07 | 精确 v0.5.1 ZIP/Manifest/四镜像/SOURCE-COMMIT 一致 | PASS | PASS | PENDING |
| 04B-08 | 公司真实 Windows RDP 文件传输矩阵 | 不适用 | 不适用 | PENDING |

## 8. 本机实现与审查结论

- 冻结源码：`776aa99020e77f6d881170be7935293f75dfe216`；
- 非交付 POC：`FE-012-04-POC-NON-DELIVERY-v0.5.1.zip`；
- 外层 SHA-256：`76e000702ee6eabbb34f6fa38cc8109d23d37d901f97491873d82e829aef70c0`；
- Java POC/default profile 各 `59 passed`，装配合同 `25 passed`，runtime ingress 单元/负向
  `8 passed`；包内 validator、Manifest、四镜像和 JAR 校验 PASS；
- 精确 ZIP 已在全新空白 Docker daemon 仅载入包内四镜像，并顺序通过 load-images、prepare、
  preflight、deploy、status、validate；运行时确认 MySQL 23 表、Guacamole 到 MySQL DNS/TCP、两个
  loopback 端口精确归属、两张入口网各一成员，以及 handoff→token→READ ROOT tree；
- Spec 轴：PASS，无缺失、错误实现或范围扩张；Standards 轴：PASS，无文档标准违规或阻断性气味；
- 以上只构成 `LOCAL_PASS / POC_PACKAGE_READY`。公司文件传输 12 字段全部保持 `PENDING`，不得由
  本机模拟 RDP 结果代填，且不解锁 FE012-05。

## 9. 公司 12 字段唯一口径

```text
POC_PACKAGE_OR_SOURCE_MATCH=
DYNAMIC_LEASE_POLICY=
WINDOWS_VIRTUAL_DRIVE=
UPLOAD_EVENT_ACCURATE=
DOWNLOAD_EVENT_ACCURATE=
DIRECTION_BLOCKING=
CONCURRENCY_LIMIT=
GLOBAL_CANCEL=
AUDIT_FAIL_CLOSED=
LEASE_DIRECTORY_ISOLATION=
CLEANUP_WITHOUT_RDP_BREAK=
POC_RESULT=
```

任何未执行或证据不足字段保持 `PENDING`。只有包内门禁和全部真实 Windows RDP 业务证据满足任务书
时才允许 `POC_RESULT=PASS`。

## 10. 回滚与公司交接

- v0.5.1 使用全新目录、Compose project、网络和 MySQL 命名卷；
- 任一门禁失败立即执行包内 `rollback.sh --stop` 并回传，不做现场绕行；
- 数据卷删除只按 runbook 的精确确认变量执行；
- 公司回传详细报告与 `CURRENT-VALIDATION.md` 两份 Markdown，顶部状态必须是本轮唯一当前结论；
- 回传必须脱敏，不含真实 IP、域名、医院、VM、账号、凭据、Token、Cookie、证书或业务文件内容。
