# 产品变更日志

## Unreleased

- 普通运维在共享池无可用工作空间时，可在环境卡片及申请并发失败后查看已确认的占用人、状态和其余成员不可用原因。
- 工作空间申请或会话操作失败时可复制脱敏报障信息，包含操作阶段、时间、结果状态以及已知错误码和已确认的本人租约编号。
- 公司内网部署可显式选择明文 LDAP。StartTLS 仍为默认方式；仅明文模式无需 LDAP CA，域用户仍由平台管理员逐人开通。现网验收待安排。


## v0.15.0-rc.1：公司LDAP域账户登录（材料接收，2026-10-30）

- 新增LDAP域登录、管理员逐个查找开通及来源标识，保留本地维护登录；域密码不传播到RDP。
- 增加稳定目录身份、会话状态复核、持久限流与最后LOCAL管理员保护；仅API获得目录私有配置及可信CA。
- 迁移27和固定离线依赖已实现，累计2069eb0独立Spec/Standards PASS；完整前检P1已关闭。
- 同S八镜像/JAR和81静态条目独立Spec/Standards PASS，MATERIAL_READY/configured=false；未部署或启用LDAP，实际仍v0.14.0-rc.1，见[统一接收](docs/reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md)。

2026-10-30私有账号已填，正常full及静态材料已接收；按[本版说明](docs/releases/v0.15.0-rc.1.md)等待实际公司CA链和严格TLS/目录资格后升级。证书不进入镜像，不为CA接入重复构建。

## v0.14.0-rc.1（实际升级与功能恢复，2026-10-22）

- 新增ADMIN同归属安全换绑与绑定历史，仅当前批准声明内的不同VM/CID且新目标未绑定；完整活动/来源/并发保护、幂等原子审计，成功仍维护。
- 普通/Admin历史精确技术身份或明确未知，保旧事实；修正HTTP UUID兼容及A→B→A历史误判。
- 同BusinessS的隔离VM111→112网页换绑、准确历史和两次真实RDP/NLA独立接受，现主机已正常升级并恢复四功能意图/PVE自然刷新，四DATA/B10及旧历史保持；最终实际结果已独立接收。
- 普通OFF停止worker缺步及原ID接续由独立Controller85300修正并实际完成；业务镜像/JAR/61材料仍绑定S，旧租约缺获取快照时UNKNOWN。无新业务版本或正式发布，见[版本说明](docs/releases/v0.14.0-rc.1.md)及[接收](docs/reports/FE-013-C3-公司开发验收接收-20261022.md)。

## v0.13.0-rc.3（源码接受，2026-10-20）

- 管理员向导环境选项请求与后端50上限一致，真实Vue/API/后端消费者覆盖加载、审阅及单提交。
- 普通同head部署绑定真实目标观察，Compose健康等待180秒、外层原生进程240秒。
- 普通部署、配置和向导子任务共用完整完成证明，覆盖origin部分写、active条件写、current/CAS中断及历史原ID零作用返回；累计d7b独立矩阵通过、必须修正0。
- 公司当前已运行f732/rc.2且统一策略/限定入口接受；本候选实际升级和VM111/WAIT/Windows仍待，见[版本说明](docs/releases/v0.13.0-rc.3.md)。

## v0.13.0-rc.2（源码接受，2026-10-20）

- 公司测试站点可统一授权全部Windows RDP目标，保留NLA；新向导自动继承，无逐VM批准步骤。
- 新5字段接受证明冻结政策，新配置作用在原锁内核当前授权；旧任务保持原策略，正常marker变化/缓存恢复与撤销后原安全确认闭合。
- 4c71340独立Spec/Standards PASS；无新schema，实际构建/部署/启用仍待，见[版本说明](docs/releases/v0.13.0-rc.2.md)。旧9连接已NLA+ignore-cert，未因批准扩大改写。

## v0.13.0-rc.1（公司部署与入口接受，2026-10-19）

管理员接入向导已部署并启用，正常ADMIN可打开页面并取得CREATE/CREDENTIAL_UPDATE能力；Backend升级26，原ON、原8自然刷新和九登记/四DATA保持。独立接受物料/配置/部署/启用/入口五层。完整新目标登记及Windows/RDP/NLA仍PENDING，STRICT和原精确例外保持；见[本次接收](docs/reports/FE-013D-公司部署与入口接收-20261019.md)。实际SOURCE792保持，无新构建/rc/正式Release。以下源码接收条目为历史。

## v0.13.0-rc.1（源码接受，2026-10-19）

- 新增管理员资源接入向导：网页选择VM并一次填写RDP与已有归属，后台生成连接配置、实际加载后唯一登记维护实例。
- 增加受限host worker、目标预留/维护闩、持久operation与未知效果确认，保留原C2连接选择入口。
- 支持仅本向导产物、维护无活动实例的有限凭据更正；默认STRICT/NLA。
- 累计5f690源码独立Spec/Standards PASS；候选构建/部署/启用与公司网页验收尚待，实际仍v0.12.0-rc.4。见[版本说明](docs/releases/v0.13.0-rc.1.md)。

## v0.12.0-rc.4（源码接受，2026-10-17）

2026-10-19最终公司开发接收：最后两轮真实RDP/普通用户断开/v1/USER_DISCONNECT revoke/释放及同singleton重新申请连接由独立3f685fa5接受，C2原范围COMPANY_ACCEPTED_WITH_EXCEPTION；单目标管理员证书例外/NLA及撤销条件保持，最终安全关闭。SOURCE717与host0d不变，无新构建/rc/正式发布，见[最终接收](docs/reports/FE-013-C2-rc4公司部分验收接收-20261017.md)。下方为较早时点。

2026-10-17公司部分接收：部署/ON-CAS/ACTIVE/原8自然SUCCESS、限定双角色真实页面、新NO_FILE一次201及UI普通释放与安全关闭已接受；真实RDP与session断开/revoke仍待。实际材料SOURCE717不改标为独立维护0d或本凭证提交，见[接收记录](docs/reports/FE-013-C2-rc4公司部分验收接收-20261017.md)。下方为原源码变更快照。

- 修复全局传输开启时NO_FILE租约错误prepare(NULL)及默认reuse误要求目录；真实传输与其它安全门禁保持。
- 用户主动断开后，凭精确已有v1 CONNECT成功凭证接受同session终态，不恢复取消的连接授权或放宽RELEASING围栏。
- 正式纳入已审host控制回执/入口、目标确认和Secret消费者精确重建修正；完整新候选与公司修复连接待执行，见[rc.4](docs/releases/v0.12.0-rc.4.md)。
- rc.3部署/原ON-CAS/原8自然SUCCESS及后续Java9/ACTIVE/正常登记、安全收尾已接受；原503和历史UNKNOWN保留，不以源码通过签RDP。

## v0.12.0-rc.3（停止兼容，2026-10-16）

- sync/revoke worker收到停止信号后不再领新工作，已领取任务按原事务/审计收尾并正常退出，批量/手动调用行为保持。
- 为不可变旧a60这一跳增加明确私有批准与原生停止/停后静止证明，严格绑定实际来源/执行配置及本op唯一迁移CID，不泛允许137或未知写者。
- 继承effective健康/探针序列化和正式入口修复；0a4累计双轴PASS，新候选及公司升级/目标验收待执行，见[rc.3](docs/releases/v0.12.0-rc.3.md)。原b289源/ON恢复已独立接收，不等于新功能已升级。

## v0.12.0-rc.2（正式入口修正，2026-10-16）

- 补齐正式运维Bash入口对C2/continuation/schema/source/shared parser模块的严格登记，保manifest/权限/封闭加载边界；真实Linux入口31项及独立双轴通过。
- rc.1已完成完整材料/八load，但入口拒绝且未升级；保原件，以[rc.2](docs/releases/v0.12.0-rc.2.md)新SOURCE材料继续原C2验收，未受影响业务结果继承。

## v0.12.0-rc.1（源码接受，2026-10-16）

- 管理员从PVE只读发现选择VM，再从公司明确批准的RDP选项登记资源，服务端重新校验两来源和重复身份。
- 新登记先维护，满足来源与原安全门禁后准入；旧合法租约保持，身份换绑保留后续C3。
- 增加受控来源STAGED/ACTIVE、精确catalog=B∪D及正常升级24→25唯一迁移/恢复消费；四项部署工具修正累计双轴通过。
- 新候选部署/启用/真实连接待验，见[版本说明](docs/releases/v0.12.0-rc.1.md)及[验收矩阵](docs/reports/FE-013-C2-验收矩阵-20261016.md)。旧材料不随源码更新反标。

## v0.11.0-rc.4（PREPARING，2026-10-12）

- D-117仅对本操作有精确native/事件/身份/非OOM证明的Guacamole SIGTERM/143确认，保原退出码与normal_exit=false；UNKNOWN同UUID不重stop，业务闲置/事务门禁独立。
- 完整COMMITTED登记证明与新的有效迁移维护授权分离，仍重新默认采样；旧批准/input不续写、不重新登记，普通register及未完成登记时效保持。
- 已接受开发源码617fe，独立Spec/Standards PASS；Windows/隔离Linux与合成边界见[接收报告](docs/reports/GOV-V2-04H-D117源码接收-20261012.md)。新冻结SOURCE以冻结记录和材料SOURCE-COMMIT/VERSION绑定，新native/物料/配置/真实迁移PENDING；业务仍旧1ff，rc.3和未执行a022计划保留。

见[rc.4说明](docs/releases/v0.11.0-rc.4.md)。以下旧候选条目保原历史时点。

## v0.11.0-rc.3（PREPARING，2026-10-12）

- 继承rc.2版本目录、集中配置与统一运维能力；补齐旧环境的批准来源/生成Compose绑定、固定Bash与SERVICE消费、实际命令继承及受信Secret实体关系，保留原配置/身份和现代严格门禁。
- 修复旧Guac静态入口与目标脚本的有限投影；D-115增加声明float有限精确比较、Guac完整ID到已验官方引用转换，以及仅legacy后台sync-worker的单字段目标CORS归一，不改API或真实旧配置。
- D-116保留健康探针历史原件，在登记比较中仅剔Health.Log；当前健康、顶层运行/退出状态和其它事实仍严格。原producer合法缺席worker的11观测受精确证明约束，第二次采样和恢复流程保持。
- 接受代码08e60，独立Spec/Standards通过；真实默认读取使用1b86，保存样本目标预览使用dbda/e94c，两分项已独立接收，保来源和动作边界，不签08新SOURCE单次全链。D-116未在公司实际登记。
- 最终冻结SOURCE、完整新native/八镜像/JAR/Manifest、load/配置/登记/迁移均PENDING。业务及Backend0024/Gateway0003不变；rc.1失败、rc.2/9eb静态材料和旧1ff运行保原身份，不重标旧候选或启用T2。

见[rc.3说明](docs/releases/v0.11.0-rc.3.md)、[当前状态](docs/project/STATUS.md)及[D115](docs/reports/GOV-V2-04C-D115源码接收-20261012.md)/[D116接收](docs/reports/GOV-V2-04C-D116源码接收-20261012.md)。

## v0.11.0-rc.2（修复候选登记，2026-10-11）

- 沿rc.1目录/配置/统一运维及首次迁移功能基线；新增实际native schema1侧车兼容，以同run COMPLETE/发布/cleanup/源与JAR/export回执证明成功，不要求producer从未写出的status。
- 正式run_id/input_digest唯一权威，所有别名/公开可选参数必须一致，VERSION不被矛盾provenance覆盖；两个Secret文件名局部变量准确命名，原argv/SQL/文件引用及PS敏感规则不变。
- 接受源码3747ebf，独立Spec/Standards PASS。业务与Backend0024/Gateway0003不变；0.x运维路径变化仍沿rc.1说明。最终冻结SOURCE与新镜像/JAR/Manifest PENDING，完整native待新卡。
- rc.1实际完整构建/装配阻断作为历史保留，不重标二进制；此前TEST_ONLY成功仅消费者诊断，不移至正式根、不作rc.2物料。公司load/配置/迁移未执行，T2复用不启用。

见[rc.2说明](docs/releases/v0.11.0-rc.2.md)、[侧车接收](docs/reports/GOV-V2-04B-侧车兼容源码接收-20261011.md)。以下rc.1/Unreleased段落保原时点内容与身份。


## v0.11.0-rc.1（开发候选登记，2026-10-11）

主题：版本目录、集中配置与统一运维入口，以及首次迁移适配。GOV-V2-02与GOV-V2-04A工具源码已接受；首次迁移入口接受源码a4723f64，最终候选由最后冻结集成提交及新物料Manifest绑定。

- 新候选采用flat-v2目录、完整受信模块加载和受控配置revision；旧环境按批准actual多来源输入登记，原控制env能力/bytes与角色配置分列。
- 首次迁移保实际ON/OFF意图，数据库门禁先于writer启动，定位变化受控派生；停止态PVE来源统一，UNKNOWN同UUID只查证既发效果。三个指定worker有限条件停止仍非graceful，DEF-014 OPEN。
- 0.x兼容变化：新目录/统一入口路径与集中配置工作流需要按首次迁移手册执行；不可直接移动旧根脚本或把历史运行改名。Backend0024/Gateway0003保持，无新业务schema。
- 尚未生成新镜像/JAR、部署/启用或执行公司迁移验收；不可变组件ID、清单摘要与最终SOURCE待冻结构建。未创建tag/release或正式ZIP。

见[候选说明](docs/releases/v0.11.0-rc.1.md)、[源码接收](docs/reports/GOV-V2-04A-首次迁移入口源码接收-20261011.md)。以下Unreleased及历史段落保留当时的快照与限制，不据此刷新当前运行状态。


## Unreleased

构建工具：Ubuntu原生入口完成真实验证，成为现有环境的日常完整候选默认构建方式；支持同输入接续，旧入口保留人工退路。跨提交组件复用尚未启用。

2026-10-01：FE-012-20/21原十五Linux入口按四run/三个测试SHA累计15/15接受；dc3a后五个fixture提交已分别独立审查并取得对应接受，产品/部署/构建源保持S13。本批仅文档收敛，待最终增量与PM合并裁定，尚未合并/推送或部署。见[累计收口](docs/reports/FE-012-20-21-原十五入口累计收口-20261001.md)及[最终来源映射](docs/reports/FE-012-20-21-最终源码与证据映射-20261001.md)。

### 远程会话事件收据与启动预检（FE-012-21）

- 连接与断开事件增加身份校验和持久收据；重复投递沿用原结果，未知提交结果有限重试后保留人工处理状态，避免误判连接已安全释放。
- API 与 Gateway 的启动预检共同检查数据库结构、事件能力及镜像来源；离线构建纳入预检脚本的内容和执行权限校验。
- Backend 迁移推进至 `20260913_0023`，Gateway 推进至 `0003_fe01221_event_contract`；数据库回退受备份证明与空身份数据门禁约束。PVE worker 仍默认关闭。
- 三项定向缺口已按冻结补充修复：Gateway 在领取前与发送前限制 UNKNOWN deadline/attempt 预算；Backend 新事件按 binding→receipt→sessions 获取锁并保留已提交 CONNECT replay 优先级；v1 session identity 原样写入，legacy 继续 strip。
- 固定398868c2的B1/B2约定16节点MySQL隔离与锁证据已接收；H单node、实际双MySQL SERVICE、候选镜像/OfflineRebase闭包及合法回退/升级回滚仍待，不代表新组合版本已经部署。

### Proxmox 快照新鲜度与容量展示（FE-012-20）

- 管理员资源列表按服务端容量摘要筛选、排序和分页，并区分已确认、待更新、检查失败及确定不可用；GET 继续只读已存观察，不触发 PVE。
- 后台刷新worker仍默认关闭；受控启停、fence/DB-only settle及host锁/残留保护已纳入候选，尚未部署或默认启用。
- 核心L01–L06、Profile A14不同用例、Profile B三个版本/run累计7/7已接收；迁移种子初始化及M3b持锁同步测试修复保持真实原断言，不重跑已接受前缀。
- L4B/L5原十五项累计15/15接受，保留各版本/run及历史失败，不重复原矩阵。真实脚本/隔离预检DB/strict Docker与合成健康的保证不外推为实际镜像load/up、组合部署或发布。

### 管理员工作空间管理

- C1：管理员可回读实例节点、VM ID、辅助地址、连接标识及非秘密兼容性状态；普通用户响应继续排除这些底层字段，秘密凭据不回显。
- 编辑窗口必须完成当前实例详情和环境绑定读取才可保存；失败允许重试，关闭/重开时旧请求与旧焦点回调不会影响新弹窗。编辑空输入保持既有基础设施值。
- 保留已在主线的 AB 环境选项独立分页、搜索缓存、鉴权失败清理及旧请求隔离。
- C1 代码固定为 `5d51a39ea84eb33fbad2259c2691bd81ae9d2b61`，独立本机审查通过；尚未部署该集成版本或完成公司专项验收。见[收口记录](docs/reports/FE-013-C1-主线收口-20260920.md)。

FE-012-20/21仍为未纳入main的Unreleased候选；历史运行版本不冒认为来自本候选。本轮不分配rc、tag或正式版本，不生成制品/交付包，飞书未同步回读。
