# FE012-04 隔离文件传输 POC（POC-NON-DELIVERY）

本目录及其临时 ZIP 只用于 FE012-04 文件传输运行时验证，状态固定为
`POC ONLY / NON-DELIVERY / COMPANY_PENDING`。它不属于正式 FE-012，不得复制到
正式 P2-003 Compose、Guacamole、数据库、Gateway 或正式物料目录。

## 当前可验证边界

- `fe012-04-poc` Maven profile 构建可加载的 POC-only Guacamole JAR，运行时包内路径为
  `runtime/extension/remote-ops-fe012-04-poc.jar`；默认 Maven JAR 排除 POC classes 和
  `guac-manifest-fe012-04-poc.json`，profile JAR 才在根 `guac-manifest.json` 注册 POC provider。
- `Connection.connect()` 返回的 tunnel socket 由 POC decorator 接入，按 Guacamole
  reader/writer 协议精确解释 put/file/body/blob/end、ack/error，并保持 RDP tunnel 与文件流状态分离。
  filesystem index MIME 的根/嵌套 `body/blob/end` 透明通过（包括双向 metadata blob/end），不进入传输审计、方向占用或 kill-switch；
  `audio`、`clipboard`、`audioinput` 等未注册外来流的结构合法 `blob/end/ack/error` 也只原样转发，
  不会进入自有传输状态机或杀死 tunnel。server `body`/`file` 才进入受控下载状态机并只使用安全叶子名。
  Java 测试覆盖外来流向量、方向、并发、审计 fail-closed、取消、元数据生命周期和失败竞态；公司现场
  12 字段仍不由本机测试代填。
- companion 是隔离 HTTPS POC 服务：`/v1/browser/handoff` 设置 HttpOnly/Secure/SameSite=Strict
  的一次性 cookie，`/v1/extension/redeem` 返回合成租约和 drive 参数，`/v1/policy` 支持
  `NO_FILE`、`UPLOAD_ONLY`、`DOWNLOAD_ONLY`、`BOTH`，`/v1/audit` 与 `/v1/kill-switch` 为
  受 secret 保护的运维 seam。请求/响应和审计行上限为 64 KiB，超限 fail-closed。
  `/v1/kill-switch` 只接受 `{"killSwitchEnabled":true|false}`；`true` 取消活动文件流并阻断新流，
  `false` 只恢复新流准入。`/v1/status` 同时返回互为反值的 `killSwitchEnabled` 与 `transferEnabled`，
  旧 `enabled` 字段不会被兼容。`runtime/audit-fault` 是只读窄挂载，只有包内
  `scripts/arm-audit-fault.sh` 可原子写入受限 ASCII generation，用于下一次 START 的一次性 POC 注入。
- transfer root 由 `prepare.sh` 建立为 root-owned 0555；opaque lease 子目录及其固定 `Download`
  子目录预建为配置的 guacd UID/GID、0750。Guacamole 仅以 supplemental guacd group 做路径实在性校验，
  不能写入；companion 拒绝 symlink/root escape。`Download` 子目录是 RDPDR 特殊下载入口的物理目标，
  缺失或权限不符时 `preflight.sh` fail-closed。

本机门禁只证明代码、JAR、Compose、路径和包格式合同；不能证明公司 Windows RDP、真实 guacd
文件事件、虚拟盘行为或现场回滚。公司 12 个字段和 `POC_RESULT` 缺少脱敏现场证据时必须保持
`PENDING`，禁止由 watcher、文件出现/消失或静态常量推断业务 PASS。

## 目录

- `docker-compose.yml`：只含 POC 命名的 MySQL、guacd、companion、Guacamole 服务。
- `scripts/`：`prepare`、`preflight`、`deploy`、`status`、`validate`、`rollback`、`cleanup`、
  `arm-audit-fault`、
  `smoke-runtime-assembly`、原生端口归属门禁、`smoke-rest-tree`、脱敏采集、离线镜像 load，以及 Guacamole runtime
  env wrapper。
- `companion/`：POC companion 镜像定义；源码随包放在 `source/gateway/app/poc/companion.py`。
- `validator/`：本机结构/路径/JAR 检查与分离的 `LOCAL_CONTRACT_*` 输出。
- `templates/`：12 字段公司回传模板，默认全部 `PENDING`。
- `tools/`：拒绝脏树、运行 Maven profile、固定 ZIP 元数据并验证归档的 builder/validator；
  `validate-package-runtime.ps1` 从候选 ZIP 解压目录加载包内镜像并只启动 guacd，读取真实
  `docker inspect` 后调用 `validate_guacd_mounts.py`，再以 uid/gid `1000:1000` 对 `/tmp`
  与 `/home/guacd` 执行 stat/create/remove 写入探针。该 validator 确认 `/home/guacd`
  tmpfs、`/transfer` 宿主 Source 与本轮 `runtime/transfer` realpath 的规范化等价关系，且
  guacd 网络集合只包含版本化的 `guac-backend` 与 `rdp-egress`；缺失/额外/错误网络或路径
  会被 fail-closed。Windows Docker Desktop 的 drive/slash/VM 前缀只做受限路径规范化，期望
  值仍来自本轮独立解析的 runtime 目录，不能用 inspect 自身反推。候选 gate 必须完成
  `finally` 精确清理并确认无容器/网络残留；`test_assembly_contract.py` 与对应单元测试是
  无需启动 POC 服务即可运行的装配红绿门禁。

## 本机检查

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'gateway')
python -m pytest gateway/tests/test_fe012_04_file_transfer_poc.py gateway/tests/test_fe012_04_companion.py -q
docker compose --env-file deploy/p2-003/fe012-04-poc/.env.example `
  -f deploy/p2-003/fe012-04-poc/docker-compose.yml config
```

临时包只能由 `tools/build-poc-package.ps1` 生成，名称必须为 v0.5.5-rc3 的
`POC-NON-DELIVERY` 包，并通过 `tools/validate-poc-package.ps1`。builder 会从当前干净 Git
HEAD 建立固定提交 archive，使用 digest 固定的 Maven/Python 输入构建并绑定 JAR/companion
image，携带锁定的 Guacamole 1.6 MySQL schema，最后再次确认 HEAD 未变化且 worktree 干净。
包级 validator 会强制执行候选 ZIP 的真实 Docker runtime gate；Docker 不可用、gate 未执行或
清理不完整均不得输出成功结果。`prepare.sh` 还会原样生成唯一的
`connection.poc-connection.parameter.port=3389`，现场无需手工补 catalog 参数。
随机 secret、私钥、CA、真实 RDP input 和
由 input 生成的 catalog 只存在于解包后的 runtime，不进入 ZIP。

启动隔离 Compose 后，`scripts/validate.sh` 先执行
`scripts/smoke-runtime-assembly.sh`：确认 mysql、guacamole、companion（以及其依赖 guacd）处于
运行状态，使用容器内 secret 查询 `guacamole_db` 恰好 23 张表，并拒绝 Guacamole JDBC/数据库
初始化错误；随后 `scripts/assert-runtime-ingress.sh` 先确认宿主端口由当前精确容器原生发布，
再执行真实的 `scripts/smoke-rest-tree.sh`，访问 companion handoff、用同一 cookie
请求 Guacamole token，最后读取 `connectionGroups/ROOT/tree?permission=READ`，要求恰好出现当前
`poc-connection`。两段烟测都不会输出 token/cookie/secret，不能在 Docker 守护进程不可用时用
静态检查替代。

## 严格边界

- 不连接医院 VPN、公司生产 VM 或真实目标；不提交真实凭据、证书、Cookie、Token、文件或日志。
- 不实现正式文件上传器、病毒扫描、配额或 Windows 本地文件删除。
- 不修改正式 migration、frontend、正式 Compose、项目台账或 `evidence/`。
- POC 只能作为隔离验证物；公司环境执行和正式实现必须重新取得相应证据与审批。
