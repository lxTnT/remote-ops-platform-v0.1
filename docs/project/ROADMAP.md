# 项目路线图

## 2026-10-19 C2公司开发验收完成，后续范围待裁定

[FE-013C2](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)已完成原范围公司开发验收，最后两轮真实RDP/用户断开/撤销/释放/同singleton复用由3f685fa5独立接受，指定测试环境安全关闭。业务717/rc.4与host0d保持，单目标证书例外和R-045继续记录，正式发布另按原门禁。后续统一裁定C3安全换绑/历史、构建T2组件复用和宿主维护工具整合的范围与优先级；本收口不启动新代码或新构建。

## 2026-10-17 下一可用结果

当前[FE-013C2](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)的rc.4部署、ACTIVE、原8自然SUCCESS、限定双角色UI与NO_FILE正常申请/释放已独立接受。剩余真实RDP/NLA和session断开/revoke依赖Windows账号权限与证书事实，指定对象已安全关闭供后续复用。完整C2后再裁定C3和构建T2/部署工具收敛，不混入本次非执行凭证或重做已接受验收。


## 2026-10-13 GOV-V2-04K当前批次

唯一接续入口为[同04K](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md)。D119/D120已接收；D121/D122窗口修正0b0已受影响复核通过，仅R3的b2eed路由guard已独立通过，累计源码已接受，rc.5仅文档候选，真实冻结SOURCE/材料/加载/有限替代及站点恢复PENDING。四健康data保F2创建来源和精确依赖，原UNKNOWN不重写，不借新UUID绕pending。下一步代码/文档接收后同任务一次冻结接续；不新增逐步骤任务或重已通过数据迁移。历史条目保原时点；现场状态见[STATUS](STATUS.md)。


## FE-014技术验收检查点：2026-10-08

固定生产源码79c7c767c32a48e60afdeb967890d815cc92f032、兼容基线b7d9da62e3785bac9e68c5509db51592657db856的受控合成开发验收已接受：控制闭环/同CID/新CID持久性、A0同0024读写与原停用、真实认证/API/页面及精确收尾。测试资产和本文档收口不改变受测生产字节，也不把已有79c物料重新标为收口HEAD。真实PVE、业务部署、全部故障/正式恢复演练与发布不随之通过；飞书同步回读单独登记。

当前结论及精确边界以[验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)和[运行说明](../development/FE-014-root持久化控制说明.md)为准。以下带旧日期记录保留历史，不再把FE-014写成仅设计或Linux未运行。

## 当前顺序：2026-09-28

1. FE-012-20/21组合源码映射已完成：S13含main后30提交，117变化路径，已接受证据按原SHA/run继承。
2. 仅集成冻结的最小文档差异，再做一次独立候选核查；保持产品/测试树，不重跑原七节点或十六节点。
3. PM冻结真实组合候选的H、双MySQL SERVICE、镜像/OfflineRebase、合法回退与升级回滚门禁；L4B/L5十五项保持 `PENDING_MAPPING`，逐保证对应已有证据或确需补项。
4. main/GitHub、VM源码、运行部署、正式发布与飞书回读分别按授权推进。当前无新rc、构建或现场动作。

[组合候选映射](../reports/FE-012-20-21-组合候选源码与证据映射-20260928.md)为本批入口。FE-014仍设计准备；19D暂停不豁免，19E/19F未关闭，TOOL-BUILD-001不作当前前置。以下为原日期历史路线，不覆盖本段。

## 历史记录（保留原日期）

## 2026-09-11：FE-013独立开发路线（D-106）

FE-013固定设计已集成，按`A→B→C`推进：A已在固定SHA`7a3e24fbd34002ffe50864c260da2118c1318ed2`完成本地复核，结论为`LOCAL_ACCEPTANCE=PASS_WITH_BASELINE_WARNINGS`；B已获独立worktree本地实现授权，以该A固定SHA为基线；C仅保留`DESIGN_PASS_WITH_ACTIVATION_PREREQUISITES`，待activation capability、专用canary、全局排空窗口及运行profile等前置条件落定后另行授权。每片保持独立提交、测试和双轴审查，后一片以获批集成SHA为基线。

A复核报告已归档为[FE-013A最终复核](../reports/FE-013A-最终复核-7a3e24f.md)。该报告只覆盖本机增量门禁；公司/真实MySQL、浏览器/RDP、部署和现场验收仍为`PENDING`。

本路线只在`codex/fe013-dev-20260911`独立worktree运行，基线为`028678c0bbc3cb488d682b7b4c27a19820e7632f`；不修改main、不推送、不部署、不组正式包。19D按D-105暂停但不豁免，19E/19F不进入，现场权限仍未开放。权威任务书见[FE-013](../tasks/FE-013-日常运维可用性与资源目录.md)。

2026-09-11路线覆盖（D-105）：当前为[受限试用准备与独立开发](../tasks/FE-012-受限试用与并行开发.md)，尚未开放；19D剩余验收暂停且不豁免，19E/19F未完成。下方2026-09-03阶段描述为历史计划，最新逐项事实见[STATUS](STATUS.md)与其链接的19D当前矩阵。

更新时间：2026-09-03
项目阶段：Phase 3 FE-012 r3 发布合同 — FE012-10/11 已主线集成，FE012-12 固定发布与公司验收门禁，FE-010 延期

## 总体目标

建设医院远程运维统一入口。首期通过 10 家医院试点，验证公司机房、Windows 工作空间、Proxmox VE 和 Apache Guacamole 方案，把进入远程工作空间的准备时间由 5～10 分钟降低到 1 分钟内。

## 阶段规划

| 阶段 | 目标 | 核心交付物 | 退出条件 |
|---|---|---|---|
| Phase 0：POC | 验证关键技术和网络假设 | POC报告、代表性端到端演示、选型 ADR、FOLLOW-UP清单 | D-024批准`PASS WITH FOLLOW-UP`；遗留项在正式医院联调前关闭 |
| Phase 1：平台基础 | 建立可持续开发基础 | 前后端骨架、MySQL迁移、飞书登录、医院同步、远程配置 | 用户能登录并查看同步后的医院及远程环境 |
| Phase 2：工作空间闭环 | 实现核心使用流程 | Proxmox/Guacamole集成、租约、状态机、管理看板、审计 | 用户能安全获取、进入、续用和释放工作空间 |
| Phase 3：10家试点 | 验证业务价值和稳定性 | 10家接入、用户培训、指标报告、问题清单 | 达到试点验收标准并形成是否扩展至100家的决策 |
| 后续演进 | 扩容和增强 | 多节点、混合工作空间、快捷入口、受控资产代理研究 | 单独立项和安全评审 |

## 当前里程碑

### M0：POC准备完成

- 10 家候选试点医院清单已确认。
- 试点医院的 VPN、认证、堡垒机和网络现状完成结构化登记。
- 测试服务器申请和网络协作人明确。

### M1：基础链路跑通

- Proxmox 可用。
- Windows 测试 VM 可用。
- Guacamole 可在浏览器中进入 Windows VM。
- PVE、Ubuntu和Windows完成可信时间同步；D-021失效、R-015关闭。
- 至少一家医院完成“公司机房 → VPN → 堡垒机”链路验证。

### M2：代表性兼容验证完成

- 覆盖常见 VPN 品牌、MFA、热点才能连接、长时间保持等代表场景。
- 形成兼容矩阵、网络放行清单和不兼容处理建议。
- 作出是否进入 Phase 1 的评审决定。

D-024已批准Phase 0以`PASS WITH FOLLOW-UP`退出。热点医院、正式上架换IP后的网络准入、医院链路30分钟/2小时/8小时稳定性、完整10家兼容矩阵和全量Windows授权不阻断Phase 1本地基础开发，但必须在正式医院联调前完成。

### M3：Phase 1医院目录与远程配置契约

- INT-001/INT-002本地实现已完成并合入主线；INT-002已完成公司 Ubuntu 真实 Base 同步和幂等受控验收，INT-001真实OAuth按D-031延期；FE-001与INT-003本地实现和契约门禁已完成。
- INT-003远程环境详情、列表、管理员配置、状态过滤和敏感字段响应契约已完成并合入主线；FE-001已完成本地前后端契约回验。

### M4：Phase 2 工作空间闭环启动

- P2-001 本地工作空间调度与租约闭环已实现并合入主线 `c76b985`，覆盖事务、状态机、并发保护、持久化幂等、孤立会话保护和审计。
- P2-001 的公司 Ubuntu MySQL 8.4 双连接竞争、迁移回归和状态检查已通过，任务关闭；P2-002 Proxmox 状态适配器和 P2-003 Guacamole 会话适配器按独立任务推进，不在 P2-001 中静默混入。
- P2-002 Proxmox 只读状态适配器已合入主线 `6efb353`，覆盖外部快照、管理员刷新、失败保留和新租约 fail-closed 门禁；公司 Proxmox 只读 Token、网络/证书和 MySQL 8.4 现场验证仍为 FOLLOW_UP。
- P2-003 已按D-034拆分为P2-003A～F：应用侧窄协议 provider、Gateway票据/事件服务、Guacamole 1.6.0生产扩展和Compose/离线交付门禁已形成。公司 Ubuntu 执行旧候选时暴露的入口、迁移、Schema和验证器问题已纳入ADR-0038/D-038，真实飞书/RDP最小egress、浏览器边缘入口、空库Fixture、短时效服务端readiness gate和cookie-only handoff由P2-003F补齐。D-099/ADR-0068 进一步把内部 DNS、匹配证书 SAN 和可信 CA 具备前的浏览器外层基线固定为 HTTP，但 API/Gateway 内部 HTTPS、同源、CSRF、Cookie-only 和网络隔离继续有效。旧候选及现场临时修改全部作废；当前仅允许绑定最新冻结提交生成一个最终ZIP。本机结果不替代公司Ubuntu `validate`、IT证据或真实浏览器闭环。
- P2-003已以r10在公司Ubuntu完成无包外修改的洁净验收及补验；API、Gateway、Guacamole SSO、RDP、事件、释放、错误请求、超时/TLS/重启、rollback/redeploy全部通过。RDP测试证书例外由R-045/R-048单独跟踪。
- 项目复盘确认P2-003E使用的受控验收页不是正式Vue产品前端；FE-001仅完成登录、医院目录/详情、远程环境配置和同步状态。
- Phase 2前端工作已完成 FE-004A/B 本机修复；r3补验发现 DEF-2/3/4/5/6 和 UX-12，FE-004D 曾处理 Gateway session 失效、真实 tunnel 轮询、释放后新 lease 重连、Lookup 显示文本和成功申请弹窗关闭。FE-005 现将区域从同步、API和前端产品边界移除；r4 仅保留历史证据并因新源码作废。
- FE-007E/r11 已按“红绿回归 → 台账/知识库 → 全量门禁/双轴审查 → 冻结 SHA → 单一 ZIP → 公司补验”完成验收关闭；FE-006 真实浏览器矩阵随 r11 关闭。FE-005、FE-005A 等未被 r11 明确覆盖的独立边界继续按各自状态跟踪，不由 FE-007E 自动代签。
- FE-007B 在 FE-005 增量包中接续 r7 发现的断开后新 intent/INITIAL_REDEEM 状态冲突和 Guacamole SPA token 残留；必须先完成 Docker/JAR/Manifest/ZIP 绑定，再按 FE-007B 手册执行同浏览器断开→新 launch/redeem→首次 connect、旧 ticket 409、reaper、disconnect witness 和 failure recovery。无 witness 不得伪造终态释放，409 不得放宽。
- FE-007C 已转为历史失败记录：r9 公司回传确认生产 Listener 未产生 `session-status` 请求，force-release 未自动关闭 tunnel；详情→我的会话和自动刷新证据保留，但 r9 不得继续执行。
- FE-007D 保留为历史核心证据；FE-007E/r11 已在公司完成到期窗口、活动会话阻断、旧幂等键 409/新键 200、sync-now、FE-006 浏览器矩阵和 rollback/redeploy。r11 为该阶段唯一验收包，后续验收凭证提交只记录结论，不改变包内 `SOURCE-COMMIT` 或触发重打包。

### M5：Phase 3 试点入口与前端基线

- FE-008 在正式十家试点前完成核心页面 UX 审计、原型比较和 P0/P1 修复，建立固定可测量的前端基线；
- FE-008 本轮实现包含管理员看板按医院名称、用户和日期范围筛选；持续自动刷新、内部枚举优化和文件传输另行立项；
- 首批仅由 2～3 家代表性医院或少量代表用户执行，使用统一任务脚本收集耗时、成功率、失败分类、恢复率、协助次数和满意度；
- 首批结束后最多开放一次受控优化窗口，任何代码变化均重新冻结和交付；其余试点使用同一版本，避免持续改版污染指标；
- Phase 3 最终结合十家接入、培训、稳定性、网络和前端体验形成是否扩展至一百家医院的综合决策。

#### M5 当前状态（2026-08-21）

- FE-008 v0.6.0-r1 已取得公司五联门禁、浏览器基线 8 项和 SITE-01～SITE-10 固定模式
  T1/T2/T3 试用 PASS；包绑定 `SOURCE-COMMIT=6aeec4fc5302579444ebe057f471d6b1253714ee`，
  外层 SHA-256 为 `50c1c07b…`。
- 十家 dedicated-instance 试点成功率 100%、无失败、无协助、满意度 5/5；
  `ROLLBACK_REDEPLOY` 因无失败未触发，保持 `PENDING`，不伪造为现场已演练。
- FIND-01 实例管理界面、FIND-02 多连接目录、FIND-03 POOL API/前端登记为后续任务；
  dedicated-instance 试点通过不代表 POOL 模式已验收。
- FE-009 与 ADR-0058/0060 已冻结，采用资源/API→多连接 catalog→POOL复用→管理员页面串行切片，
  并接续 FE-008-DEF-01 的到期扫描与 RELEASING 安全收口；本机实现、当前占用入口和独立
  `v0.7.0-r1` builder/validator/PS5.1 合同已完成，但公司回传失败并由 FE-009A 接续。FE-009A `v0.7.0-r2` builder/validator/PS5.1 合同已完成；
  包级有效性以冻结 SHA 和包内证据判定，公司现场仍 PENDING。
- FE-010 与 ADR-0059 的设计保留为后续，但因同连接 join/服务端只读/五秒切换 POC 架构阻断，
  状态为 `deferred / POC_BLOCKED`；不进入 FE-009 包、不修改 FE-009 运行代码，重新启动须另行解除阻断。
- 显式控制权移交和多参与者容量已从候选池提升到 FE-010；实时通知、排队预约、VNC、RDS
  多独立会话、管理员应急接管和细粒度权限仍留在 `FUTURE-OPTIMIZATIONS.md`，不得自动扩围。
- 历史“FE-009 与 FE-010 最终联合审查和冻结，只生成一个正式交付包”的决定已取代；FE-009A
  `v0.7.0-r2` 保留为公司核心通过的历史支持，当前 FE-009B `v0.7.0-r3` 入口为任务、ADR、
  矩阵、公司手册和 builder/validator 合同，旧 FE-009 公司手册不得执行。未来若需要组合交付，必须重新决策。
- 用户管理权限专项不属于本轮 FE-008 阻塞；持续自动刷新、内部枚举优化、文件传输和大型
  视觉/信息架构重构仍按后续任务处理。内部枚举可读化和大型视觉/信息架构重构现已转入 FE-011；
  自动刷新和文件传输继续留在候选池。
- FE-009 r1 公司现场发现重连后的历史 revoke dead letter 会永久阻塞当前释放，且资源页面存在
  实例状态、脱敏编辑和 POOL 选择器缺口；FE-009A 作为 P1 发布阻断优先实现，候选 `v0.7.0-r2`。
- FE-009A r2 公司现场已证明核心释放修复、真实运行时和 rollback；FE-009B 已完成本机 PATCH null
  误清空、跨版本共享 JAR、POOL 计数术语和 retry 并发回归，候选 `v0.7.0-r3`，不得扩成全站 UI
  或 FE-010。Java/Maven、正式包冻结和公司固定序列/回滚补验仍待通过前不进入下一发布阶段。
- FE-011 已按用户选择的“角色任务侧栏”16:9、1920×1080 修订版完成生产前端实现、四种桌面视口
  脱敏 QA 和双轴审查；三个页面仍独立渲染，1920×1080 不是固定 CSS 宽高。下一门禁是冻结当前
  发布输入、生成 FE-011 独立镜像/Manifest/JAR/ZIP，并取得公司代表用户和回滚证据。
- FE-012 已冻结为下一累计内部试用里程碑：先完成资源配置评估、可见性有界状态刷新、断开重连前
  按需 PVE 刷新和活动 RDP 到期受控撤销；文件传输必须先通过本机及公司真实 Windows RDP POC，
  再进入正式租约策略、审计和清理实现。最终只生成一个 `v0.9.0-r1`，到期弹窗、飞书提醒、PVE
  启停、域账号和 FE-010 不进入本轮。
- FE012-01～03 已本机通过；FE012-04H 的精确 `v0.5.5-rc3` 非交付 POC 已绑定 SOURCE
  `4af238c1…` 和 SHA-256 `ef2238ff…`，公司真实 Guacamole/guacd/Windows RDP/RDPDR/Compose
  完成 11/11 与 `POC_RESULT=PASS`。文件传输正式实现前置门禁已关闭；FE012-05B/FIX-01～04 已完成
  正式生产实现、主线整合和双轴复审，当前转入 FE012-07 发布链与冻结。
- 公司首轮 POC 因五个运行时装配缺陷停在 `POC_RESULT=PENDING`，随后又确认 v0.5.0 仅 internal 网络
  导致原生宿主端口未发布。FE012-04B v0.5.1 已在两张单成员非 internal ingress 上恢复 loopback
  原生发布，并用 runtime ownership gate 阻断旧容器/代理污染；精确包在空白 daemon 完整通过
  handoff→token→READ ROOT tree 和双轴门禁。公司重验确认 DEF-POC-01～06 已闭环，但真实 RDP drive
  根索引被错误解释为下载文件，包内 catalog 亦缺少受控 NLA/证书参数，故 v0.5.1 最终为 FAIL。
  FE012-04C 已冻结为协议元数据生命周期、真实下载分类与 catalog 合同修复，目标 v0.5.2 非交付 POC；
  v0.5.2 公司已通过完整部署门禁并关闭 DEF-POC-07/08，但真实 drive 又确认 guacd 无可写 HOME
  导致 NLA 失败及 client-side metadata blob/end 未分类两个缺陷。FE012-04D 已完成双向 metadata
  生命周期、guacd HOME 加固、受控 transfer Source/精确网络运行时合同和 v0.5.3 非交付 POC 本机
  实现，Java/Gateway/POC tools 与双轴复审 PASS；但公司 v0.5.3 runtime validate 证明短语法 tmpfs
  与 `.Mounts` 门禁互斥，catalog 仍缺显式 port，故更新为 `COMPANY_BLOCKED`。FE012-04E 冻结
  v0.5.4 长语法 tmpfs、原样 catalog 和候选 ZIP 真实 Docker runtime 硬门禁已完成本机实现与发布链实证，
  但公司确认 uid 1000 对 HOME 不可写且真实 RDP 仍失败。FE012-04F 按 D-090 冻结 tmpfs 真实可写、
  metadata 有界终态幂等、脱敏诊断和字节级 `v0.5.5-rc1` 两阶段现场门禁；制品有效性仅由
  ZIP/外层 SHA/包内 SOURCE/Manifest 四联复核判定，公司真实 Windows 5 分钟、RDPDR、BOTH 和
  12 字段全部 PASS 前不得进入 FE012-05。
  FE012-04F 实现、本机全量门禁和最终 Spec/Standards 复审曾 PASS，但公司 rc1 真实会话已 FAIL。
  公司随后以协议实验正式勘误根因：未注册 audio/clipboard 等外来流的 blob/end/ack/error 被误送
  文件传输状态机。FE012-04G 已完成 R1-R4 解释器修复、client/server 真实序列回放、四策略和
  终态/隔离负向回归；公司 rc2 已确认外来协议流不再杀 tunnel，真实下载、清理、租约隔离和 NLA
  通过，但整体仍因上传路径、BUSY 异常、紧急开关字段反义和审计故障注入缺口而 FAIL。FE-012-04H
  已冻结 `v0.5.5-rc3` 的安全路径解析、逐流拒绝、显式紧急开关、租约策略诊断与一次性审计故障注入；
  方向策略只诊断不盲修。04H 已完成实现、本机门禁、Spec/Standards 复审、精确组包和公司真实栈
  11/11 PASS；fresh UPLOAD_ONLY 的策略快照及 25 字节协议上传证明映射正确，初版 DEF-POC-16 撤销
  为测试方法伪影，无 rc4。FE012-05 已解除阻断并冻结正式化任务书；原生 Guacamole 文件选择器人工
  UX、累计公司验收和 rollback/redeploy 仍是后续硬门禁。

### M6：FE-012 累计试用发布收口（2026-09-02）

- 本机已完成正式租约级文件传输、全局/租约取消作用域、代际竞态、生产 JAR 元数据和回滚输入摘要；
  主线第七轮 Spec/Standards 复审为 `P0=0 / P1=0 / P2=0`。
- 旧 FE-009 validator 的真实源码树敏感扫描误报已修复，并通过多行 resolver 正向与硬编码括号负向；
  当前唯一公司入口为 FE-012 累计试用手册。
- `v0.9.0-r1` 已完成精确组包并进入公司干净基线累计验收；部署、浏览器、资源、到期和复用矩阵通过，
  但 transfer-status HTTP 模型错配使文件传输整体 BLOCKED，terminal disconnect 丢失造成释放死锁，
  因此校准为 `COMPANY_FAIL / PACKAGE_SUPERSEDED`。
- FE012-09 已完成单一原子修复、HTTP/MySQL/Java 真实 seam 与全量门禁、五轮 Spec/Standards 收敛复审及
  主线集成；最终双轴为 `P0=0 / P1=0 / P2=0`。
- 唯一 `v0.9.0-r2` 已绑定 SOURCE `543232f…` 和外层 SHA `fa71942d…` 生成并完成公司累计验证；基础门禁、
  资源/刷新/释放和 FE012-09 四项修复现场通过，但正式文件传输仍 BLOCKED，r2 不得批准或扩围。
- FE012-10 已在 `c18ea99c…` 完成 stream/business transfer ID 解耦、跨 session terminal 配对、retry
  稳定性回归和旧基线 RED fixture；Spec/Standards 双轴均 PASS。现有 r2 ZIP 因源码前进而失效，不能继续
  作为公司验证输入。
- 公司最小补验已达到 `EVIDENCE_SUFFICIENT_FOR_DEVELOPMENT`：RDPDR 协商、路径、挂载和权限通过，
  硬编码中文共享名在 Windows 侧损坏/截断且无法打开。FE012-11 已冻结为 ASCII 协议盘名单变量修复，
  不改 Compose、权限、路径和传输安全合同。
- FE012-11 已在 `6d2902ff…` 完成生产 RDPDR 协议盘名 ASCII 化及跨层 fail-closed 合同测试，Standards
  魔法字符串 finding 和 Spec 跨层 HTTP/单入口合同 P2 均已关闭；已整合本地 `main`，真实 Windows
  RDPDR 读写仍待新候选包验证。
- FE012-12 已把 builder、validator、唯一公司手册和累计矩阵升级到固定 `v0.9.0-r3`，并增加八个
  FE012-10/11 字段的逐行合同、r1/r2 错误版本、受保护输出目录和回滚 `BLOCKED` 负向门禁；制品状态
  只按同目录 ZIP、sidecar、SOURCE、Manifest 与 SHA 判定。
- 下一顺序固定为：从包含 FE012-10/11/12 的 clean `main` SHA 重新冻结并生成唯一候选包 → 公司先判定
  `\\tsclient` open/read/write 与 UPLOAD_ONLY 方向拒绝，再执行真实上传/下载、审计、释放和
  rollback/redeploy。ASCII 名完整但 BOTH 下仍不可读写时，首要假设视为被证伪并转设备级诊断；无
  现场证据前不关闭 FE012 或 Phase 3。

## 阶段控制原则

- Phase 1可启动本地前后端基础开发；正式医院联调仍受D-024 FOLLOW-UP门禁约束。
- 统一可信时间已按D-023完成验收；后续换IP或恢复基础设施时必须重新执行时间与连接预检。
- 新范围必须记录到 `DECISIONS.md`，不得只在聊天中口头变更。
- 每个阶段必须有可验证退出条件，不能以“代码基本完成”代替验收。
