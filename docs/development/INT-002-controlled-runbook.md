# INT-002 受控环境联调手册

日期：2026-07-31
适用环境：公司 Ubuntu 24.04 受控环境；不适用于个人电脑、医院网络或生产环境
状态：联调准备完成，现场验证待执行

## 1. 目的与判定边界

本手册用于在公司 Ubuntu 上验证飞书多维表格医院主数据同步。它验证的是“真实应用配置 + 受控网络 + MySQL 8.4 运行时”的组合，不把本地 Fake provider、脱敏测试或 Docker 镜像导入结果写成现场通过。

INT-002 的同步方向是单向的：

```text
飞书 Base（唯一主数据源）
        ↓
应用同步服务
        ↓
MySQL hospitals / sync_runs / sync_errors
```

平台不提供医院主数据新增、改名、删除接口，也不把远程接入配置写回飞书。

## 2. 进入现场联调的前置条件

### 2.1 交付包与运行时

DEV-002 的 MySQL 8.4 r9 包只能证明数据库迁移、回滚、备份恢复和领域约束，不能单独执行 INT-002。INT-002 需要一个包含以下内容的后续受控执行包：

- 当前冻结提交对应的后端运行镜像（用于启动 FastAPI 和定时任务）；
- 与该镜像绑定的 Alembic `20260731_0004` 迁移；
- API/任务 Compose 服务或等价的统一启动入口；
- `deploy → migrate/upgrade → status → sync verification` 的说明和回滚步骤；
- Manifest、SHA-256、源码提交绑定和单一总 ZIP。

公司 Ubuntu 不安装 Python/Node，不执行 `pip install`、`npm ci`、`docker pull` 或 `docker build`。如果交付包仍只有 `mysql` 和一次性 `backend-validator` 服务，应判定为“无法开始 INT-002 现场联调”，不得用手工启动宿主机 Python 代替正式运行时。

### 2.2 Ubuntu 基线检查

以下检查不得输出或回传 `.env` 内容、Token、密码、医院名称、地址、IP 或域名：

```bash
cat /etc/os-release
dpkg --print-architecture
docker --version
docker compose version
timedatectl status --no-pager
df -h
free -h
```

必须满足：Ubuntu 24.04、`amd64`、Docker/Compose 可用、时间同步正常、磁盘有足够空间。公司网络还必须允许应用访问配置的飞书 API 基地址；DNS 可解析不等于 HTTPS 或权限验证通过。

### 2.3 数据库与迁移

- 使用现有已验收的 MySQL 8.4 业务库或受控新库，不连接 P0 Guacamole MySQL 8.0。
- 运行 `alembic upgrade head` 后确认包含 `20260731_0004`。
- 应用连接使用 UTC、InnoDB、`utf8mb4`；不得把真实数据库口令写入 Git 或回传日志。
- 同步验证前保存受控环境备份标识；不得在没有备份的情况下执行破坏性清库。

## 3. 飞书应用、Base、表和字段要求

### 3.1 应用与权限

受控环境管理员需要在飞书租户内确认：

1. 使用企业自建应用，应用已启用并由租户管理员授权；
2. 应用能够获取 `tenant_access_token`；
3. 应用对目标 Base/数据表具有最小只读记录权限，并且该 Base 已授权给应用；
4. 若使用视图过滤，应用对目标视图具有读取权限；
5. 应用没有被要求使用个人用户 Token，INT-002 仅使用受控服务配置的应用身份；
6. 记录权限配置、授权范围和权限验证时间，但不得记录 Token 或 Secret。

具体权限名称以当前飞书开发者控制台/API 返回为准；如果返回权限不足，应记录脱敏 HTTP 状态/错误码并停止，不扩大权限或改代码绕过权限控制。

### 3.2 运行时配置

真实值只在公司 Ubuntu 的受控 `.env`、Secret 文件或等价的密钥注入机制中提供：

| 配置 | 用途 | 要求 |
|---|---|---|
| `APP_FEISHU_APP_ID` | 自建应用身份 | 必填，不回传 |
| `APP_FEISHU_APP_SECRET` | 获取租户访问令牌 | 必填，禁止日志输出 |
| `APP_FEISHU_BASE_APP_TOKEN` | 目标 Base | 必填，禁止日志输出 |
| `APP_FEISHU_BASE_TABLE_ID` | 目标数据表 | 必填，禁止日志输出 |
| `APP_FEISHU_BASE_VIEW_ID` | 可选目标视图 | 只有实际使用视图时填写 |
| `APP_FEISHU_BASE_FIELD_MAPPING` | 字段映射 JSON | 与实际字段逐项核对 |
| `APP_FEISHU_SYNC_PAGE_SIZE` | 分页大小 | 不超过代码允许上限 |
| `APP_FEISHU_SYNC_TIMEOUT_SECONDS` | 单次请求超时 | 按公司网络实测调整 |
| `APP_FEISHU_SYNC_MAX_RETRIES` | 有限重试次数 | 不得无限重试 |
| `APP_FEISHU_ALLOWED_TENANT_KEYS` | 租户限制（如启用） | 只写非敏感标识 |

`APP_DATABASE_URL`、MySQL 用户和密码按现有 Ubuntu 受控部署规范配置。不要把完整 `.env` 复制回个人电脑。

### 3.3 最小字段映射

目标表必须能提供以下逻辑字段，实际显示名称可以不同，由映射配置绑定：

| 逻辑字段 | 必填 | 推荐类型 | 验证要求 |
|---|---:|---|---|
| `record_id` | 是 | 飞书系统记录 ID | 不为空、稳定 |
| `external_hospital_id` | 是 | 文本/编号 | 业务唯一、稳定、不可用医院名称替代 |
| `name` | 是 | 文本 | 不为空 |
| `source_status` | 否 | 文本/单选 | 停用值需与业务约定一致 |
| `source_updated_at` | 否 | 日期时间/时间戳 | 可解析为 UTC；格式错误只影响该条记录 |

旧配置中若仍有 `region` 映射键，平台会兼容加载但忽略；同步不会读取该字段或其元数据。

字段名称、类型、视图过滤和唯一标识必须在受控记录中以脱敏逻辑名确认。不要将真实医院名称、Base 链接或字段值写入项目仓库。

## 4. 受控联调步骤

### 4.1 发布前

1. 在公司工作机校验总 ZIP 外层 SHA-256。
2. 在 Ubuntu 解包到新版本目录，校验 `MANIFEST-SHA256.txt` 和源码提交绑定。
3. 创建或复制受控 `.env`，权限设为 `600`；只替换占位值，不改 Compose 项目名或已有数据库卷。
4. 执行统一部署入口的 `preflight`/`deploy`，确认 API、任务和 MySQL 服务健康。
5. 执行 Alembic 迁移并记录 revision；失败立即停止，不触发同步。

### 4.2 连接与最小权限

1. 以管理员身份完成飞书登录，确认本地用户角色为 `ADMIN`；普通运维用户不能触发同步。
2. 从应用日志或受控检查结果确认只请求租户 Token 和 Base 记录读取接口；日志不得出现 Authorization、Secret 或原始字段 payload。
3. 首次只使用脱敏/测试记录或经授权的最小范围视图；不要一开始读取全量业务数据。
4. 若需验证约 4000 条规模，应使用经过批准的脱敏数据集或受控结果计数，回传仅保留数量、耗时和错误码。

### 4.3 同步与可见性验收

按以下顺序执行，每步保存脱敏结果：

1. **首次同步**：记录 `records_read/created/updated/deactivated/failed` 和最终状态。
2. **重复同步**：不改变源数据再次触发，确认不产生重复医院。
3. **改名**：仅修改一条测试记录名称，确认按 `external_hospital_id` 更新而不是新增。
4. **坏记录继续**：提供一条缺少唯一标识或名称的测试记录，确认该条写入 `sync_errors`，其他有效记录继续。
5. **源停用**：将一条源记录改为停用值，确认本地医院软停用，不删除远程环境、租约或审计历史。
6. **源缺失**：在完整读取成功的前提下移除一条测试记录，确认本地标记为 `MISSING`/停用；如果分页中途失败，不执行缺失停用。
7. **源不可用**：临时阻断或使用受控故障替身，确认返回 `SYNC_SOURCE_UNAVAILABLE`、批次终态明确且最近成功缓存仍可读。
8. **并发触发**：两个管理员同时触发，确认最多一个运行，另一个返回 `SYNC_ALREADY_RUNNING`，不产生错误空闲批次。
9. **普通用户目录**：全量同步后的未接入医院、无远程环境、`CONFIGURING`、`PAUSED` 医院均不显示；至少有一个 `ENABLED` 远程环境的医院显示。
10. **管理员目录**：管理员能查看全部同步医院，并按未配置、配置中、已启用、已暂停筛选。
11. **主数据边界**：确认 `hospitals` 没有 `remote_enabled` 字段，平台没有医院主数据 CRUD，也没有向飞书回写。
12. **失败收尾**：制造数据库或应用异常，确认 `sync_runs` 最终为 `FAILED`/`SOURCE_UNAVAILABLE`/`PARTIAL` 等明确终态，`sync_errors` 与审计记录可查询，锁不会永久残留。

### 4.4 定时任务

手动同步通过后，再启用每小时任务。第一次只运行一个周期并观察：

- 是否出现重叠运行；
- 失败重试是否有上限；
- 任务日志是否脱敏；
- 任务失败是否保留最近成功缓存；
- 时区是否按 UTC 记录。

不要把定时任务的首次成功当作医院联调或生产就绪；网络、权限和数据规模仍需持续观察。

## 5. 脱敏证据模板

将以下模板复制到公司受控记录中，回传个人仓库时只保留不含敏感值的结论：

```text
INT-002 controlled verification
Package/source commit: <非敏感版本与提交短哈希>
Environment: company Ubuntu 24.04 / amd64
Runtime: API image <版本>; MySQL 8.4; Alembic <revision>
Executed at (UTC): <时间>
Feishu tenant/app: <已授权/未授权，不写 ID/Secret>
Base/table/view: <已核对/未核对，不写链接或真实名称>
Network: DNS=<PASS/FAIL>; HTTPS=<PASS/FAIL>; permission=<PASS/FAIL>
First sync: status=<...>; read=<数量>; created=<数量>; updated=<数量>; deactivated=<数量>; failed=<数量>
Idempotency/rename: <PASS/FAIL>
Bad record continuation: <PASS/FAIL>
Soft deactivation/missing: <PASS/FAIL>
Source unavailable cache retention: <PASS/FAIL>
Concurrent trigger protection: <PASS/FAIL>
Ordinary directory visibility: <PASS/FAIL>
Admin directory/filter: <PASS/FAIL>
No remote_enabled master field / no write-back: <PASS/FAIL>
Failure terminal-state/audit: <PASS/FAIL>
Hourly schedule observation: <PASS/FAIL/PENDING>
Sanitized evidence paths: <受控路径，仅回传文件名或摘要>
Open blockers/risks: <...>
Overall: <PASS / CONDITIONAL PASS / PENDING / BLOCKED>
```

不得回传真实医院名称、医院编号、Base 链接、Token、Secret、Authorization、手机号、IP、域名、原始字段 payload 或完整 `.env`。

## 6. 回滚与阻塞处理

- 应用发布失败：停止新 API/定时任务，保留现有数据库和上一版本镜像；不删除同步缓存。
- 同步数据异常：停止定时任务，保留最近成功缓存和 `sync_runs/sync_errors`，由管理员确认后再重试。
- 数据库迁移失败：按交付包说明回到上一个应用版本；未经项目经理确认不得降级或删除 `hospitals`、远程环境、租约和审计数据。
- 飞书权限不足、网络不可达、字段映射不一致或没有后端运行镜像：状态为 `BLOCKED`，不得扩大权限、修改真实数据或将本地测试结果升级为现场通过。

当前已知阻塞是：DEV-001/DEV-002 交付包只提供 MySQL 和一次性验证镜像，还没有可在公司 Ubuntu 上运行 INT-002 API/定时任务的正式后端运行包。因此本手册完成后仍需要单独的后端运行时交付包，或在下一份统一总包中补齐该能力。
