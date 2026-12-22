# 项目待办

## 下一版（Unreleased）

[协作桌面释放恢复](../tasks/协作桌面释放恢复.md) 已完成本地模拟验证，待独立复核、隔离实机验证和上线确认。

[医院接入信息](../tasks/医院接入信息.md) 已完成本机开发和模拟页面检查，待独立复核及部署确认。

[协作增强及租约医院查询](../tasks/FE-010-05-协作文本与文件中转.md) 同版交付。查询修复已完成本地回归，协作实机验收待恢复。上线前单独确认。

## 2026-12-17 协作增强

[FE-010-05 协作文本与文件中转](../tasks/FE-010-05-协作文本与文件中转.md) 已批准开发，实机验收通过后部署。

## 2026-12-04 当前需求与迭代顺序

公司已部署 [RemoteOps v0.45.0-rc.1](../releases/v0.45.0-rc.1.md)，交付命名授权规则。

| 编号 | 需求 | 类型 | 优先级 | 状态 | 负责人 | 目标版本 | 完成条件 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| AUTH-DOMAIN-005 | 域账号直接认证 | 认证与配置 | P1 | 公司已部署，目录及线上回读通过 | PM / 前后端 | `v0.49.0-rc.1` | 短账号和多后缀直接认证，24 小时域会话，保留用户、组和医院授权。[范围与验收](../tasks/AUTH-DOMAIN-005-域账号直接认证.md) · [部署结果](../releases/v0.49.0-rc.1.md) |
| AUTH-DOMAIN-006 | 域登录异常审计补充 | 登录审计 | P2 | 待安排 | PM / 后端 | 待定 | 对域控返回的其他绑定错误和多个匹配对象细分管理员审计原因，验证失败行为与脱敏展示。 |
| OPT-AUDIT-02 | 租约分配资产历史 | 后端 / 会话审计 | P1 | 公司已部署，隔离生命周期与线上回读通过 | PM / 前后端 | `v0.48.0-rc.1` | 释放和换绑后，历史仍显示各租约分配时的 VM。[范围与验收](../tasks/OPT-AUDIT-02-租约分配资产历史.md) · [部署结果](../releases/v0.48.0-rc.1.md) |
| OPT-UX-15 | 医院目录紧凑卡片 | 前端 / 目录布局 | P2 | 公司已部署，候选和线上回读通过 | PM / 前端 | `v0.47.1-rc.1` | [范围与验收](../tasks/OPT-UX-15-医院目录紧凑卡片.md) · [部署结果](../releases/v0.47.1-rc.1.md) |
| OPT-UX-14 | 目录与操作安全复评整改 | 前端 / 可用性 | P1 | 公司已部署，候选和线上回读通过 | PM / 前端 | `v0.47.0-rc.1` | [范围与验收](../tasks/OPT-UX-14-目录与操作安全复评整改.md) · [部署结果](../releases/v0.47.0-rc.1.md) |
| OPT-UX-13 | 评审余项与品牌整合 | 前端 / 可用性与品牌 | P1 | 公司已部署，实机隔离及线上回读通过 | PM / 前端 / 接口与 Gateway | `v0.46.0-rc.2` | [分工与验收](../tasks/OPT-UX-13-评审余项与品牌整合.md) · [部署结果](../releases/v0.46.0-rc.2.md) |
| OPT-AUTH-06 | 命名授权规则 | 管理端 / 授权与迁移 | P1 | 公司已部署 | PM / 前后端 | `v0.45.0-rc.1` | 一条命名规则维护多家医院，编辑主体、范围和期限，旧逐院权限完整保留。[验收与部署](../releases/v0.45.0-rc.1.md) |
| OPT-AUTH-05 | 编辑医院范围与授权交接 | 管理端 / 授权与审计 | P1 | 公司已部署 | PM / 前后端 | `v0.44.0-rc.1` | 逐院差异预览、同一事务保存、交接对象冲突处理和关联审计。[验收与部署](../releases/v0.44.0-rc.1.md) |
| OPT-AUTH-04 | 授权有效期与撤销影响 | 管理端 / 授权与审计 | P1 | 公司已部署 | PM / 前后端 | `v0.43.0-rc.1` | 单条规则可原位改期，撤销和缩短前预览人员影响，确认时重新核对并发变化。[部署与验收](../releases/v0.43.0-rc.1.md) |
| OPT-AUTH-03 | 医院授权办理与批量配置 | 管理端 / 授权交互及接口 | P1 | 公司已部署 | PM / 前后端 | `v0.42.0-rc.2` | 单一对象可一次授权到多家医院，旧授权期限保留，竞态时要求重新预览；入组预览、实际范围反馈与按医院独立核查均已交付。[部署与验收](../releases/v0.42.0-rc.2.md) |
| OPT-UX-11 | 站内使用手册 | 管理端及运维端 / 使用指引 | P1 | 公司已部署 | PM / 前端 | `v0.41.0-rc.2` | 可搜索的分角色图文手册、业务页面章节直达及等待授权指引。[验收与部署](../releases/v0.41.0-rc.2.md) |
| OPT-UX-10 | 会话排障与资产页面优化 | 管理端及运维端 / 交互 | P1 | 公司已部署 | PM / 前端 | `v0.40.0-rc.1` | 看板首屏可定位租约与释放异常，审计分类直达并保留查询，个人历史可查看详情及再次申请，资产详情和环境卡片突出可操作信息。[验收与部署](../releases/v0.40.0-rc.1.md) |
| OPT-UX-09 | 医院目录、品牌登录与仪表盘 | 运维端及管理端 / 界面与统计 | P1 | 公司已部署 | PM / 前后端 | `v0.39.0-rc.1` | 目录首屏显示医院卡片，桌面多列与窄屏单列可搜索和收藏。默认域登录，支持切换本地登录。管理员可查看近 7 或 30 天每日工作空间占用峰值，点选日期查看相应租约。[验收与部署](../releases/v0.39.0-rc.1.md) |
| OPT-PVE-01 | Windows 资产逐台配置自动启停 | 资产管理与调度 | P1 | 公司已部署，专属单机已验收 | PM / 前后端与部署 | `v0.37.0-rc.4` | 默认开启、逐台关闭、真实 RDP、双向文件及释放后自动恢复可申请均已验证。共享资产的跨医院电源调度待后续验证。[验收与部署](../releases/v0.37.0-rc.4.md) |
| OPT-PVE-02 | Windows VM 磁盘快照创建与恢复 | 管理端 / PVE 集成 | P1 | 公司已部署 | PM / 前后端与运维 | `v0.38.0-rc.3` | 10 台能力已核实；一台实际恢复并通过 RDP 精确读回原标记，已覆盖跨医院连接、保留租约及归属变化。[验收与部署](../releases/v0.38.0-rc.3.md) |
| AUTH-DOMAIN-004 | 域短账号和跨后缀 UPN 登录 | 认证及配置 | P1 | 公司已部署 | PM / 后端与部署 | `v0.36.1-rc.1` | 已在公司目录核对跨后缀身份及既有授权。[验收与部署](../releases/v0.36.1-rc.1.md) |
| OPT-CFG-01 | 平台设置与同步控制 | 管理端、运维端、worker 与部署 | P1 | 公司已部署 | PM / 前后端 | `v0.36.0-rc.1` | 时长策略、飞书周期及立即同步、脱敏接入状态和既有配置直达均已交付。见[验收与部署](../releases/v0.36.0-rc.1.md)。 |
| OPT-AUTH-02 | 医院授权办理与核对 | 管理端及运维 / 前后端 | P1 | 公司已部署 | PM / 前后端 | `v0.35.0-rc.1` | 授权管理支持按用户或组设置医院。在用户组管理添加成员即可继承有效范围，实际可见医院和剩余来源可在页面核对。见[验收与部署](../releases/v0.35.0-rc.1.md)。 |
| OPT-UX-07 | 医院目录直接跳页和失效页修正 | 运维及管理端 / 前端 | P1 | 公司已部署 | PM / 前端 | `v0.34.0-rc.1` | 全部及常用医院可直接跳页，支持每页条数选择。结果缩减或授权变化时纠正页码，展示与当前权限一致的结果。见[验收与部署](../releases/v0.34.0-rc.1.md)。 |
| OPT-UX-08 | 管理员医院目录紧凑表格与配置直达 | 管理端 / 前端 | P1 | 公司已部署 | PM / 前端 | `v0.34.0-rc.1` | 管理员可按行核对接入状态并直接配置该医院，切换卡片或返回目录后保留定位。见[验收与部署](../releases/v0.34.0-rc.1.md)。 |
| FE-015 | 分类审计与租约详情 | 产品 / 前后端 | P1 | 首版已部署，后续项待排期 | PM 牵头 / 前后端 | `v0.22.0-rc.1` | 已验收按类查询、指定租约的事件追查、分类权限和窄窗口操作。见[首版部署与验收](../releases/v0.22.0-rc.1.md)。 |
| FE-013M | Windows 资产检索与医院配置跳转 | 管理端体验 / 前后端 | P1 | 已部署 | PM 牵头 / 前后端 | `v0.23.0-rc.1` | 资产组合筛选、指定环境直达、搜索保留已选、窄窗口操作和缺项定位通过隔离验收。见[部署与验收](../releases/v0.23.0-rc.1.md)。 |
| OPT-OPS-02 | 系统健康总览与异常定位 | 管理端运营 / 前后端 | P1 | 已部署 | PM 牵头 / 前后端 | `v0.24.0-rc.1` | 四类状态、精确跳转、只读权限通过隔离验收，公司四类数据已读回。见[部署与验收](../releases/v0.24.0-rc.1.md)。 |
| OPT-COLLAB-03 | 受邀提醒与邀请区直达 | 运维 / 前后端 | P1 | 已部署 | PM 牵头 / 前后端 | `v0.25.0-rc.1` | 本人计数、直达、状态刷新和账号隔离已验收。见[部署与验收](../releases/v0.25.0-rc.1.md)。 |
| OPT-UX-04 | 申请与再次申请引导、常用医院 | 运维 / 前后端 | P1 | 已部署 | PM 牵头 / 前后端 | 申请引导 `v0.25.0-rc.1`，常用医院 `v0.28.0-rc.1` | 申请引导见[部署与验收](../releases/v0.25.0-rc.1.md)。常用医院可跨目录页收藏和取消，按浏览器与账号保存，按实时目录权限展示。见[公司交付与隔离验收](../releases/v0.28.0-rc.1.md)。 |
| FE-015B | 跨租约文件中转审计 | 审计 / 前后端 | P1 | 已部署 | PM 牵头 / 前后端 | `v0.26.0-rc.1` | 脱敏查询、同刻稳定分页、精确租约与返回筛选通过隔离验收。公司按实际数据核对。见[验收](../releases/v0.26.0-rc.1.md)。 |
| FE-015C | 后台任务审计 | 审计 / 前后端 | P1 | 已部署 | PM 牵头 / 前后端 | `v0.27.0-rc.1` | 三类既有记录的筛选、状态、脱敏和精确跳转通过隔离验收，公司查验入口及真实数据。见[验收](../releases/v0.27.0-rc.1.md)。 |
| FE-015D | 文件传输审计 CSV 导出 | 审计 / 前后端 | P1 | 公司已部署 | PM 牵头 / 前后端 | `v0.33.0-rc.1` | 管理员按已应用筛选导出五列，超过 31 天或 5,000 行时提示缩小范围，后台审计记录操作者、时间范围、条数和结果。见[验收与部署](../releases/v0.33.0-rc.1.md)。 |
| OPT-UX-05 | 本地账号自助改密 | 账号 / 前后端 | P1 | 用户决定搁置 | PM 牵头 / 前后端 | 未排期 | 需求保留，重新排期时核对正常登录后的入口、账号来源、密码策略和改密记录。 |
| OPT-UX-06 | 通用控件与高频页面样式整理 | 视觉 / 前端 | P1 | 公司已部署 | PM 牵头 / 前端 | `v0.32.0-rc.1` | 已统一常用按钮、筛选、表单和状态页。医院搜索和申请操作移至首屏，会话和审计工具栏按组换行。合成申请交接、现网筛选与可申请状态均已核对。见[部署记录](../releases/v0.32.0-rc.1.md)。 |
| AUTH-DOMAIN-002 | 默认域账号登录 | 账号 / 前端 | P1 | 已部署 | PM 牵头 / 前端 | `v0.29.0-rc.1` | 默认域入口、显式本地登录、单来源校验和退出恢复默认通过隔离验收。见[部署与验收](../releases/v0.29.0-rc.1.md)。 |
| OPT-AUTH-01 | 用户组与医院访问授权 | 权限 / 前后端 | P1 | 公司已启用 | PM 牵头 / 前后端 | `v0.30.0-rc.2` 迁移，`v0.30.0-rc.3` 启用 | 已迁移业务库并保留 Gateway 及既有数据。四个运行角色同步启用授权，4 名运维的实际医院范围通过公司核对。见[部署与验收](../releases/v0.30.0-rc.3.md)。 |
| AUTH-DOMAIN-003 | 域账号自助准入 | 权限 / 前后端 | P1 | 公司已部署，现场验收待完成 | PM 牵头 / 前后端 | `v0.31.0-rc.1` | 现有 LDAP 搜索范围内首登、零默认医院授权、待授权会话和首次开通审计。隔离真人首登及公司部署核对通过。见[版本与验证](../releases/v0.31.0-rc.1.md)。 |

### FE-015 审计模块与验收

参考 JumpServer v4 的[会话记录](https://github.com/jumpserver/docs/blob/v4.0/docs/manual/admin/audit/session_audit/session_record.md)、[登录日志](https://github.com/jumpserver/docs/blob/v4.0/docs/manual/admin/audit/session_audit/log_audit/login_logs.md)及[操作日志](https://github.com/jumpserver/docs/blob/v4.0/docs/manual/admin/audit/session_audit/log_audit/operation_logs.md)分组。RemoteOps 以业务租约为追查入口，同一租约可关联多次 RDP 连接以及协作和文件记录。

| 分组 | 页面与记录 | 建议顺序 |
| --- | --- | --- |
| 会话审计 | **会话记录**分在线和历史，提供人员、医院、环境、资产、时间和状态筛选。看板和列表均可进入租约详情，查看申请、连接、重连、续用、协作、文件操作、断开和释放的时间线。工作空间处置沿用现有看板。 | `v0.22.0-rc.1` 首版 |
| 会话审计 | **文件传输**显示发起人、方向、时间、字节数、结果和脱敏原因。租约详情已能查看，独立列表按条件跨租约查询并直达原租约。 | 租约内首版，独立列表由 FE-015B 交付 |
| 日志审计 | 分为**登录日志、改密日志、操作日志**。登录日志显示登录方式、结果和已记录的脱敏原因。改密日志显示平台改密或重置的操作者、对象和结果。操作日志按医院环境、资产、用户和角色等操作分类，资产凭据更新归入资产操作。详情按允许字段展示已有的变更摘要。 | `v0.22.0-rc.1` 首版使用已记录事件 |
| 任务审计 | **后台任务记录**汇总飞书同步、PVE 刷新、租约到期回收及释放重试与失败。按任务、时间、结果及对象查询，能跳到已有批次或受影响对象。 | FE-015C 已部署，与系统健康总览衔接 |
| 工单审计 | 工单号作为租约的候选关联字段，展示与查询范围根据现行权限和脱敏规则确认。临时授权或例外访问有审批流程后，提供独立工单审计，记录申请、审批和执行。 | 随 `OPT-APPROVAL-01` 评估 |

- 一条包含重连、协作加入与退出、文件完成与取消以及释放的测试租约，从看板进入后可按时间查到关联事件。资产换绑后，历史展示当时记录的资产，缺少历史快照时明确标明。跨租约文件传输查询交付时应能指回同一租约。
- 分类和详情以服务端记录为准，区分成功、失败、拒绝、取消和未记录。默认显示中文动作、结果和有证据的对象信息，提供可复制的技术码。日志支持今天、近 7 天、近 30 天及自定义时间，返回列表保留查询条件。1280×720 下结果和详情入口可达。使用脱敏元数据，平台在线用户统计另行评估。
- 后续评估按筛选范围导出脱敏记录并记录导出行为。当前按管理员权限查询，扩面时与 `OPT-AUTH-01` 的只读审计角色一起验证。医院内的命令审计由既有堡垒机承担，录像和应急监看继续按原候选评估。

### FE-013M 资产与配置验收

- 在资产库按名称、VM 编号或状态找到一台资产，展开关联环境，直达对应配置。从医院详情打开配置时定位到指定环境。搜索资产时保留已选项。
- 在 1280×720 下操作栏可达，校验失败可定位到对应字段或资产。环境未就绪时，复用已有检查结果说明缺项和下一步，并链接到可处理的位置。

### 第三方走查增量归属

| 报告建议 | 台账归属 |
| --- | --- |
| AU-01、AU-02、AU-04 至 AU-06 的中文动作、时间筛选、分类日志与定位加上 UX-02、UX-03 的窄屏可读性 | `FE-015`，围绕审计和租约详情验收 |
| RS-01 至 RS-04 的资产搜索、长表单、缺项提示与关联跳转 | `FE-013M`，复用资产绑定历史和环境检查 |
| DB-02、SY-01、SY-04 的指标解释、资产跳转与同步分组 | `OPT-OPS-02`，先做状态与异常定位 |
| OP-01、OP-02、GA-02 的申请前说明、最近申请异常引导和本地账号改密入口 | `OPT-UX-04`、`OPT-UX-05`，复用现有申请表单、再次申请路径和改密接口 |

医院目录已有搜索、状态筛选和查询条件回写。列表共用规范从审计和资产页的实际改动提炼，再评估目录跳页、默认筛选和其他页面的复用。全局搜索、批量改配和 MFA 按业务规模与权限范围单独评估。

### 其他待排期需求

- 常用医院已在 v0.28.0-rc.1 交付，沿用已有目录和详情。待处理协作邀请、最近申请和再次申请已在 v0.25.0-rc.1 交付。
- 扩面前推进用户组授权、服务端约束、持续会话撤权和域准入，见[OPT-AUTH-01](../tasks/OPT-AUTH-01-医院访问授权.md)。系统健康总览见[运维候选 `OPT-OPS-02`](FUTURE-OPTIMIZATIONS.md#协议容量与运维候选)，异机恢复沿 `INFRA-004` 跟踪。
- 临时或例外审批、RDP 凭据自动轮换、录像回放、应急监看和协议扩展见[后续候选优化池](FUTURE-OPTIMIZATIONS.md)。待明确业务触发条件后分别评估。

以下为各阶段的历史记录。

## 2026-11-02 当前：搁置LDAP，保留本地账号试用路线

| 项目 | 优先级/状态 | 下一步 |
| --- | --- | --- |
| 公司LDAP实际接入/CA/升级启用 | USER_PAUSED | Ubuntu VM访问权限未具备；停止后续执行，等待用户明确恢复及公司放行 |
| LDAP源码与v0.15材料 | ACCEPTED / RETAINED | 保留S13411b9及原件，不部署、不删除或因暂停重建 |
| 本地账号受限试用准备 | 当前可用路线 | 依原已批准人员/医院/资源范围准备，不以LDAP为当前必须完成项，不自动扩大权限 |
| 后续LDAP恢复 | DEFERRED | 先确认访问授权，再核实际目标、CA及私有输入，复用有效证据并补实际验证 |

CA导出/提交暂缓，旧待办的自动接续要求由[最新任务决定](../tasks/AUTH-DOMAIN-001-公司LDAP域账户登录-20261029.md)覆盖；以下为历史。

## 2026-10-30 当前：材料接收后继续真实目录接入

| 项目 | 优先级/状态 | 下一步 |
| --- | --- | --- |
| LDAP源码/候选材料 | ACCEPTED | 2069源码和v0.15/S13411b9静态材料均独立双轴通过；[统一凭证](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md) |
| 公司AD/LDAP CA链 | P0 / INPUT_PENDING | 用户提供可信CER/CRT/PEM或域电脑导出JSON的公司内可读路径；账号已填，无需重填 |
| 只读目录资格 | P0 / PENDING_CA | 先严格链/hostname，再单一账号绑定/稳定GUID/所需属性，不轮换格式或真实错密 |
| 正常升级及域用户验收 | P0 / NOT_RUN | 正常配置、单次业务库备份、迁移27与受影响升级，开通测试用户及真实登录/工作空间 |
| 运维受限试用 | P0 / 接入后安排 | 按已批准人员/医院/资源范围准备，尚未扩大开放 |

现有Node24/npm11及离线缓存绑定已恢复，未来正常构建沿批准工具链并在启动前确认engine/离线闭包；记录plan现有限制，不为本任务另开工具平台或重复构建。以下为历史。

## 2026-10-29 当前：先完成公司LDAP接入，再开放试用

| 项目 | 优先级/状态 | 下一步 |
| --- | --- | --- |
| LDAP实现与独立审查 | SOURCE_ACCEPTED | 累计2069eb0、Spec/Standards PASS，唯一完整前检P1关闭；[接收记录](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md) |
| 实际目录私有输入/只读能力 | P0 / INPUT_PENDING | 用户补查询身份、可信CA与测试用户；核明确目标、TLS和稳定身份，不反复错密 |
| 一次完整候选与现主机升级 | P0 / NOT_RUN | 源接受/输入绑定后统一构建；业务MySQL单次备份，迁移27，保LOCAL及原功能意图 |
| 域用户登录/逐人开通/工作空间 | P0 / COMPANY_PENDING | 真实正常链按变化验证，继承原HTTPS和剪贴板证据 |
| 首批运维受限试用 | P0 / 接入后安排 | 按人员/医院/资源范围正常配置，尚未扩大开放 |

清理投影归因缺口保留，不触发恢复或全矩阵重跑；full默认、R-045和旧暂停/正式发布边界保持。以下为历史。

## 2026-10-28 当前：功能已人工确认，转受限试用准备

| 项目 | 优先级/状态 | 下一步 |
| --- | --- | --- |
| HTTPS与RDP双向文本用户功能 | P0 / HUMAN_FUNCTIONAL_ACCEPTED | 无证书告警、中文/换行双向及重连由人类确认；[证据](../reports/OPS-HTTPS-001-HTTPS与PVE恢复分层接收-20261026.md)分列人工与后台 |
| 本轮资源及会话收尾 | COMPLETE | 1环境DISABLED/1实例MAINTENANCE，活动0、审计保留，人类原登录保持 |
| 首批运维受限试用 | P0 / 按范围配置 | 明确人员/医院/资源后正常配置，不能把测试环境停用误作平台PVE关闭 |
| 自动JS/Cookie/WS101诊断 | NOT_OBSERVED | 保留原矩阵边界，工具可用或正式发布需要时补观察；不重做已确认人工功能或宣称自动全绿 |
| 下一正常业务构建装入Controller增量 | P2 / NEXT_NORMAL_BUILD | 当前Business06b/Controller7d分列，不为纯凭证重建 |

本次不开放文件传输、扩大根信任或恢复旧暂停专项。以下为此前时点。

## 2026-10-26 当前：先补实际浏览器/RDP验证

| 项目 | 优先级/状态 | 下一步 |
| --- | --- | --- |
| OPS-HTTPS-001 服务器HTTPS、正常API、PVE ON | P0 / LAYER_ACCEPTED | [原ID与严格TLS/权限凭证](../reports/OPS-HTTPS-001-HTTPS与PVE恢复分层接收-20261026.md)已接受，保正常运行 |
| 同任务真实浏览器/剪贴板/RDP | P0 / PENDING_INTERACTIVE_DESKTOP | 桌面解锁后续secure context、Clipboard API、Guacamole WS、真实双向文本/重连/释放；不重签已完成层 |
| 首批运维受限试用 | P0 / PREPARING_RESOURCES_EMPTY | 浏览器/RDP结论完成后按需建环境/资源并确认人员范围；当前未开放 |
| 后续正常业务版本装入Controller增量 | P2 / NEXT_NORMAL_BUILD | 带入6a/250a/7d公共修复，不为本次纯凭证新建rc或全量构建 |
| 其他终端/换服务器信任与配置 | P2 / 按实际范围 | 当前只信任已批准本机当前用户；各端重新核PKI/来源/Secret/消费者，不自动扩大根信任 |

原暂停专项、T2/full默认及其他P2不自动恢复；初始化与原ID保护凭证持续保留。下文为此前时点。

## 2026-10-23 当前：初始化完成，优先试用准备

| 项目 | 优先级/状态 | 下一步 |
| --- | --- | --- |
| OPS-DATA-001 一次测试业务初始化 | P0 / COMPLETE | 14环境、10实例及631关联测试行清零；[原数据保护与免备份凭证](../reports/OPS-DATA-001-试用前测试业务数据初始化结果-20261023.md) |
| 首批运维受限试用 | P0 / PREPARING_RESOURCES_EMPTY | 按需建立环境、登记1–2实例，确认人员/负责人和权限范围；尚未开放 |
| 试用阻断与反馈 | P1 / 待实际反馈 | 连接、取消/释放、状态及权限问题优先；暂停专项须明确范围，不自动恢复 |
| 真实业务准入 | P2 / 按用途准备 | 文件传输、可信证书及必要恢复边界按现版本定向确认 |
| 资源退出/退役 | P3 / 需求评估 | 本次是一次数据维护，未开发删除/解绑产品入口 |
| SDK冷首启/默认角色/T2 | P2_DEFERRED / 按需后排 | 不作为受限试用的统一前置；full默认保持 |

原C3、容量清理和19D/19E/19F等结论分别保留；以下为此前时点。

## 2026-10-22 当前：C3、容量清理完成与剩余P2

| 项目 | 状态 | 后续 |
| --- | --- | --- |
| OPS-DISK-001 开发主机容量治理（P0/运维） | COMPLETED；两批准批次，PM，现主机v0.14.0-rc.1 | 可用56.987GiB、df70%；[清理/退役与保护证据](../reports/OPS-DISK-001-开发主机容量治理结果-20261022.md)；无自动清理 |
| C3源码、同源正向、正常现主机升级及功能 | COMPANY_DEVELOPMENT_ACCEPTED；BusinessS/v0.14.0-rc.1、Controller85300 | 最终39已独立接受，统一非执行归档 |
| 既有测试VM复用 | 隔离111→112/两RDP/准确历史已独立接受，生产B10不动 | 不再要求新增VM作为本批前置 |
| SDK普通OFF受限计划与原ID恢复 | 85300两P2关闭，原4209已COMPLETE | 保完整受审控制来源与审计原件；后续新版本正常装入新闭包 |
| 通用SDK冷首启 | P2_DEFERRED | 有实际新安装需求时单列；QA四键初始投送不泛化 |
| 默认含DATA计划/影响角色选择 | P2_DEFERRED | 本次只接受显式非DATA计划；后续需要时先冻结生产者与消费者合同 |
| T2重复校验去重 | NOT_ADOPTED / P2_DEFERRED | 日常full保持，重启前核ROI与完整性边界 |
| R-045、FE-012 19D/19E/19F及正式发布 | 原边界保持 | 不由本次开发接收代签 |

详[实际接收](../reports/FE-013-C3-公司开发验收接收-20261022.md)。旧INPUT_PENDING/COMPANY_PENDING为历史时点。

## 2026-10-21 当前：C3源码完成，候选与现场分列

| 项目 | 状态 | 下一步 |
| --- | --- | --- |
| C3安全换绑/历史源码 | SOURCE_ACCEPTED，0aa/37e4fa2b，mustfix0 | 保受审来源，整合文档后一次freeze |
| v0.14.0-rc.1 | FULL_CANDIDATE_PREPARATION | 正常main/VM同步、full、完整物料/STAGED配置，不维护业务 |
| 新Windows正向目标 | INPUT_PENDING；当前D-B0 | 用户提供未登记Windows或明确先升级保留待补；不临时解绑/克隆 |
| 公司换绑/Windows/loaded验证 | PENDING | 目标与串行维护条件具备后同任务接续，未答复不豁免 |

[源码接收](../reports/FE-013-C3-源码接收与候选准备-20261021.md)/[当前任务](../tasks/FE-013-C3-已有资源维护准备-20261021.md)。T2不采用/full保持；以下为历史。

## 2026-10-21 当前：C3最小实现

| 项目 | 状态 | 下一步 |
| --- | --- | --- |
| C3设计/准备 | ACCEPTED，73fcdb54/aea7d1be，mustfix0 | 冻结字节保持，旧/新D且保持归属的最小子集 |
| C3安全换绑与历史 | IMPLEMENTATION_AUTHORIZED | 新ADMIN入口、完整活动/并发/幂等、旧观察失效与精确/未知历史；真实MySQL、UI定点测试 |
| C3候选/公司 | PENDING，尚未授权当前执行 | 固定源码接受后一次full/正常升级/定向RDP和历史验收 |
| T2优化 | NOT_ADOPTED / P2_DEFERRED | 不作为C3依赖，full保持 |

[唯一任务](../tasks/FE-013-C3-已有资源维护准备-20261021.md)/[设计接收](../reports/FE-013-C3-最小设计接收-20261021.md)。公司运行仍rc.3；以下为历史。

## 2026-10-21 当前：按实测保full，C3准备中

| 项目 | 结论 | 后续 |
| --- | --- | --- |
| A标准confirm及装配闭包 | 主线整合完成 | 继承已受审来源，不重建rc.3 |
| T2 auto试点 | 证据接收，性能NOT_MET；192.54秒比113.48秒慢69.67% | 本批不采用/不维护rc.4，full保持；材料/证据留存 |
| T2重复校验去重 | P2候选，DEFERRED，未授权本批实施 | 有明确ROI与完整性合同后另定范围，不作为C3依赖 |
| C3已有资源维护 | READ_ONLY_PREPARATION | [唯一准备任务](../tasks/FE-013-C3-已有资源维护准备-20261021.md)，先核现有保护并冻结最小业务结果 |

[实测及采用裁定](../reports/TOOL-BUILD-002-auto实测与采用裁定-20261021.md)。公司仍Business5a9/rc.3；以下为历史。

## 2026-10-21 当前：可信资格就绪，auto待测

| 项目 | 状态 | 下一步 |
| --- | --- | --- |
| T2 S1真实资格 | ACCEPTED/QUALIFIED_FOR_AUTO，113.48秒，24文件/66fa488c独立接收 | 资格依赖保留、outer b9a6dd83固定 |
| 唯一auto候选v0.13.0-rc.4 | 版本已分配，尚未执行 | 同代码非执行文档child、实际auto wall与完整目录/只读计划 |
| 默认/公司维护 | 未切换/未执行 | PM按真实总wall与完整候选结果裁定 |

[接收](../reports/TOOL-BUILD-002-S1真实资格接收与auto准备-20261021.md)/[版本](../releases/v0.13.0-rc.4.md)。C3/旧业务及暂停项保持，以下为历史。

## 2026-10-21 当前：C1匹配修正源码资格

| 项目 | 结论/下一步 |
| --- | --- |
| T2累计源码/OCI共享消费者修正 | 919/a884bb23双轴接受，真实三archive及retag链验证，未扩角色/协议 |
| 原S0真实构建 | native COMPLETE117.14秒，资格BLOCKED保原记录 |
| C1→auto→落地 | 同任务新源一次shadow资格后，文档child唯一auto候选及实际wall对照；当前不auto/维护 |
| 旧业务/C3 | FE-013D接收及R-045保持，C3后续 |

[任务](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)/[实际记录](../reports/TOOL-BUILD-002-真实shadow与OCI修正接收-20261021.md)。以下为历史。

## 2026-10-21 当前：T2转真实资格验证

| 项目 | 状态 | 下一步 |
| --- | --- | --- |
| A标准控制整合 | SOURCE_ACCEPTED_MAIN_INTEGRATED | 原完整controller ABI保持，不重建旧rc3 |
| B最小复用源码 | 累计b637双轴接受，2P2关闭/0mustfix | 149和隔离证据继承，实际收益尚待 |
| C真实shadow→auto→落地 | 当前只开放shadow资格 | 完整真实全构建及计时后，同任务绑定唯一auto候选/维护 |
| C3 | 后续业务批次 | 工程批次完成后冻结范围 |

[唯一任务](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)，普通步骤自主接续，以下为历史。

## 2026-10-21 TOOL-BUILD-002当前接续

| 项目 | 状态 | 下一步 |
| --- | --- | --- |
| A标准控制源码及包装闭包 | SOURCE_ACCEPTED_MAIN_INTEGRATED，2ed/3849d79f双轴PASS | 原ControllerSource ABI继承；不为此重建已验收rc3 |
| B构建T2首版 | DESIGN_ACCEPTED_IMPLEMENTING，daa4e03b/6d226e08两P2闭合 | 同任务完成有限复用及真实消费者接线、固定源码审查，再一次资格/候选及实际收益/正常落地 |
| C3安全维护 | 后续业务批次 | 本工程批次完成后另冻结范围 |

[唯一连续任务](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)。普通步骤自主接续，不重新要求用户审批；FE-013D已验收范围和旧暂停项保持。以下为历史。

## 2026-10-21 FE-013D公司开发验收收口

| 任务 | 当前状态 | 下一步 |
| --- | --- | --- |
| FE-013D管理员资源接入向导 | COMPANY_DEVELOPMENT_ACCEPTED_WITH_TEST_CERT_EXCEPTION：登记/WAIT/Windows-NLA/正常收尾通过 | [固定接收](../reports/FE-013D-rc3公司开发验收接收-20261021.md)归档，保测试证书例外和正式发布边界 |
| FE-013D-CONTROL-INTEGRATION | Control3fd已独立审查并实际完成原操作confirm，尚未合main | 下一正常源码批次优先整合标准CLI接线，不改变本次Business5a9或为凭证重构建 |

以下日期表为当时状态。

## 2026-10-20 当前：一次rc.3候选与原目标续验

| 任务 | 状态 | 接续 |
| --- | --- | --- |
| FE-013D共享恢复矩阵/向导选项 | SOURCE_ACCEPTED，累计d7b独立双轴PASS/0mustfix | 统一文档/知识库后一次冻结rc.3；见[接收](../reports/FE-013D-共享恢复矩阵源码接收-20261020.md) |
| rc.2统一政策与限定入口 | COMPANY_ACCEPTED，实际f732/rc.2 | 保原九/四DATA/ON，不反标来源、不重旧全量 |
| VM111新增登记/WAIT/Windows | COMPANY_PENDING，地址/凭据私有就绪，首options缺陷源码关闭 | 新候选正常部署后复用唯一已保环境/原操作语义，正常网页/OPERATOR纵链 |
| T2/C3、医院/干净安装/正式Release | 原范围保持 | 不混入本批 |

## 2026-10-20 当前：启用统一测试VM策略

| 任务 | 状态 | 接续 |
| --- | --- | --- |
| FE-013D统一证书策略 | SOURCE_ACCEPTED；4c71340两P1关闭、独立双轴PASS | rc.2完整native/正常部署/profile重绑/站点flag和ADMIN能力核验；见[接收](../reports/FE-013D-统一证书策略源码接收-20261020.md) |
| FE-013D目标新增/Windows | PENDING | VM111可信地址后正常网页登记/实际使用；不另索口令模板 |
| 旧C2/rc.1五层 | 原已接受 | 继承未变，九连接已NLA+ignore-cert，不因扩大批准改写旧catalog |

C3/T2/其它门禁仍留原范围；以下为历史。

## 2026-10-19 当前：向导已部署，目标正例待输入

| 任务 | 当前状态 | 下一步 |
| --- | --- | --- |
| FE-013D | COMPANY_DEPLOYMENT_ENTRY_ACCEPTED / TARGET_PENDING；v0.13.0-rc.1已部署启用，真实ADMIN入口接受 | 取得新目标可信地址/证书事实及所需政策，正常网页接入与Windows使用；不重五层已接受结果，见[接收](../reports/FE-013D-公司部署与入口接收-20261019.md) |
| FE-013C2 | 原范围COMPANY_ACCEPTED_WITH_EXCEPTION | 原精确例外及R-045继续，不扩大或重开旧全量 |
| C3 / T2 / 通用维护整合 | 后续保留 | 未混入本次部署或凭证 |

以下为历史时点。

## 2026-10-19 当前：网页接入优先

| 任务 | 当前状态 | 下一步 |
| --- | --- | --- |
| FE-013D 管理员资源接入向导 | SOURCE_ACCEPTED / COMPANY_PENDING；5f690累计源码独立双轴通过 | 主线/公司源码同步、v0.13.0-rc.1完整候选、025→026与host服务、一个明确目标网页验收；见[任务](../tasks/FE-013D-管理员资源接入向导-20261019.md) |
| FE-013C2 | 原范围COMPANY_ACCEPTED_WITH_EXCEPTION | 继承已接受事实；不重开旧全量，原单目标证书例外/R-045保持 |
| C3 / 构建T2 / 通用维护工具整合 | 后续保留 | 不混入本批有限凭据更正或改变八镜像/JAR同源规则 |

以下为历史时点。

## 2026-10-19 当前批次结案

| 任务 | 当前状态 | 下一步 |
| --- | --- | --- |
| FE-013C2 | COMPANY_ACCEPTED_WITH_EXCEPTION：原范围及最后921真实RDP/用户断开/撤销/释放/再次申请连接通过，安全关闭 | 已接收结果归档；单目标证书例外/R-045保留，见[最终凭证](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md) |
| FE-013C3 / 构建T2 / 宿主维护工具整合 | 后续范围待PM统一裁定 | 不扩入已完成C2，不重开未变验收或把下一批代码混入717冻结物料 |

以下较早日期表为历史时点。

## 2026-10-17 当前批次

| 任务 | 当前状态 | 下一步 |
| --- | --- | --- |
| FE-013C2 | COMPANY_PARTIAL_ACCEPTED：rc.4部署/ON-CAS/ACTIVE/原8自然SUCCESS、限定双角色UI及NO_FILE新lease201→普通释放已接受 | 复用指定登记完成真实RDP/NLA与session断开/revoke；Windows最小权限事实/证书处置待答，不重已接受操作；[接收凭证](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md) |
| FE-013C3 / TOOL-BUILD-001 T2 | 后续保留 | C2可用结果后另定范围，不混入本批或扩大旧suite |

以下2026-10-16及更早状态保历史快照，当前以本表和[唯一任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)为准。

## 2026-10-16 当前开发批次

| 任务 | 状态 | 下一步 |
| --- | --- | --- |
| FE-013C2 PVE发现与显式登记 | SOURCE_ACCEPTED：0a4停止兼容/worker退出累计双轴PASS；b289原源/ON恢复独立接收 | rc.3源输入核对/新冻结/native及实际24→25/目标验收；合法OPERATOR输入待人类；[唯一任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md) |
| FE-013C3 安全换绑/历史 | DEFERRED | C2可用结果后另定范围，不混入本批 |
| 构建T2组件复用 | PLANNED | T1当前默认native沿用；C2稳定后安排独立输入等价方案，不阻当前候选 |

历史章节保留原时点；原8 PVE已于10月14日恢复，不以更早OPEN快照覆盖。

## 2026-10-13 rc.5迁移与入口恢复结果

本节是业务制品a60e446f5d46bad32cf2c326b1da2c3d42fab8c6的非执行验收凭证；凭证提交不改变SOURCE，不触发重构建/加载。详见[PM迁移接收](../reports/GOV-V2-04K-rc5迁移与入口恢复接收-20261013.md)。

- 本次公司开发环境目录迁移及入口恢复已独立接受：child3fc266e8-8a60-435c-b1ec-0833601155d7 COMPLETE、五effects CONFIRMED，主页/API健康/Guacamole均200，12角色running；根目录/opt/remote-ops-platform/v0.11.0-rc.5的.env和完整Compose为权威，current/active/owned一致。
- 业务产品v0.11.0-rc.5/SOURCE a60；独立宿主controller fb4299b74cb74de60d5cb9abea35c218da012317未并产品main。API健康字段0.1.0与产品版本分列，匿名管理401不代登录功能验收。
- 四data保rc.4/F2准确对象与库身份、旧Secret/配置挂载依赖；旧目录不可误删。旧9f7 UNKNOWN及原停止native UNKNOWN/事件缺口按受限采纳保留，不假优雅关闭、不重放。
- PVE ON及heartbeat不代刷新成功：本轮8实例自然刷新NOT_PASSED/OPEN，名称解析EAI_AGAIN，宿主/worker同失败、现上游SERVFAIL；旧成功URL/Token引用/CA与现配置同，缺权威FQDN/企业搜索域/合法映射。无新值不重探测、不猜写或重控。
- 已接收证据与四云页正文精确回读revision17/20/43/35；正式发布、医院试用、干净安装和历史恢复未随本次自动通过。原下列执行前摘要保冻结历史时点。


## 2026-10-13 GOV-V2-04K当前批次

唯一接续入口为[同04K](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md)。D119/D120已接收；D121/D122窗口修正0b0已受影响复核通过，仅R3的b2eed路由guard已独立通过，累计源码已接受，rc.5仅文档候选，真实冻结SOURCE/材料/加载/有限替代及站点恢复PENDING。四健康data保F2创建来源和精确依赖，原UNKNOWN不重写，不借新UUID绕pending。下一步代码/文档接收后同任务一次冻结接续；不新增逐步骤任务或重已通过数据迁移。历史条目保原时点；现场状态见[STATUS](STATUS.md)。


## 2026-10-11：rc.2集成与冻结准备

| 事项 | 状态与边界 | 依据 |
| --- | --- | --- |
| 侧车兼容/R-B01 | 接受3747ebf，Spec/Standards PASS；原schema1及正式来源字段一致性成立 | [接收报告](../reports/GOV-V2-04B-侧车兼容源码接收-20261011.md) |
| rc.1 | BUILD_COMPLETE/ASSEMBLY_BLOCKED历史，不改标签/物料，TEST_ONLY不交付 | [rc.1说明](../releases/v0.11.0-rc.1.md) |
| rc.2 | 当前仅集成/VM源码ff同步、安全clean-Git源视图与只读输入；下一冻结卡才授权一次完整native和装配 | [rc.2说明](../releases/v0.11.0-rc.2.md) |
| 公司迁移与既有项 | load/config/registry/DB/服务尚未执行；GOV04A/R01结论继承，DEF-014及恢复/发布限制保持 | [当前状态](STATUS.md) |

保以下历史待办原文，不将旧SOURCE和当时PENDING改标新候选结果。


## 2026-10-11：GOV-V2-04A源码接受与候选准备

| 事项 | 状态与边界 | 依据 |
| --- | --- | --- |
| 首次迁移入口源码 | 接受a4723f64，独立Spec/Standards PASS，源码阻断全关闭；已关闭项不重开 | [源码接收](../reports/GOV-V2-04A-首次迁移入口源码接收-20261011.md) |
| v0.11.0-rc.1 | 开发候选登记；主线文档复核、普通推送、受控VM源码ff同步及只读输入准备；最终集成提交冻结后只构建一次 | [候选说明](../releases/v0.11.0-rc.1.md) |
| 公司首次迁移 | 尚未执行；native/加载/登记/配置/迁移分别由固定物料、对象及维护卡授权 | [统一工具](../development/版本目录与统一运维工具V2.md) |
| 既有约束 | 1ff运行事实仅继承；DEF-014 OPEN、条件停止非优雅、正式发布/医院试用/恢复边界保持；GOV03独立待办 | [当前状态](STATUS.md) |

以下待办/“当前”措辞均是原时点记录，保历史正文，不代表本次派发。


## 2026-10-10：GOV-V2-02源码接受与后续边界

| 事项 | 状态与边界 | 依据 |
| --- | --- | --- |
| GOV-V2-02工具源码 | 接受8a86d712，Spec/Standards PASS；主线集成收口，现场迁移未执行 | [接收报告](../reports/GOV-V2-02-工具源码接收-20261010.md) |
| GOV-V2-04首次版本目录迁移 | 04目录迁移/入口及04L PVE恢复DONE：rc.5/a60、12服务、数据保持，原8自然成功，host a4独立接受；代码主线归档收口，03/05不据此关闭 | [规范V2](../development/开发与部署规范V2.md)；[04K实际结果](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md)；[04L恢复接收](../reports/GOV-V2-04L-PVE映射与自动刷新恢复-20261014.md) |
| worktree初始化自动化 | 独立待办，范围/验收待PM任务书；不混入已接受工具源码或本次文档集成 | [当前状态](STATUS.md) |

## 2026-10-09：1ff资格缺陷修复与8实例刷新已接受

实际运行SOURCE 1ff539a5d7bf2404860ec3a9ddf094932f763e8a，Backend24、PVE ON。FE-014-REVOKE-ELIGIBILITY当前开发部署范围关闭：撤销成功终态消费及coverage历史引用完整性已修复；实际逐例/coverage身份集合8/8，原误排4例全部自然刷新成功，总8SUCCESS/0FAIL。管理员页面一次复看为等待下一轮、合资格8、过期0、console无错误。

独立bc5e30d6按证据边界接受；32条历史只签身份及六字段投影保持，2样本/6heartbeat约75秒与旧门闩基线限制保留，不扩大为全部列或长期监控。04:10:24解除维护，无新迁移/恢复。五个知识库页面11写/30段正文回读一致。

见[1ff接收](../reports/FE-014-1ff资格修复部署接收-20261009.md)、[知识库凭证](../reports/FE-014-1ff修复知识库同步凭证-20261009.md)。原GET字段独立比对NOT_RUN、DEF-014、RESTORE_NOT_RUN及医院试用/正式发布边界保持。本文为非执行结果归档，不改运行SOURCE/物料/配置，不触发重构建、重启或新验证。下方b7b/4及更早状态仅为历史。

## 2026-10-08 23:01：b7b开发升级与真实PVE启用已接受

实际运行SOURCE b7b62ad04e8f4c7b90ccfec249edfe6783a76a91，Backend0024；一次native完整候选后完成八应用升级，原完整H/external网络核验通过。原root单次enable确认持久配置、唯一健康worker及DB均true，无inflight；4/4真实后台刷新成功，封存累计三轮12SUCCESS/0FAIL。维护于北京时间23:01:08解除，成功保持ON。

独立结果1430d71d Spec/Standards PASS，PM正式接收；五个知识库页面11次精准写入、30段正文逐段回读一致。见[b7b部署与启用接收](../reports/FE-014-b7b部署与真实PVE启用接收-20261008.md)和[知识库同步凭证](../reports/FE-014-b7b启用知识库同步凭证-20261008.md)。合法ADMIN人工页面、DEF-014、RESTORE_NOT_RUN及医院试用/正式发布边界保留。

本次仅归档非执行性结果，不改变已部署SOURCE b7b或其镜像/JAR/配置，不触发重构建/重启/新验证。以下79c/OFF和更早记录仅代表当时状态。

## 2026-10-08：FE-014实际开发升级已接受

79c八应用角色已于北京时间14:53:11完成实际开发升级，Backend0024，PVE DB/能力OFF，维护解除；独立结果c91f1009无限定技术阻断。单Backend备份成功、RESTORE_NOT_RUN按本轮用户取舍，DEF-014及合法ADMIN人工视图NOT_RUN分别保留。旧42d仅历史运行版本；没有新构建或重验。见[部署接收](../reports/FE-014-79c开发部署接收-20261008.md)与[知识库回读凭证](../reports/FE-014-79c部署知识库同步凭证-20261008.md)。

此次为非执行性结果归档，不修改已部署SOURCE79c、原八镜像/制品或运行配置。真实PVE/医院试用/正式发布另范围，以下旧日期记录保留原时点。

## FE-014技术验收检查点：2026-10-08

固定生产源码79c7c767c32a48e60afdeb967890d815cc92f032、兼容基线b7d9da62e3785bac9e68c5509db51592657db856的受控合成开发验收已接受：控制闭环/同CID/新CID持久性、A0同0024读写与原停用、真实认证/API/页面及精确收尾。测试资产和本文档收口不改变受测生产字节，也不把已有79c物料重新标为收口HEAD。真实PVE、业务部署、全部故障/正式恢复演练与发布不随之通过；飞书同步回读单独登记。

当前结论及精确边界以[验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)和[运行说明](../development/FE-014-root持久化控制说明.md)为准。以下带旧日期记录保留历史，不再把FE-014写成仅设计或Linux未运行。

## 2026-10-04 构建工具接收

| 任务 | 优先级 | 状态与边界 | 责任 | 目标版本 | 证据 |
| --- | --- | --- | --- | --- | --- |
| TOOL-BUILD-001 | P2 | T1真实验收与默认切换已接收，主线同步收尾中；T2未启用 | PM、开发、验证 | Unreleased | [真实验收与入口切换](../reports/TOOL-BUILD-001-T1-真实验收与日常入口切换-20261004.md) |

## 当前范围：2026-10-02 验证检查点与统一候选准备

| 事项 | 当前状态与边界 |
| --- | --- |
| FE-012-20 | 核心/A/B/十五等原隔离门禁接受；代码基线b848，PVE启用和业务部署不随本检查点开放 |
| FE-012-21 | 十六节点/H/旧SERVICE及拒绝恢复/空identity回退、e164完整构建和新API/GW六正向接受；Frontend权限修复b848诊断运行接受 |
| 当前动作 | 仅集成验证检查点/来源/缺陷最小文档；最终受审HEAD作为下一统一候选输入，继承未受影响门禁 |
| 统一来源 | 当前e164 JAR/API/GW与b848诊断Frontend分别保原身份；原八清单含失败dfc，不手工拼接；后续按现行原构建链生成单一来源 |
| 后续门禁 | 统一候选、新制品身份/受影响消费、Guacamole/JAR运行加载、浏览器/代理/业务升级/真实备份恢复、正式发布分别保留 |
| 排除与工具链 | 19D暂停不豁免、19E/19F未关闭、FE-014仅设计；TOOL-BUILD-001按独立设计/等价验证排期，不临时迁移入口或阻塞本轮验证 |

依据[验证检查点](../reports/FE-012-20-21-验证检查点与统一候选准备-20261002.md)、[当前状态](STATUS.md)及[缺陷台账](DEFECTS.md)。以下旧授权、待办和“当前”措辞仅保留历史时点，不作为本批派发。

## 历史快照：2026-10-01 十五入口文档收口

| 事项 | 当前状态与边界 |
| --- | --- |
| FE-012-20 | 核心L01–L06、Profile A14、Profile B累计7/7已按原版本接收；控制功能默认OFF，组合运行/发布未完成 |
| FE-012-21 | 固定398868c2的约定16节点隔离与锁证据关闭；H、双MySQL SERVICE、实际制品闭包及合法回退/升级回滚仍待 |
| L4B/L5十五项 | 四run/三个测试SHA累计15/15接受，原证据缺口关闭，不重跑；不外推真实制品/运行通过 |
| 当前动作 | 保持2d1172a运行/测试代码，只收敛文档与dc3a后五fixture来源；待最终独立Spec/Standards/来源增量及PM合并裁定；未合main/push/build/VM |
| 后续门禁 | H、SERVICE、实际镜像闭包、合法回退/业务升级另保制品和运行门禁，未关闭；不静默改成全部源码合并前阻断 |
| 后续排除 | FE-014仅设计准备；19D暂停不豁免，19E/19F未关闭；TOOL-BUILD-001不作本轮前置 |

依据[最终来源映射](../reports/FE-012-20-21-最终源码与证据映射-20261001.md)、[十五项累计收口](../reports/FE-012-20-21-原十五入口累计收口-20261001.md)、[当前状态](STATUS.md)与[缺陷台账](DEFECTS.md)。以下旧授权和待办仅保留历史时点，不再作为本批派发。

## 历史记录（保留原日期）

## 当前授权：FE-012-20核心集成

仅执行[冻结任务v1.1](../tasks/FE-012-20-main核心集成执行单-20260920.md)及[实施派发](../reports/FE-012-20-main核心设计通过与实施派发-20260920.md)，目标Unreleased、RC-CRITICAL。后续顺序核心→F21/共同预检→PVE管理入口→FE-014；此处顺序不授权后续批次。全项目需求台账读取PM资料根docs/project/BACKLOG.md，执行者不更新该唯一台账。

## 以下为本批起点保留的历史记录（不作新派发）

## 2026-09-20：C1技术收口

C1包含实现2c84ee6及R1修复的累计树5d51a39已独立复核通过并纳入本源码树；初始2c84ee6单独审查曾需修订，不记为单独通过。见[主线收口记录](../reports/FE-013-C1-主线收口-20260920.md)。待后续公司专项验收与候选部署；本轮不扩到C2/C3或19D。以下条目保留历史，未在本轮重新裁决。

## 2026-09-11：FE-013A最终复核完成并授权B（D-107）

A固定实现`7a3e24fbd34002ffe50864c260da2118c1318ed2`已由独立复核报告确认：受影响范围`LOCAL_ACCEPTANCE=PASS_WITH_BASELINE_WARNINGS`，Spec/Standards无新增finding；既有mypy和全仓`TRANSFER_VOLUME_THRESHOLD`基线警告继续保留。B已获本地实现授权，不能据此宣称公司验收、改变现场路线或启动C。

- `FE-013A`：当前/历史会话的服务端筛选、稳定分页和普通用户最小占用摘要；固定SHA为`7a3e24fbd34002ffe50864c260da2118c1318ed2`，状态为`LOCAL_ACCEPTANCE_PASS_WITH_BASELINE_WARNINGS`，公司/真实MySQL仍为`PENDING`。
- `FE-013B`：资源页与状态解释；状态为`IMPLEMENTATION_AUTHORIZED`，以A固定SHA为基线仅做本地实现、自动化、Spec/Standards及权限矩阵复核。
- `FE-013C`：预配置目标目录与绑定；固定设计提交`602e35d217f3192117ce4567fafc4e722df298e9`已集成，仍为`DESIGN_PASS_WITH_ACTIVATION_PREREQUISITES`，activation capability、专用canary、全局排空和运行profile等前置条件未落定，不进入实现/现场。
- 三片均不恢复19D、不开始19E/19F、不改main、不部署、不生成正式ZIP；现场试用权限仍未开放。任务书：[FE-013](../tasks/FE-013-日常运维可用性与资源目录.md)。

## 2026-09-11 路线更新（D-105）

下方较早“当前优先项”和顺序为历史计划；后续任务须从本次获批的独立任务书及源码SHA开始，不自动恢复现场验收。

19D剩余现场验收暂停，19E/19F保持未执行。受限试用处于准备阶段，人员/资源/负责人/时间窗待确认。开发候选优先为状态/刷新解释、脱敏反馈、试用指标；逐项先立任务书，不自动实现。已有用户管理和审计页面先做差距核对，FE-010仍延期。详见[任务与边界](../tasks/FE-012-受限试用与并行开发.md)。

当前优先项（2026-09-10）：FE-012-19C 按 D-104 完成现有主机升级证据审查、冻结、r6 构建与部署。19B r5 已批准；19D 累计验收、19E 回滚再部署、19F 登记仍待完成。新机干净安装验证仅在迁移或对外交付需求出现时启动。

更新时间：2026-09-09

状态：`TODO` / `IN_PROGRESS` / `BLOCKED` / `FOLLOW_UP` / `DONE`
优先级：`P0` / `P1` / `P2`

### P2-003F 缺陷 #2：浏览器 origin 配置契约（本机修复）

- `deploy/p2-003/.env.example` 使用不含真实域名/IP 的保留占位符；复制模板后直接
  preflight 失败是预期的 fail-closed 结果。
- `APP_CORS_ORIGINS`、`GATEWAY_BROWSER_ALLOWED_ORIGINS`、
  `GATEWAY_GUACAMOLE_BROWSER_ORIGIN` 由 Compose、preflight 和 controlled 配置模型
  共同约束为同一个单一、无路径的 origin；当前 scheme 由 P2-003L 的统一 HTTP/HTTPS 模式选择，
  空值、未知 scheme、路径、占位符和漂移均拒绝。
- D-099/ADR-0068 将公司内网 HTTP 作为内部 DNS、匹配证书 SAN 和可信 CA 具备前的当前浏览器基线；
  P2-003L 负责实现和验证，API/Gateway 内部 TLS、Cookie-only、CSRF 和 loopback 网络边界不变。

## P2-003L：公司内网阶段性 HTTP 浏览器入口

- 当前状态：`SCOPE_FROZEN / LOCAL_IMPLEMENTATION_COMPLETE / REVIEW_PASS / LOCAL_RUNTIME_PENDING / NO_PACKAGE / COMPANY_PENDING`
- 任务书：[P2-003L](../tasks/P2-003L-公司内网阶段性HTTP浏览器入口.md)
- D-099/ADR-0068 已登记；按 A→B→C→D 执行统一模式、Origin/Cookie、Nginx/Compose/preflight 和公司浏览器验收。
- HTTP 明文风险由 R-118 限定接受；不得公网暴露，不关闭内部上游 TLS、CSRF、Cookie-only、认证或端口隔离。

## Phase 0

| ID | 优先级 | 任务 | 负责人 | 状态 | 依赖/说明 |
|---|---|---|---|---|---|
| PM-001 | P0 | 建立项目管理与文档基线 | 项目经理会话 | DONE | V0.2 文档已存在 |
| PM-002 | P0 | 初始化 Git 和项目协作约束 | 项目经理会话 | DONE | main分支及首次基线提交已完成 |
| PM-003 | P0 | 建立远程管理平台个人飞书知识库及Git镜像 | 项目经理会话 | DONE | 按D-022建立混合目录、P0总结、踩坑、日志和后续阶段占位页 |
| POC-001 | P0 | 填写10家试点医院兼容性清单 | 用户/运维团队 | FOLLOW_UP | 代表性医院已验证；完整10家清单在正式上架网络确定后补齐 |
| POC-002 | P0 | 申请测试服务器及确认硬件配置 | 用户/IT | DONE | 物理机已交付并安装Proxmox |
| POC-003 | P0 | 明确公司机房测试网段、出口和放行流程 | 用户/IT | DONE | 测试网段已完成代表性链路；正式上架换IP后的网络准入另列FOLLOW_UP |
| POC-004 | P0 | 安装Proxmox并完成基础网络配置 | 用户/IT | DONE | Proxmox已安装并可创建VM |
| POC-005 | P0 | 创建Windows测试VM并确认授权/兼容版本 | 基础设施开发任务 | DONE | 10台VM已创建，代表性POC检查通过；全量长期授权由ADR-001继续跟踪 |
| POC-006A | P0 | 在个人电脑生成Guacamole POC执行包、配置模板和回滚手册 | Phase 0开发任务 | DONE | 版本化ZIP、离线镜像、清单和SHA-256已生成 |
| POC-006B | P0 | 在公司工作机执行Guacamole部署并验证浏览器RDP | 用户/公司执行会话 | DONE | 两台Windows RDP、权限、交互、会话和D-015均通过；时间同步后续已完成验收 |
| POC-007 | P0 | 验证代表性医院VPN和堡垒机链路 | 运维团队/公司执行会话 | DONE | 至少一家代表性医院VPN→Web堡垒机通过，证据索引EV-HOSP-001 |
| POC-008 | P0 | 进行医院链路30分钟/2小时/8小时稳定性测试 | 运维团队 | FOLLOW_UP | 正式上架换IP和网络权限完成后执行；不得用时间同步24小时证据替代 |
| POC-009 | P0 | 输出兼容矩阵、网络放行与POC结论 | 项目经理会话 | DONE | 最终报告已形成；兼容矩阵和正式网络放行清单保留FOLLOW_UP |
| INFRA-001 | P0 | 安装Ubuntu全量基础包并记录版本 | 用户/公司执行会话 | DONE | POC组件基线与Docker/Compose检查通过 |
| INFRA-002 | P1 | 配置Docker日志轮转、磁盘和QEMU Agent | 用户/公司执行会话 | FOLLOW_UP | 正式上架和基础设施加固时完成 |
| INFRA-003 | P0 | 完成Ubuntu和Windows黄金快照/模板 | 用户/IT | FOLLOW_UP | 正式上架、换IP并完成基线加固后制作，不包含真实医院账号和Secret |
| INFRA-004 | P1 | 正式监控、日志、备份与异机恢复 | 项目经理/IT | TODO | 未排期。优先复用公司现有平台，核对业务库、Gateway、受控 RDP 目录、配置及必要密钥的恢复范围。以隔离异机恢复演练验证可用性。 |
| TIME-001 | P0 | 按ADR-0023同步PVE/Ubuntu/Windows并完成验收 | P0执行会话/IT | DONE | EV-TIME-001/EV-STAB-001；持续源、24小时/重启/恢复和完整预检均PASS |
| ADR-001 | P1 | 确认全部Windows工作空间Edition、Build、生命周期和授权 | 用户/IT | FOLLOW_UP | 代表性POC范围已检查；正式模板和医院联调前完成全量盘点 |
| ADR-004 | P1 | 确认V1业务数据库采用MySQL 8.4 LTS | 项目经理 | DONE | D-020/ADR-0025已确定正式版本基线 |
| ADR-002 | P1 | 确认MySQL UUID存储形式 | 后端开发任务 | DONE | ADR-0026已接受，统一使用MySQL `BINARY(16)` |
| ADR-003 | P1 | 确认凭据加密/密钥管理方案 | 用户/安全/后端 | TODO | 上线前必须完成 |

## Phase 1任务

Phase 0已按D-024退出：

| ID | 优先级 | 任务 | 负责人 | 状态 | 依赖/说明 |
|---|---|---|---|---|---|
| DEV-001 | P0 | 初始化Vue 3、FastAPI、MySQL项目骨架 | Phase 1开发任务 | DONE | 精确新总包已在公司Ubuntu按默认`deploy`/`validate`验证通过；P1基础工程与运行时门禁关闭 |
| DEV-001-IMG | P0 | 制作Phase 1 linux/amd64离线镜像包 | 独立Docker构建环境/项目经理 | DONE | 个人Docker构建、TAR/Manifest/SHA/revision校验完成；公司Ubuntu不得执行镜像下载，导入运行仍由DEV-001-DB验收 |
| DEV-001-PKG | P0 | 将DEV-001代码与镜像物料组装为单一公司交付ZIP | Phase 1开发任务/项目经理 | DONE | 修复后唯一总包已通过SHA、Manifest、源码绑定和无嵌套ZIP校验，并在公司Ubuntu验证 |
| DEV-001-DEPLOY | P0 | 增加Ubuntu单节点统一部署入口 | Phase 1开发任务/项目经理 | DONE | profile检查缺陷已修复；精确新包默认`deploy`已在公司Ubuntu验证通过 |
| DEV-001-DB | P0 | MySQL 8.4空库迁移、回滚与备份恢复验收 | 公司执行环境/DEV-001 | DONE | 精确新包`validate`已在公司Ubuntu完成迁移往返、备份恢复、后端测试和状态检查 |
| DEV-002 | P0 | 数据库迁移与核心领域模型 | 后端开发任务 | DONE | 修复已合入`50642d3`；r8已完成公司Ubuntu验证，因主线台账提交后按发布门禁重新生成最终r9包 |
| INT-001 | P1 | 飞书OAuth登录 | 集成开发任务 | FOLLOW_UP | 本地实现与脱敏自动化验证完成；按D-030延期真实OAuth登录，不阻断首版Base同步和Phase 2本地开发；后续受控环境再验收 |
| INT-002 | P1 | 飞书多维表格医院主数据同步 | 集成开发任务 | DONE | 公司Ubuntu真实Base全量同步与重复同步幂等已通过；4373条读取，首次新增4373，第二次更新4373，失败0 |
| INT-003 | P1 | 远程环境配置接口 | 后端集成开发任务 | DONE | `f0d0b44`、`ce84493`已合入；44 passed、6 skipped，Ruff/format/mypy通过；未执行受控环境联调 |
| INT-004 | P1 | 本地账号认证与用户管理 | 后端/前端集成开发任务 | IN_PROGRESS | 按D-031先实现本地账号密码登录、一次性管理员引导、用户管理、会话锁定、审计与CSRF；飞书OAuth和域账号延期；完成公司Ubuntu脱敏登录与管理员API验证后解除P2-002管理员API验证阻塞 |
| FE-001 | P1 | 医院目录和远程环境页面 | 前端开发任务 | DONE | `cbbc6a0`、`89c3f9b`、`bdad8b5`、`17ff6ad`已合入；范围仅含登录、医院目录/详情、远程环境配置和同步状态，不代表工作空间产品前端完成 |
| QA-001 | P1 | 状态机、权限、幂等和并发测试基线 | 测试开发任务 | FOLLOW_UP | 本地基线已合入`5d906b5`；Phase 2工作空间/租约API和公司Ubuntu真实双请求竞争测试转入P2门禁 |

## Phase 2任务

| ID | 优先级 | 任务 | 负责人 | 状态 | 依赖/说明 |
|---|---|---|---|---|---|
| P2-001 | P0 | 工作空间调度与租约闭环 | Phase 2开发任务 | DONE | 已合入主线 `c76b985`；修复迁移回退顺序后，DEV-002 v0.3.0-r2 公司 Ubuntu `validate`、`status` 均 PASS；Proxmox/Guacamole真实适配器另列任务 |
| P2-002 | P1 | Proxmox VM状态适配器 | Phase 2集成开发任务 | FOLLOW_UP | CA 注入修复已合入主线 `331aabd`、`eb07c5c`；API 仅以只读方式挂载受控 CA，容器内严格 TLS 校验并 fail-closed；需重新生成交付包并完成容器内 HTTPS、公司只读 Token、网络/证书及 MySQL 8.4 现场验证 |
| P2-003 | P1 | Guacamole连接映射与会话适配器 | Phase 2集成开发任务 | DONE | r10 公司 Ubuntu 洁净闭环及补验全部通过；进入维护跟踪，RDP测试证书例外另由R-045/R-048跟踪 |
| P2-003A | P1 | Gateway浏览器入口与启动合同 | 架构评审 | DONE | 设计合同、Gateway票据/Cookie/redeem/event及公司 r10 浏览器闭环均通过；不单独生成阶段包 |
| P2-003B | P1 | Guacamole 1.6.0认证与Listener扩展POC | Guacamole扩展开发 | DONE | 生产 JAR、Docker Maven、真实 Guacamole 加载、SSO、RDP 和事件生命周期均在 r10 公司验收通过 |
| P2-003C | P1 | Gateway服务与事件可靠性 | 后端开发 | DONE | 本机门禁及公司 r10 真实 launch/redeem/event、幂等、错误拒绝、超时/TLS/重启重试和租约释放均通过 |
| P2-003D | P1 | Compose网络、Secret隔离与离线交付 | 交付/基础设施开发 | DONE | ADR-0038修复、扩展网络门禁、完整服务矩阵、Secret边界和本机隔离真实容器回归已通过；历史 r7 曾按冻结SHA生成并通过唯一ZIP/Manifest/SHA门禁，后因 P2-003I 新提交作废。公司Ubuntu `preflight`/`validate` 与 R-030/R-031现场证据由P2-003E执行 |
| P2-003E | P1 | 公司Ubuntu真实Guacamole闭环验收 | 公司执行会话/项目经理 | DONE | r10 包 SHA/提交匹配；部署、同步、PVE、readiness、浏览器/RDP、事件、释放、错误拒绝、超时/TLS/重启、rollback/redeploy 补验全部 PASS，无包外修改。短期 RDP 证书例外按 D-054 限定 |
| P2-003F | P2 | 现场闭环可执行性修复 | P2-003实现会话 / 项目经理复审 | DONE | 五项公司验证缺陷已在`2bccd6a`基线之上完成统一本机集成；PowerShell 5.1、Bash、Backend/Gateway及定向负向门禁通过。Docker runtime和公司现场结果不在F关闭范围，转P2-003E执行 |
| P2-003G | P0 | Docker Hub阻断下的离线业务镜像可审计重建 | P2-003交付实现 / 项目经理复审 | DONE | 本机开发完成：可追溯历史基线、当前git archive、断网重装、双重provenance、事务回滚及TAR/Manifest/SHA门禁通过；r9已用于功能验证但因后续P2-003K源码/合同变化不再是有效洁净包，下一候选为r10 |
| P2-003H | P1 | r6现场剩余缺陷与Guacamole SSO完整闭环 | P2-003H实现会话 / 项目经理复审 | DONE | 本机修复、测试、双轴审查、离线镜像重建和r7组包已完成；Backend 179 passed/11 skipped、Gateway 41 passed/1 skipped。公司 Ubuntu/PVE/Guacamole 复验由P2-003E执行，现场状态仍为 PENDING_COMPANY_REVALIDATION |
| P2-003I | P1 | r7/r8现场缺陷补丁与Guacamole事件幂等回放 | P2-003I实现 / 项目经理复审 | DONE | 本机红绿回归和审查已完成：Compose `{}`/`null`/空值归一化、Guacamole密码子进程边界、事件幂等与冲突门禁均保留；r9公司功能证据已取得，洁净交付转P2-003K/r10 |
| P2-003J | P1 | r8 catalog 绑定409诊断与运行态门禁 | P2-003J实现 / 项目经理复审 | DONE | r8为PARTIAL PASS；本机公开HTTP门禁证明一致摘要200、变化摘要409。主机/运行Guacamole catalog一致性检查已通过正负回归，任何变化强制reload、fresh gate和新ticket；D-054只改变受控allowlist，不改变绑定顺序 |
| P2-003K | P1 | r9证书例外固化、镜像标签修复与r10洁净交付 | P2-003K实现 / 项目经理复审 | DONE | 本机实现/审查/发布门禁及公司 r10 无包外修改洁净复验完成；ImageTag、Manifest、SOURCE-COMMIT、JAR、ZIP/SHA一致，证书例外仅限受控 TEST/DEDICATED/NLA |
| P2-003L | P1 | 公司内网阶段性 HTTP 浏览器入口 | P2-003L实现 / 项目经理复审 / 公司浏览器验收 | SCOPE_FROZEN / LOCAL_IMPLEMENTATION_COMPLETE / REVIEW_PASS / LOCAL_RUNTIME_PENDING / NO_PACKAGE / COMPANY_PENDING | D-099/ADR-0068：当前入口采用显式 HTTP 模式，HTTPS 保留为后续升级；精确单一 Origin、Cookie-only、CSRF、内部上游 TLS、WebSocket、loopback HostPort 和网络范围门禁继续有效 |
| FE-002 | P0 | 普通用户工作空间前端闭环 | Phase 2前端/后端集成任务 | LOCAL_DONE / COMPANY_PENDING | 本机功能、分页、稳定幂等和错误脱敏已通过；公司浏览器矩阵统一使用最新 FE-005/FE-007 增量包复验 |
| P2-004 | P1 | 管理员工作空间看板与审计查询 | Phase 2前端/后端任务 | LOCAL_DONE / COMPANY_PENDING | 本机看板、审计、分页、权限、强制释放和 EXPLAIN 相关契约已通过；公司复验统一使用最新 FE-005/FE-007 增量包 |
| FE-003 | P1 | 管理员本地用户管理页面 | Phase 2前端任务 | LOCAL_DONE / COMPANY_PENDING | 本机用户创建、停用、解锁、重置和密码边界已通过；公司复验统一使用最新 FE-005/FE-007 增量包 |
| FE-004 | P0 | 正式前端部署与公司联调 | 前端交付/公司执行任务 | LOCAL_DONE / COMPANY_PENDING | r3 公司补验主动断开、browser session、Lookup 显示和 UX-12 失败；FE-004D 本机修复记录保留，r4 已因 FE-005 源码变化作废 |
| FE-004A | P0 | UTC时间序列化修复与公司补验 | 前后端/交付/公司执行任务 | LOCAL_DONE / COMPANY_PENDING | 本机 UTC RFC3339、前端本地时区展示、测试和双轴审查完成；公司复验统一使用最新 FE-005/FE-007 增量包 |
| FE-004B | P0 | r1公司补测缺陷与UX闭环 | 前后端/前端体验/公司执行任务 | LOCAL_DONE / COMPANY_PENDING | DEF-1～DEF-4、UX-1～UX-10及 Gateway→Guacamole 释放闭环本机完成；公司复验统一使用最新 FE-005/FE-007 增量包 |
| FE-004C | P0 | r2补验缺陷与UX-11 | 前后端/Gateway/前端/公司执行任务 | SUPERSEDED | r3 前置实现已被 FE-004D 取代；历史失败报告保留，不再生成或执行 r3 |
| FE-004D | P0 | r3现场缺陷与重连闭环及UX-12 | 前后端/Gateway/扩展/交付/公司执行任务 | SUPERSEDED | 本机门禁和 r4 仅作为历史证据；FE-005 新源码提交使 r4 物料失效，不得继续执行 |
| FE-005 | P1 | 移除区域依赖与医院名称搜索 | 前后端/同步/交付/公司执行任务 | LOCAL_DONE / COMPANY_PENDING | 区域不再影响同步、API或页面；名称包含搜索，旧配置键兼容忽略；r11 已关闭 FE-007E 运行/浏览器范围，但不自动代签 FE-005 未逐项记录的区域移除和同名医院验收 |
| FE-005A | P1 | 双租约会话冲突诊断与释放闭环 | Gateway/Guacamole/后端/公司执行任务 | LOCAL_DIAGNOSTIC_READY / COMPANY_PENDING | 本机固定拒绝原因、脱敏 tunnel hash 和 SQL 合法双租约顺序回归已通过；Lease-B 现场 409 根因、生产 JAR/Compose/MySQL 与真实 tunnel close 仍须按诊断手册复验，不放宽 fail-closed |
| FE-006 | P1 | 前端交互一致性与工作空间申请闭环 | 前端/公司浏览器执行任务 | DONE / COMPANY_BROWSER_PASS | 本机 84 tests 与交互合同通过；公司 r11 已完成申请、新标签 RDP、断开自动关标签、键盘焦点、管理看板/强制释放和同步展示矩阵 |
| FE-007 | P0 | 会话断开、旧 Cookie 轮换与失败恢复闭环 | 前后端/Gateway/Guacamole/公司浏览器执行任务 | HISTORICAL / SUPERSEDED_BY_FE-007A / COMPANY_PENDING | 基础断开、Cookie轮换、IN_USE保护和前端交互已完成；r6候选因FE-007A源码变化失效，当前行为和公司补验由FE-007A接续 |
| FE-007A | P0 | 二次申请首连与失败会话清理（r7） | 前后端/Gateway/交付/公司浏览器执行任务 | HISTORICAL / COMPANY_FAIL / SUPERSEDED_BY_FE-007B | r7 公司报告确认 Lease-B 首连和 fresh reconnect 失败；保留 readiness/reaper/安全收口历史证据，不再执行 |
| FE-007B | P0 | 断开后新会话与 Guacamole SPA 认证上下文修复 | 前后端/Gateway/交付/公司浏览器执行任务 | HISTORICAL / COMPANY_CORE_PASS / SUPERSEDED_BY_FE-007C | r8 公司核心二次申请、旧 intent/token 修复已通过；DEF-15/DEF-16 由 FE-007C 接续，r8 入口不再执行 |
| FE-007C | P0 | 服务端隧道关闭与会话状态刷新 | Java扩展/前端/交付/公司浏览器执行任务 | HISTORICAL / COMPANY_FAIL / SUPERSEDED_BY_FE-007D | r9 公司回传确认 session-status 请求为0、服务端 tunnel close 未发生；详情→会话窗口共享和自动刷新保留为历史通过证据 |
| FE-007D | P0 | Guacamole监听器可达性与跨平台交付修复 | Java扩展/交付/公司执行任务 | HISTORICAL / COMPANY_CORE_PASS / SUPERSEDED_BY_FE-007E | r10 公司核心 Listener、真实 tunnel close、disconnect witness 和 rollback/redeploy 已回传；遗留到期收口、旧事实负测和浏览器矩阵由 FE-007E 接续 |
| FE-007E | P0 | 工作空间运行兜底与浏览器补验 | 后端/前端/同步/交付/公司执行任务 | DONE / COMPANY_PASS | r11 已通过真实到期扫描与活动会话阻断、旧幂等键 409/新键 200、worker-only 同步、失败租约 UX、FE-006 浏览器矩阵及 rollback/redeploy；验收绑定 a862b9e 与外层 SHA |
| FE-008 | P1 | Phase 3 试点前端可用性基线与受控优化 | 产品/前端/公司浏览器/试点用户 | SCOPE_FROZEN / LOCAL_IMPLEMENTATION_READY / COMPANY_PASS / FOLLOW_UP_REQUIRED | FE-008 v0.6.0-r1 已取得公司五联门禁、浏览器 8 项和 10 家固定模式 T1/T2/T3 PASS（SOURCE-COMMIT `6aeec4f…`，外层 SHA `50c1c07b…`）；10/10 成功、无失败、无协助、满意度 5/5；ROLLBACK_REDEPLOY 因无失败未触发，保持 PENDING；FIND-01/02/03 另列后续任务，用户管理权限专项不阻塞本任务 |
| FE-009 | P1 | 工作空间资源管理、多连接 Catalog、共享池与租约到期闭环 | 后端/前端/交付/公司执行任务 | HISTORICAL / COMPANY_FAIL / SUPERSEDED_BY_FE-009A | r1 公司固定重连序列失败并暴露历史 dead letter 阻断释放；ADR-0058/0060 保留为 FE-009A 历史/基础说明，不再作为当前执行入口 |
| FE-009A | P1 | 重连后撤销死信、受控恢复与资源管理 UI 闭环 | 后端/Gateway/前端/交付/公司执行任务 | SCOPE_FROZEN / LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING | 当前唯一候选 `v0.7.0-r2`，包名固定 `FE-009-remote-ops-v0.7.0-r2.zip`；四份 FE-009A 文档为唯一执行入口，旧 FE-009 公司手册排除；本机 Backend 271/11、Gateway 74/2、Frontend 15 files/113 passed，MySQL/Java/Compose/公司现场/rollback 保持 PENDING |
| FE-009B | P1 | PATCH 空值与版本化 JAR 回滚安全收口 | 后端/前端/部署合同/公司执行任务 | SCOPE_FROZEN / LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING | 固定点为 r2 冻结源码；本机已通过受保护配置 null 保留、必填 null 422、包内 JAR realpath/SHA 绑定、版本隔离 rollback 合同、POOL 计数文案和 retry 并发回归；Frontend `15 files / 114 passed`，Java/Maven、真实运行时、公司现场与正式包仍待验证，不扩大 FE-010 或全站 UI |
| FE-010 | P1 | 受控协作会话、独占控制权交接与占用信息可见性 | 后端/Gateway/Java扩展/前端/公司浏览器 | DEFERRED / POC_BLOCKED | ADR-0059 设计保留；Guacamole 同连接 join/五秒交接 POC 存在架构阻断，暂不进入正式领域实现，不进入 FE-009 包、不修改 FE-009 运行代码；重新启动需单独解除 POC 阻断 |
| REL-001 | P1 | 变更分级与组件级制品复用 | 项目经理/交付工具 | POLICY_COMPLETE / TOOLING_SHADOW_COMPLETE / REUSE_DISABLED | D-086/ADR-0063 与正式规范已建立；REL-001B 已完成 Manifest v2、Git blob 输入摘要、validator、生成器和 shadow mode 的本机门禁。正式 builder 复用仍关闭，首次启用必须另建任务、决策和定向验证；当前继续整仓 HEAD 绑定 |
| FE-009C | P1 | 受控试用发布与申请前按需Proxmox刷新 | 后端/前端/交付/公司试用 | SCOPE_FROZEN / LOCAL_GATES_PASS / PACKAGE_PENDING / COMPANY_PENDING | `v0.7.0-r3` 本机 Backend 307/12/5、Gateway 74/2/1、Frontend 15 files/115 passed；同键可重试失败和 preflight 错误安全持久化、provider 10 秒单次调用/20 秒单次申请预算、Ruff/mypy、前端静态门禁、33 个部署 Shell、PowerShell/validator 和 FE-009B JAR/rollback 回归通过。公司 Java/Compose/真实 MySQL/PVE、浏览器/RDP、rollback、smoke 和试用仍 PENDING；周期worker、PVE启停、FE-010、完整视觉重构和REL-001B排除 |
| FE-011 | P1 | 试用后前端体验与视觉重构 | 产品设计/前端/公司浏览器/代表用户 | LOCAL_GATES_PASS / PACKAGE_READY / COMPANY_PENDING | r1 公司验证发现未登录布局坍缩和根 Manifest CRLF；r2 已补无侧栏认证布局/标题/用户名语义、Manifest UTF-8 LF 生成与 validator 负门禁，并将 FE-009C r3 尚未验证矩阵纳入唯一累计公司说明。持久浏览器渲染门禁与 Linux JAR shell 门禁已通过，4df3569 中间候选已被本轮收口提交和最终 r2 三件套替代；公司浏览器、运行时、回滚和代表用户保持 PENDING。|
| FE-012 | P0 | 内部试用资源配置、新鲜度/到期释放与租约级文件传输 | 后端/Gateway/Java扩展/前端/交付/公司执行 | r1/r2/r3_PACKAGE_SUPERSEDED / FE012-10/11_COMPANY_PASS / FE012-13C_EVIDENCE_RECEIVED / FE012-14/15_LOCAL_IMPLEMENTATION_COMPLETE / FE012-16B/16C_LOCAL_GATES_PASS / FE012-18A_TARGETED_COMPANY_PASS / FE012-18A_SOURCE_CONSOLIDATED / FE012-18B_COMPANY_PASS / FE012-18B_REVIEW_PASS / FE012-18D_COMPANY_PASS / FE012-18D_RED_DISPROVED / FE012-18D_REVIEW_PASS / FE012-15_POSITIVE_LIFECYCLE_PASS / NO_PACKAGE / PACKAGE_PENDING / COMPANY_PENDING / RELEASE_BLOCKING / ROLLBACK_TARGET_BLOCKED | FE012-18A、18B 已关闭。18D force-recreate、8 秒/51 秒对照均在 post-health 预算内恢复并保持 fail-closed，未修改生产代码，双轴复审通过；FE-012-15 的 DEDICATED/POOL 安全成员已完成自然到期、收口、清理和复用正向窗口，PVE 错误、池坏成员、历史长尾及 19D 文件传输门禁仍待受控窗口。正式发布仍未通过。 |
| FE-012-14 | P1 | 文件传输运行时门禁恢复与拒绝归因（DEF-FE012-14） | Java扩展/必要的后端与Gateway状态合同 | LOCAL_IMPLEMENTATION_COMPLETE / SPEC_REVIEW_PASS / COMPANY_PENDING | [任务书](../tasks/FE-012-14-文件传输运行时门禁恢复与拒绝归因.md)：已补齐临时状态故障恢复、monitor/连接代次隔离、已接受拒绝的旧目标取消和真实 route/adapter 正负测试；公司 UPLOAD_ONLY/BOTH、故障恢复与审计仍待验证。2026-09-10 方案确认生产栈没有按租约 status 故障注入机制，需项目经理批准隔离代理或同版本 disposable 栈及受控窗口；不得以共享 API/Gateway 故障、全局开关或服务重启代替。 |
| FE-012-15 | P1 | 到期收口worker的PVE配置闭环（DEF-FE012-13） | 部署配置/worker运行时验证 | LOCAL_IMPLEMENTATION_COMPLETE / SPEC_REVIEW_PASS / STANDARDS_REVIEW_PASS / COMPANY_PREFLIGHT_PASS / POSITIVE_LIFECYCLE_PASS / COMPANY_PENDING | [任务书](../tasks/FE-012-15-到期收口worker的PVE配置闭环.md)：已补齐 revoke-worker 的最小 PVE 配置、presence marker、凭据、CA、批准网络和 expiry refresh budget/freshness；真实入口/HTTPS Provider stub、专属/共享池正负回归及双轴审查通过。2026-09-10 真实公司 VM 只读预检及 DEDICATED/POOL 安全成员正向窗口通过，完成自然到期、worker 收口、revoke、目录清理、只读 PVE 刷新和再次复用；PVE 错误 fail-closed、池坏成员隔离仍待公司负向窗口，继续 `COMPANY_PENDING / RELEASE_BLOCKING`。 |
| FE-012-17 | P0 | 16A/16D 公司定向诊断候选与同租约证据闭环 | Java扩展/Guacamole脚本/交付/公司执行 | SCOPE_FROZEN / LOCAL_DIAGNOSTIC_PASS / SPEC_REVIEW_PASS / STANDARDS_REVIEW_PASS / DIAGNOSTIC_ONLY / NOT_RELEASE / COMPANY_PENDING | [任务书](../tasks/FE-012-17-16A-16D公司定向诊断候选.md)：16A 固定 guacd transfer volume/realpath/UID/GID/探针合同；16D 固定默认关闭的 STATUS_POLL、2 秒观测、同租约分层时间线和 HMAC 脱敏。候选仅写入 ignored diagnostic-candidates；公司证据前不修业务、不生成正式包，16C native-load sidecar 延后到最终源码冻结。 |
| FE-012-18 | P0 | 16A/16D 公司证据驱动修复闭环 | Java扩展/Guacamole/Gateway/部署/公司执行 | SCOPE_REBASELINED / 18A_TARGETED_COMPANY_PASS / 18A_SOURCE_CONSOLIDATED / 18B_COMPANY_PASS / 18B_REVIEW_PASS / 18D_COMPANY_PASS / 18D_RED_DISPROVED / 18D_REVIEW_PASS / NO_PACKAGE / COMPANY_PENDING / RELEASE_BLOCKING | [总任务书](../tasks/FE-012-18-16A-16D公司证据修复闭环.md)、[18B 任务书](../tasks/FE-012-18B-Download投递口剩余门禁收口.md)、[18D 任务书](../tasks/FE-012-18D-API容器替换收敛.md)及[公司 Codex 交接说明](../development/FE-012-18-公司工作机Codex开发交接说明.md)：18A、18B 已关闭；18D 公司运行门禁通过、RED 被证伪且双轴复审通过。旧 6.5 分钟长尾仍 PENDING；本任务不合入 main、不生成正式包。 |
| FE-012-19 | P0 | r5 回滚基线与 r6 正式发布闭环 | 发布合同/构建/公司 Docker/PVE/RDP/回滚 | 19A_IMPLEMENTED / THREE_AXIS_REVIEW_PASS / 19B_PENDING / RELEASE_BLOCKING | [任务书](../tasks/FE-012-19-r5回滚基线与r6正式发布闭环.md)：19A 双版本、离线构建和批准回滚合同已通过 PowerShell 5.1/7、兼容回归及三轴审查；下一步冻结并资格化唯一 r5 rollback baseline。r4 保持历史失败，r6 尚未生成。 |
| FE-008-FUP-01 | P1 | POOL 共享池创建、分配与清理闭环 | 后端/前端/公司执行任务 | FOLLOW_UP / COMPANY_PENDING | 纳入 FE-009 的 FE009-01/03/04；公司 10 家 dedicated-instance 试点不包含 POOL，必须另取现场并发、清理确认和再次分配证据 |
| FE-008-FUP-02 | P2 | 多连接 Guacamole catalog 与 readiness fixture | 交付/后端/公司执行任务 | FOLLOW_UP / COMPANY_PENDING | 纳入 FE-009 的 FE009-02；当前单连接边界未阻断 dedicated 试点，但不能用于多实例 POOL 验收 |
| FE-008-FUP-03 | P2 | 管理员工作空间实例创建/编辑/重绑定界面 | 前端/后端/公司浏览器执行任务 | FOLLOW_UP / COMPANY_PENDING | 纳入 FE-009 的 FE009-01/04；当前仅有后端 API/CLI，须先补重绑定安全约束再开放管理页面 |

## 候选优化池

尚未承诺或排期的协作、占用调度、协议容量、权限和前端体验想法统一记录在
`docs/project/FUTURE-OPTIMIZATIONS.md`。其中 `IDEA / NEEDS_DECISION / DEFERRED` 均不是开发状态，
不得自动进入 FE-009、FE-010 或下一交付包；转为正式范围前必须另建任务书。

## 待用户提供

- 10 家试点医院的唯一编号和连接特征。
- 物理机 CPU、内存、存储、网卡和 Proxmox 版本信息。
- Ubuntu/Windows VM 的 CPU、内存、磁盘、IP规划及Windows授权情况。
- 飞书医院主数据表的字段清单；无需立即提供真实密钥。
