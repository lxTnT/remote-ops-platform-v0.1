# 项目决策记录

## 2026-11-02 用户暂停LDAP实际接入

用户说明公司Ubuntu VM尚无LDAP访问权限，先搁置AUTH-DOMAIN-001后续接入/部署/启用，暂不继续CA收集；原源码和v0.15静态材料接收保持，不回退主线、不删除输入/证据或改写未验项。此前TLS技术可达与公司正式访问授权分开，暂停期间不再连接目录或尝试其他出口。恢复须用户明确要求且访问权限具备，再核目标/CA/凭据和仍有效的材料。

现有本地账号路线继续可用于受限试用准备，实际人员/资源开放仍沿原范围；本决定不自动创建账号、开放资源或恢复旧暂停专项。详[当前任务](../tasks/AUTH-DOMAIN-001-公司LDAP域账户登录-20261029.md)。

## 2026-10-29 AUTH-DOMAIN-001采用现有LDAP并接收源码

用户确认现有Windows AD/LDAP、平台输入域账号密码、管理员逐人开通。首版采用严格StartTLS/单一UPN后缀、稳定目录标识/objectGUID、只读查询开通及会话状态复核，保留现有服务端会话、本地维护管理员和平台角色；不新增目录写入、全员导入或RDP凭据传播。默认关闭、API-only Secret/CA和离线依赖与业务一并实现，恢复首选同版关闭LDAP继续LOCAL，旧码回退须先正常撤销域会话并过schema门禁。

准备完成后未接续正式实施属于PM调度遗漏，已按一个连续任务修正；累计2069eb0独立Spec/Standards PASS，完整前检唯一P1关闭并接收主线。源码/隔离测试不等待现场凭据，真实目录与构建部署待私有输入绑定后继续；通知优先、不持续轮询、不重复普通批准。详[接收](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md)。

## 2026-10-28 接受人工真实功能证据并保持诊断边界

自动工具在用户完成解锁/前台登录后仍无法可靠识别网址，按工具策略停止；不反复要求用户操作或更换通道规避。已批准的正常ADMIN API独立准备1测试环境/VM112，保人类会话，由人类自己完成真实HTTPS/双向中文多行复制/重连/释放。PM接收直接人类结果，后台以精确lease/session/events独立核释放并正常DISABLED/MAINTENANCE收尾；不重建、改源码或伪造浏览器结果。

用户功能目标已人工确认，自动window.isSecureContext/navigator.clipboard/permissions、浏览器Cookie运行值及WS101没有直接观察，继续标NOT_OBSERVED，不把人工结果当自动全项或正式发布。不同证据层次分别记录，不为工具仪表重放已完成业务；见[接收记录](../reports/OPS-HTTPS-001-HTTPS与PVE恢复分层接收-20261026.md)。

## 2026-10-26 HTTPS信任范围与无效果原ID恢复

用户批准固定私有HTTPS入口与专用CA，仅当前公司Windows当前用户Root信任，不扩大设备、LocalMachine或内部TLS。服务器先完成一致MODE/Origin/Cookie配置及Nginx激活，之后恢复PVE；不能按错误顺序让host前检面对半套HTTP/HTTPS。当前Windows默认Schannel撤销错误和不可访问交互桌面不通过关闭验证解决，真实浏览器/RDP继续PENDING。

普通配置stage前和PVE host前检明确无效果的失败，采用准确批准、完整原件/运行基线、原ID不可变前件与一次绑定接续；未知作用不重发，已证完成仅补元数据。不得通用豁免pending或套用其他恢复合同。Business06b与独立Controller7d分别追溯，旧SDK实际合法终态兼容已验；本次初始化的B0/D10/catalog10保持，不为修来源回灌业务数据或删除连接。详[集中记录](../reports/OPS-HTTPS-001-HTTPS与PVE恢复分层接收-20261026.md)。

## 2026-10-22 C3实际接收与独立控制来源

C3采用同源隔离验收复用既有Windows，保正常认证、真实来源、RDP和正常回收；实际生产升级只做受影响入口/保护验证，D-B为空或旧快照缺失如实呈现。生产不改绑定造正向、不把UNKNOWN补为当前目标；正向与运行层证据分别接收，详[最终记录](../reports/FE-013-C3-公司开发验收接收-20261022.md)。

普通OFF缺步集中修正首次执行及原ID受限接续、三处精确装配，85300独立接受；BusinessS与Controller85300分列。原操作只补一次no-start，其余成功作用继承，正常完整尾段及功能意图恢复完成。源材料、控制源码及非执行凭证分别追溯，当前S物料不反标新源码；后续正常新版本使用flat-v2-off-worker-v1。最终运行39已独立接受，正式发布仍走原门禁。

## 2026-10-21 C3源码接收与一次full准备

原cafeb0审查两P2集中由0aa child修正，37e4fa2b独立增量接受、mustfix0；未变设计/算法/真实MySQL和原140继承，child31原件保持。源码链已ff主线，无代码适配，不为两修分配rc或重复全套。

按兼容功能批次分配v0.14.0-rc.1，正常full构建；新源仅在0aa外增加docs/与CHANGELOG非执行记录，再固定完整S。现有D-B0/新Windows缺口不阻断源码和物料准备，不等于正向验收豁免；当前窗不业务维护、不自动创建/克隆或解绑其它VM，用户取舍另记录。见[源码接收](../reports/FE-013-C3-源码接收与候选准备-20261021.md)。

## 2026-10-21 C3最小换绑子集及实施授权

独立aea7d1be接受固定73fcdb54设计、mustfix0；PM采用旧/新不同VM/CID同在有效D、新目标未绑定、保持归属的子集。B'∪D不变，可只改平台绑定，不把同VM换CID/跨归属/catalog发布混入首版。历史必须精确快照或未知，不能保了旧行却显示新VM；人工连接沿正常业务链。

用户已批准顺序推进，当前直接授权原开发独立树连续实现/测试，own隔离MySQL窗口由PM安排，不增加用户确认。固定源码接受后才绑定full候选和正常业务维护；[任务](../tasks/FE-013-C3-已有资源维护准备-20261021.md)顶部覆盖设计冻结时点“未授权”标题，设计字节不改。T2不采用、公司rc.3及R-045保持。

## 2026-10-21 T2负收益后保full并转C3

PM根据同代码真实native总wall裁定：auto192.536597487秒、shadow113.475665685秒，性能目标未达到；D证据独立接收通过不等于采用通过。当前不采auto、不维护rc.4，继续full，停止本批追加修正/benchmark/rc。保留已受审代码与不可变候选/资格证据，不反标已运行Business5a9/rc.3。

重复全量校验有可优化迹象，20GB只是派生逻辑读取量，不是实测物理IO/独立hash秒数。将去重留后续P2，重启先定ROI和完整性边界，不作为业务前置。按用户已批准顺序开始[C3只读准备](../tasks/FE-013-C3-已有资源维护准备-20261021.md)，先定最小可用维护范围；不需要用户再次批准普通准备步骤。见[最终裁定](../reports/TOOL-BUILD-002-auto实测与采用裁定-20261021.md)。

## 2026-10-21 T2源码接收及首次真实资格窗口

累计b637已合主线，首版仍仅frontend/JAR及合格官方TAR复用，api/gateway BUILT。当前按[任务C](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)先做一次真实shadow全构建资格和计时，不开放auto/业务维护、不生成第二产品版本。

资格通过后PM按既有用户批准记录非执行文档child、冻结一次auto产品来源并接后续维护；源码未变证据继承，无新增用户逐参数批准/人为短截止。公司运行和原FAIL/UNKNOWN不反向改标。

## 2026-10-21 TOOL-BUILD-002设计接受与实施边界

用户已批准本工程批次。A2ed的标准源码/装配闭包已双轴接受并入主线，保原3fd完整ControllerSource ABI；新flat受控模块可加载，不外推其可直接作为完整controller成功confirm。B首版只复用frontend/JAR及合格官方归档，API/Gateway保持本轮BUILT，未变peer/PVE/schema/legacy身份不放宽。

冻结设计daa4e03b的路径编码和事前input/事后result时序2项P2已由6d226e08窄报告闭合，当前实施授权见[任务](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)。full兼容、shadow资格、auto有限复用、真实无Git消费者和实际耗时共同验收；没有新的用户审批、缓存服务或旧业务全量。源码未完成前不预签T2可用或开启公司复用。

## 2026-10-20 共享发布/恢复共用证明与一次矩阵收口

用户明确要求PM整链梳理，PM已核写者、共同消费者、持久写序和新进程接续；专用7d工具修正未进入标准SDK是之前范围遗漏，后续日常能力统一落标准共享边界，旧7d仅保原op历史用途。普通deploy、config及向导child共用完整owner/effects证明，config origin按合法部分写接续，active代码选择与current配置按各自含义校验；已证明效果只补原ID元数据，效果未知不重发，历史终态先核请求ID且不冒live。

累计d7b独立矩阵与窄回归Spec/Standards PASS，0mustfix；已过UI/原81新进程等按来源继承，不相加/不重全量。V2§0已固化“部署与恢复修正必须覆盖共同消费者”，当前未生成rc.3前一次整合后冻结，保持八镜像/JAR同源和T2关闭。当前站点统一测试证书授权/保NLA及R-045边界不变，不扩大Windows账号权限。依据[系统复核](../reports/FE-013D-部署恢复链系统复核-20261020.md)及[接收](../reports/FE-013D-共享恢复矩阵源码接收-20261020.md)。

## 2026-10-20 COMPANY-TEST-RDP-EXCEPTION-20261020及源码接收

用户明确扩大原批准至当前公司开发测试部署全部Windows RDP目标，现有/后续、DEDICATED/POOL及既有管理员测试账号均覆盖，保持NLA，不逐VM续批或填理由。7024bytes/265fbbd1补充合同与8211并行，新typed站点flag默认false、此站正常启用，新COMPANY_TEST_VM_EXCEPTION不改旧enum/旧任务语义；其它部署默认严格，不从名称/DB标签猜站点授权。R-045风险保留，管理员不称最小权限。

累计4c71340独立dafa5cf2双轴PASS、原两P1关闭；新作用guard在原high锁内且先于child claim/作用，旧无acceptance不从DB AWAITING/新flag授新grant。原2c6 FAIL/run4未知保留，无新schema/公开HTTP/plan字段，rc.2拟同head26正常升级，实际新政策尚未启用。见[源码接收](../reports/FE-013D-统一证书策略源码接收-20261020.md)。

## 2026-10-19 FE-013D部署与入口范围接收（非执行凭证）

独立fc4c70df接受实际物料/配置/部署/启用/入口五层，PM据固定51份执行及6份独立封存文件接收同范围，COMPANY_DEPLOYMENT_ENTRY_ACCEPTED / TARGET_PENDING。运行来源792/v0.13.0-rc.1、Backend26；原0d仅SOURCE25前置工具来源，不混标业务或移植特殊恢复代码。正式八load准确在目标26升级成功后、启用前，raw/先验daemon身份分别记录。原失败、首只读SQL stderr缺口及独立未亲自现场读取的边界保留，不扩成产品失败或未采事实。新目标/Windows、证书草案、正式Release未通过或扩大，STRICT/NLA及原精确例外保持。详见[接收](../reports/FE-013D-公司部署与入口接收-20261019.md)；无架构或范围变更，不反标792或重构建。

## 2026-10-19 FE-013D源码接收与候选边界

用户批准以管理员网页一次输入完成资源接入。冻结设计8211采用专用Unix socket/root worker、无Secret业务状态/预留、全Guac维护闩、正式producer/config/Java及原子MAINTENANCE登记；后台生成CID/catalog/批准映射，原C2连接选择路径保留。累计5f690经独立0f84684f Spec/Standards PASS，PM接收源码；首实现与中间失败记录保留。

分配v0.13.0-rc.1作为本批候选，索引/本地远端tags与已认证GitHub releases查重无冲突。八镜像/生产JAR从必要文档完成后的同一clean SOURCE完整构建，T2不启用；业务717/host0d不是新候选来源。默认STRICT/NLA，新的测试证书选择草案待人类决定，原单目标例外不扩散。源码接收不签公司部署/网页接入/Windows或正式发布。见[源码接收](../reports/FE-013D-源码接收-20261019.md)。

## 2026-10-19 C2公司开发验收裁定（非执行凭证）

按冻结v2 SHA-256 7946d836a07641d2bca649afecad8b84f1f71a26e1701deb2897be9589f297da及原矩阵，继承此前已接受范围、接收独立3f685fa5的921成功增量，C2本次公司开发验收裁定COMPANY_ACCEPTED_WITH_EXCEPTION。两轮真实RDP/普通用户disconnect/v1/USER_DISCONNECT revoke/release/同singleton真实复用闭合；单目标管理员证书例外/NLA/撤销条件保持，R-045继续开放。原password错误、503/up UNKNOWN与helper停止原件保留，不重构建或修改SOURCE717/host0d。正式发布、医院/干净安装/文件方向/完整登记UI与旧FE012不扩签；后续C3和T2/维护工具整合按下一范围裁定。见[最终接收](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)。

## 2026-10-19 FE013-C2-TEST-RDP-EXCEPTION-20261019（人类决定及实施凭证）

用户明确批准仅公司内网既有C2私有选择绑定的唯一TEST/DEDICATED测试连接、原登记和同一既有管理员RDP账号ignore-cert=true，保持NLA；只替代本目标ADR-0046/D-054最小权限条件，不把管理员称为最小权限，不扩至原八/全局/医院/预生产/生产。接受目标身份校验与共享管理员凭据风险，受信任证书具备/用途变化/用户撤销时撤销。实际身份/配置仅公司私有。已按既有producer/统一config实施，独立b9586236接受新增367；1业务launch实际8个guacd client，认证失败不是功能PASS，真实桌面及桌面后断开/撤销/复用仍PENDING。见[接收凭证](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)，不改冻结程序/材料或重构建。

## 2026-10-17 rc.4执行结果记录（非执行凭证）

717/v0.12.0-rc.4与独立宿主维护0d实际完成原25eb、ON/effects/CAS、正常ACTIVE、自然8/8刷新及限定双角色页面和NO_FILE新申请/释放，625与101封存范围已由cd8c50f7独立接受。原up UNKNOWN及已删临时proof不补造，原503不改成功；没有重up/stop/disable/DDL/登记。真实RDP与session断开/revoke未发，Windows权限/证书事实仍待，不据部分接受关闭C2。本文只登记事实，不改变下方执行合同、SOURCE、代码或物料，维护源码独立受审分支保存。见[凭证](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)。

## 2026-10-17 FE-013C2租约闭环最小修复与新候选

真实NO_FILE租约在全局传输开启时错误prepare(NULL)，默认reuse也错误要求目录；仅对实际持久冻结双方向false/目录NULL证明目录不需要，有目录/未知元数据/其它复用门禁保持。直接v1闭环测试另确认用户disconnect原子取消claim后真实既有session终态被拒；同批最小修复保持取消与新连接拒绝，仅在原认证/canonical event、持久断开请求/同reference revoke、锁定session及完整匹配v1 CONNECT成功receipt共同证明下接受该session终态。不恢复claim/intent、不为新session或任意CANCELLED开放，不改authorize/commit/CONNECT/TTL/key及RELEASING当前代次revoke围栏。

固定50909f1已独立双轴PASS，原受审host修正与实际3ab/rc.3部署、Java9/ACTIVE/登记、安全收尾结果分列接受；运行业务修复必须进入v0.12.0-rc.4新clean主线SOURCE/完整同源八镜像JAR，不能外置host热改。Backend25不重DDL、原登记/catalog9复用、首503历史保留。RDP证书链及Windows最小权限事实未定，不随源码通过授例外。权威为[唯一任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)与[接收摘要](../reports/FE-013-C2-rc3接收与rc4修复源码接收-20261017.md)，不混入T2或C3。

## 2026-10-16 C2旧源停止适配与恢复接收

原a60两个Python PID1 worker无TERM退出handler，真实daemon等待60秒后137/nonOOM；不视为graceful。5078受审外置controller修复有效健康/Compose探针单次解码，同b289 DDL前恢复原源/ON已独立接收8b3d57f0，原8自然新成功，旧源码/材料/失败不改。

PM接受窄a60受控终止后静止合同，非连续空闲：精确私有批准source/image/project/Cmd/执行scope、原native意图/TERM-timeout强杀证据、同CID/事件覆盖、全部写者和durable/事务静止，才进入停后baseline/备份/唯一DDL。0a4修正SQ1唯一本op migration CID/phase及SQ2可信PUBLISHED角色/实际scope，累计独立双轴PASS。未来worker Event停止新领取、durable工作按原协议收尾。正常新源仍exit0，未知/OOM/外来writer/代码覆盖或observergap拒绝，不能泛豁免137/角色。精确执行与rc.3候选见[唯一任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)。

## 2026-10-16 FE-013C2冻结与正常升级

以4019为基线，实现f5及修正29fe累计独立双轴通过。单provider只读发现、明确批准D、catalog=B∪D、D空旧exact、STAGED/ACTIVE失效与nullable新登记标记按[冻结v2](../design/FE-013-C2-当前主线实施方案-20261016.md)执行；不扫描自动授权、不提供自由CID绕过、不以ENV承诺实时感知外部Secret变更。旧合法租约保持，实际换绑PATCH拒绝留C3。

本批v0.12.0-rc.1源24→25属于正常deploy唯一迁移，不另造通用迁移平台。先旧catalog8空D STAGED升25，再独立影子9/精确D1、正常加载/实际Java副本/ACTIVE。一次Backend备份、保四data，DDL前受信源恢复/DDL后向前恢复25及UNKNOWN先查原效果。真实目标仅公司私有明确选择，现成合法普通用户/证书条件按实际证据，不伪造登录或继承旧8例外。版本、窗口与允许动作由[唯一任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)统一绑定，DEV-FAST连续推进。

## 2026-10-14 PVE迁移解析遗漏与最小恢复

旧三PVE消费者完整inspect有相同权威名称/地址ExtraHosts，新三角色均无；迁移未继承旧显式映射是已证实原因。采用专用可选私有映射来源接入配置revision、权威Compose生成、差异及读回，并补正常配置更新所需ON/OFF观察；沿用未改变的rc.5业务材料，独立维护controller固定增量审查后定向恢复。原严格TLS、数据与历史操作记录保持。范围和连续执行授权见[04L任务](../tasks/GOV-V2-04L-PVE解析配置修复-20261014.md)，功能以自然刷新成功验收。

2026-10-14执行及独立封存复核ACCEPTED：原八实例自然新SUCCESS，原ON与配置登记恢复，四data保持；宿主a4、业务a60/rc.5分别记录。首FAILED之外有限completed-link经原plan/效果/来源核验解除普通pending阻断，原失败字节与状态不改。未来包源清单补新增接续模块，当前材料不热改；主线整体保已审链与既有凭证，不重已完成效果。


## 2026-10-13：DEV-FAST与D119–D122有限接续

| 决策 | 冻结语义与当前边界 | 权威依据 |
| --- | --- | --- |
| D-122 / 9f7部分启动的有限目标替换 | 现接口不能直接换镜像/目标，采取同操作受信supersession，保原plan/派生/effects及旧UNKNOWN，D121和所需恢复支持同批冻结。四已健康data明确保rc.4/F2来源，不为标签重建；新应用/PVE严格新材料，保原ON与最终配置发布。此取代本轮全12同创建SOURCE额外约束，不假同源、不回灌或任意跳pending | [同04K有限替换裁定](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md) |
| D-121 / 宿主与镜像SERVICE预检入口分离 | 宿主flat/legacy包根校验不应无条件用于镜像/usr/local/bin；保host信任与原SERVICE/schema合同，修真实镜像入口并补构建期定点探针。现F2制品不可假称已修，部分迁移的制品替换/合法接续须据实际状态明确裁定，禁止盲重放或手种完成 | [同04K镜像停点修正](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md) |
| D-120 / 已批准Secret关系在迁移确认中消费 | 旧→目标的data/PVE worker mount比较只允许按原G7角色/用途/FD实体与内容证明的source_path→approved_path；数据卷、target/type/rw/网ID及其它字段保持，后续新→新回读仍严格。修独立维护controller，保四已新data和原UNKNOWN，只确认不重up | [同04K数据停点集中修正](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md) |
| D-119 / 持久停止证据与维护控制器 | Docker有限历史不可当持久接续证明。原Guac事件raw已保存、fresh查询为空时，修正受信持久证明/明确采纳与实时对象核验；本次独立固定源码维护控制器操作原rc.4/F2及9f7，不热改业务材料、不重构建/重登记/重stop，双来源如实记录。代码和入口一次固定增量审查后再现场接续 | [当前04K停点修正](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md) |
| D-118 / 开发阶段快速迭代（用户确认，2026-10-12） | DEV-FAST-20261012：按结果连续授权与执行，默认按任务有效性/当前环境控制；真实风险才增门槛，未变证据继承，文档一次收口。PM负责避免逐步骤审批/短时效/反复组包循环，新会话和委派必读，冻结制品不因协作规则同步重建 | [规范V2第0节](../development/开发与部署规范V2.md#0-开发阶段快速迭代优先) |

D122动作前统一在耗时before后、ISSUED前核actual plan/有效时段；准备按trusted oldplan+target绑定。原批准到期后显式maintenance-approval独立续窗，绑定同原批准/oldjournal/唯一child/真实target配置，原件和intent不改，不扫描、不回退。UNKNOWN只确认及COMPLETE/metadata收尾不重开动作窗口。R1/R2/R3及续窗已独立通过，累计源码b2eed已接受；真实新材料与维护窗口尚未生成，现场尚未验收。


## 2026-10-12：D-117 首次迁移停止与登记时效

| 决策 | 冻结语义与当前状态 | 权威合同与接收 |
| --- | --- | --- |
| D-117 / 精确停止及持久登记证明 | Guacamole本操作143仅在native PASS、精确intent/CID/窗口和原生SIG15/die/确停/非OOM、回检成立时单独确认，normal_exit=false，不借DEF-014或证明事务已清。迁移admit在完整COMMITTED/input/approval/acceptance链和新有效维护授权下复用历史来源，仍fresh默认采样；普通loader/register/未完成resume时效保持。源码617fe已双轴接收，现场迁移仍待 | [集中卡](../tasks/GOV-V2-04H-迁移停止与登记时效集中修正-20261012.md)、[路径补充](../tasks/GOV-V2-04H-说明文档路径补充-20261012.md)、[SIGTERM语义](../tasks/GOV-V2-04H-SIGTERM回执语义补充-20261012.md)、[隔离Linux卡](../tasks/GOV-V2-04H-隔离Linux定向验证授权-20261012.md)、[源码接收](../reports/GOV-V2-04H-D117源码接收-20261012.md) |

旧登记和rc.3/a022保原件，修正进入新rc.4材料，不热补旧材料、不重登记。最终SOURCE由冻结记录和材料SOURCE-COMMIT/VERSION绑定，不回填版本说明自身未来SHA。实际维护、idle/事务/队列、原ON/OFF和UNKNOWN停诊断仍依新具体卡，源码接收不授权业务动作。

## 2026-10-12：GOV-V2-04C冻结决策

| 决策 | 已冻结语义与边界 | 权威合同 |
| --- | --- | --- |
| D-115 / 首次迁移角色读回归一 | 声明float按有限解析值精确比较，不用epsilon；仅Guac完整ID等已验材料唯一官方行ID时转换目标ref；legacy sync-worker仅在固定后台命令/无端口、批准单origin等API/target条件下临时对齐CORS。这是目标调整，旧worker值不宣称等价；API、其它角色、modern和实际环境不改 | [集中修复卡](../tasks/GOV-V2-04C-角色读回差异集中修复-20261011.md)、[源码接收](../reports/GOV-V2-04C-D115源码接收-20261012.md) |
| D-116 / 登记比较与健康诊断分离 | raw Health.Log留在sample/journal/acceptance，比较副本只剔该历史；当前Health.Status/FailingStreak、State顶层退出/运行身份、Secret/源/网络/其它未知事实仍严格，second sample和发布顺序保持。唯一可缺观测是原producer已证明absent/id=None且NONE/db=false/admission=false的PVE worker，不加env_enabled=false限制；presence变化拒绝 | [登记修复卡](../tasks/GOV-V2-04C-登记健康日志比较修复-20261012.md)、[最终源码接收](../reports/GOV-V2-04C-D116源码接收-20261012.md) |

两项产品已接受至08e60基线；目标预览真实结果与默认读取分项来源不同，独立分项核对及后续正式登记/迁移仍分列。决策不授权通用字段忽略、任意tag等价、全局CORS变更或新业务执行。

## FE-014技术验收检查点：2026-10-08

固定生产源码79c7c767c32a48e60afdeb967890d815cc92f032、兼容基线b7d9da62e3785bac9e68c5509db51592657db856的受控合成开发验收已接受：控制闭环/同CID/新CID持久性、A0同0024读写与原停用、真实认证/API/页面及精确收尾。测试资产和本文档收口不改变受测生产字节，也不把已有79c物料重新标为收口HEAD。真实PVE、业务部署、全部故障/正式恢复演练与发布不随之通过；飞书同步回读单独登记。

当前结论及精确边界以[验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)和[运行说明](../development/FE-014-root持久化控制说明.md)为准。以下带旧日期记录保留历史，不再把FE-014写成仅设计或Linux未运行。

## 2026-10-04 TOOL-BUILD-001 T1默认构建入口（ACCEPTED）

PM已全文/hash核13454字节独立真实报告529f0a9df67b811fa6fa1c5ac96f2d19c4479b111c18d053331c8e9bb9b54e81，无本窗真实阻断；正式裁定现有Ubuntu/daemon及批准离线输入下日常完整候选默认native。权威接收报告由PM撰写：docs/reports/TOOL-BUILD-001-T1-真实验收与日常入口切换-20261004.md。旧PowerShell人工退路、T2未启用、宿主publish未通过/业务未部署边界保持。

详见[真实验收与入口切换](../reports/TOOL-BUILD-001-T1-真实验收与日常入口切换-20261004.md)。

## 2026-10-01 当前补充：十五入口累计接受与合并就绪边界

- PM已接受原十五入口四run/三个测试SHA累计15/15，关闭原源码准入的十五保证缺口；各原版本/run和失败证据保留，不重跑、不冒充同轮全测。见[累计收口](../reports/FE-012-20-21-原十五入口累计收口-20261001.md)。
- dc3a后五个fixture修复逐增量独立通过并取得对应接受；最终运行/测试源2d1172a保持，本轮仅文档，待最终Spec/Standards/来源增量与PM合并裁定。main/GitHub仍015ea276，PM于10/1已核；不据本文合并或推送。
- H/SERVICE/实际镜像闭包/合法回退和业务升级仍是后续制品/运行门禁；依据原版本规则，不自动新增为全部源码合并前阻断，也不提前豁免。源码、VM同步、运行、发布、飞书回读分轴。
- 默认零added-cap策略与明确Profile B entrypoint策略结果不互代；实测PID1/probe/prepare与短暂Nginx继承上限区分，真实-t及原配置保全不变。FE-014/19D等其他阶段授权不扩大。

以下9/28补充为历史，当前来源与门禁见[最终映射](../reports/FE-012-20-21-最终源码与证据映射-20261001.md)。本段仅记录PM冻结裁定，未新增运行授权。

## 2026-09-28 历史补充：D113接收与组合候选边界

- D-113：固定产品S7、测试S11/S12/S13三个run的原七节点累计7/7接受，停止重复测试；旧失败、历史安全字段缺证和证据root不倒签、不清理，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md)。
- 组合候选沿main→S13既有30提交线性链纳入来源映射；不cherry-pick重演、不只摘末三测试提交。当前仅最小文档集成与一次独立核查，目标Unreleased，不等于main/部署/发布已通过。
- L4B/L5十五项记 `PENDING_MAPPING`，下轮逐保证映射已有证据和实际host/SERVICE/rollback覆盖或确需补项，既不自动加矩阵也不豁免。
- 核心、Profile A/B及F21隔离接受分别继承；H、真实双库SERVICE/镜像闭包/合法回退/实际升级回滚保持待验。FE-014、19D及其他任务权限不扩大。

依据[组合候选映射](../reports/FE-012-20-21-组合候选源码与证据映射-20260928.md)。以下为原日期决策记录，保留历史表述与证据时点。

## 历史记录（保留原日期）

更新时间：2026-09-09

状态：`ACCEPTED` / `PROVISIONAL` / `SUPERSEDED`

| ID | 状态 | 决策 | 理由/影响 |
|---|---|---|---|
| D-001 | ACCEPTED | 当前主会话作为项目经理/产品负责人会话 | 维护范围、任务、风险、验收和跨会话协作，不被大块实现细节淹没 |
| D-002 | ACCEPTED | V1定位为远程工作空间平台 | 不替代VPN和医院堡垒机，不做资产级代理 |
| D-003 | ACCEPTED | 首期选择10家医院试点 | 先验证价值与兼容性，再扩展至100家 |
| D-004 | ACCEPTED | 首期部署于公司机房单物理服务器 | 物理机和Proxmox已交付；具体医院VPN可达性继续通过POC验证 |
| D-005 | ACCEPTED | 虚拟化优先使用Proxmox VE | 从零建设、成本和API能力匹配MVP |
| D-006 | ACCEPTED | 工作空间使用Windows VM | 医院VPN客户端主要支持Windows |
| D-007 | ACCEPTED | 使用Apache Guacamole提供浏览器RDP | 工程师无需在个人电脑安装远程客户端 |
| D-008 | SUPERSEDED | 应用栈使用Vue 3 + FastAPI + MySQL 8.0 | Vue 3与FastAPI继续有效；MySQL 8.0部分由D-020/ADR-0025替代 |
| D-009 | ACCEPTED | 用户使用飞书身份登录 | 复用现有企业身份，不新建独立账号体系 |
| D-010 | ACCEPTED | 医院主数据从飞书多维表格单向同步 | 飞书是主数据源，医院业务唯一标识用于关联 |
| D-011 | ACCEPTED | V1使用管理员/普通用户两级角色 | 当前所有运维均可访问已接入医院，不做医院级授权 |
| D-012 | ACCEPTED | 工作空间通过租约独占 | VPN账号多为单用户，避免多人互踢和状态不透明 |
| D-013 | PROVISIONAL | 同时验证固定VM和共享池 | 共享条件不能只按VPN品牌判断，必须经过兼容与清理验证 |
| D-014 | ACCEPTED | V1不做VPN自动登录、MFA自动化和SSH代理 | 控制复杂度并保留医院原安全链路 |
| D-015 | ACCEPTED | V1增加工作电脑与Windows VM之间的受控文件上传、下载 | 使用Guacamole RDP虚拟磁盘；上传/下载独立授权、租约级隔离、审计和自动清理；不负责绕过堡垒机向医院资产传输 |
| D-016 | ACCEPTED | Phase 0复用现有1台Ubuntu 24.04 VM和10台Windows 10 VM | 不重建基础设施；Ubuntu作为Guacamole/POC管理节点，Windows VM用于VPN兼容与远程桌面验证 |
| D-017 | ACCEPTED | 采用“个人电脑开发、公司工作机执行、Proxmox承载”的环境分离模式 | 当前Codex位于个人电脑，只生成代码和执行包；公司工作机负责部署、采集脱敏结果和回传；个人电脑不直连公司及医院环境 |
| D-018 | ACCEPTED | 个人电脑与公司工作机之间采用受控文件传输 | 个人电脑生成版本化ZIP、文件清单和SHA-256校验值；公司工作机校验后解压执行；真实配置和Secret只在公司环境创建 |
| D-019 | ACCEPTED | 平台业务组件统一容器化，当前外网窗口只预装稳定基础能力 | Proxmox宿主机不装业务组件；Ubuntu安装Docker、SSH、QEMU Agent及基础工具后制作基线快照；自研服务按版本离线交付 |
| D-020 | ACCEPTED | V1业务数据库采用MySQL 8.4 LTS | 新建业务库直接使用8.4；Guacamole POC的独立MySQL 8.0暂不升级，正式生产化前单独验证，详见ADR-0025 |
| D-021 | SUPERSEDED | Phase 0隔离POC临时豁免统一可信时间源要求 | 时间同步已按D-023完成并验收；历史豁免不再适用 |
| D-022 | ACCEPTED | Git与飞书知识库采用双层知识管理 | Git是技术规格、任务、ADR、脚本和报告的权威来源；个人飞书知识库用于项目全景、阶段总结、执行过程、踩坑和复盘；按里程碑单向同步摘要，不自动反向覆盖Git |
| D-023 | ACCEPTED | PVE作为Ubuntu与Windows VM的内部NTP入口 | PVE必须先同步到公司批准的可信上游；Ubuntu使用timesyncd、Windows使用W32Time持续同步；Guest Agent不替代NTP |
| D-024 | ACCEPTED | Phase 0以`PASS WITH FOLLOW-UP`退出并进入Phase 1基础开发 | 代表性医院链路及核心技术POC已通过；热点医院、换IP复验、医院链路分段稳定性和全量Windows授权转为强制FOLLOW-UP，不阻断P1本地基础开发，但阻断正式医院联调和生产化 |
| D-025 | ACCEPTED | Phase 1交付包必须以公司Ubuntu 24.04 VM为实际执行目标 | Windows PowerShell仅用于个人电脑本地开发验证；交付包必须包含Ubuntu前置检查、MySQL 8.4运行时验收、备份恢复、回滚和脱敏结果回传说明；r3缺失该部分，已由r4补齐 |
| D-026 | ACCEPTED | 公司Ubuntu不下载容器镜像，所有镜像通过独立构建环境离线交付 | 镜像包必须固定`linux/amd64`平台、版本/摘要、逐镜像SHA-256和整包校验；Ubuntu只执行校验、`docker load`和本地启动 |
| D-027 | ACCEPTED | 个人电脑Docker Desktop作为Phase 1受控镜像构建与本地容器验证环境 | Docker Desktop 4.84.0、Docker Engine 29.6.2、Buildx 0.35.0、WSL2/Linux containers和`linux/amd64`能力已验证；仅使用脱敏代码和测试数据，不连接公司/医院网络；构建产物仍须通过版本化镜像ZIP、Manifest和SHA-256交付，公司Ubuntu只导入运行 |
| D-028 | ACCEPTED | 公司侧每个阶段只接收一个总交付ZIP | 总ZIP内包含代码、离线镜像物料、部署/校验/回滚说明、Manifest和SHA-256；个人电脑与公司工作机之间不再并行传输多个代码/镜像压缩包，Ubuntu仍只执行离线导入和运行验收 |
| D-029 | ACCEPTED | V1业务库UUID统一使用MySQL `BINARY(16)` | ADR-0026已确定应用层使用Python `uuid.UUID`，迁移、外键、索引和审计对象ID保持同一物理类型；任何改为字符串必须另行ADR和数据迁移 |
| D-030 | SUPERSEDED | 首版保留飞书OAuth架构但延期真实登录联调；保留真实Base医院同步 | 认证入口部分由D-031替代；真实Base同步仍保留，按D-030的受控应用凭据、启动同步和周期同步规则执行 |
| D-031 | ACCEPTED | V1首版采用本地账号密码登录，保留飞书OAuth/域账号登录架构但延期真实接入 | 首批用户不超过10人且受控域名/域账号暂不可用；先用后台创建的本地账号验证业务与P2管理员流程。默认管理员通过空库一次性CLI引导创建，不使用固定默认密码；密码Argon2id哈希、最小12字符、绝对会话24小时不滑动续期、5次失败锁定15分钟；管理员可创建/禁用/解锁/重置用户，系统始终保留至少一个有效管理员。身份模型使用users + user_identities + local_credentials，不自动合并外部身份；Cookie写操作启用Origin/Referer CSRF校验。飞书医院主数据同步不受本决策影响 |
| D-032 | ACCEPTED | P2-002 的 Proxmox CA 采用运行时只读注入，API 容器内强制校验证书 | PVE CA 不进入 Git、镜像或交付包；公司 Ubuntu 受控 CA 文件通过 `PROXMOX_CA_CERT_HOST_PATH` 只读挂载到固定容器路径，应用使用 `CERT_REQUIRED` 和主机名校验；CA 缺失/无效时 fail-closed。必须分别通过容器 CA 加载、容器内 HTTPS GET、只读 Token 刷新和快照写入门禁后，才能关闭 P2-002 |
| D-033 | ACCEPTED | 所有新设计和功能先完成项目经理范围评估与冻结，再生成唯一最终交付包 | 开始实现前必须明确范围、非范围、依赖、验收、现场门禁、回滚和交付边界；设计或功能仍在变化时只允许使用临时构建物，不得写入正式 `artifacts/` 或传输到公司；代码、测试、任务书、项目台账和本地知识库镜像全部冻结后，每个阶段只生成一个绑定同一冻结提交的最终 ZIP。 |
| D-034 | ACCEPTED | P2-003采用独立受控 Gateway、一次性浏览器入口和Guacamole 1.6.0认证/Listener扩展 | 应用侧Provider不等于可用Gateway。Gateway不得访问Guacamole MySQL/guacd后端网络或暴露管理API；connect/disconnect事件必须受控认证并可靠转发；API、Gateway、sync-worker、MySQL和Guacamole按最小权限隔离Secret。具体合同、扩展POC、Gateway实现、离线交付和公司闭环验收拆为P2-003A～E，全部完成后才生成唯一最终ZIP，详见ADR-0034。 |
| D-035 | ACCEPTED | P2-003运行时使用三把方向密钥，浏览器handoff路径在真实Guacamole证据前保持空配置并fail-closed | `X-Remote-Ops-Gateway-Key` 同时保护 API→Gateway 的 launch/revoke；`X-Guacamole-Control-Key` 保护 Gateway→API 授权/提交；`X-Guacamole-Event-Key` 保护 Gateway→API 生命周期事件；三者必须互不相同且不进入浏览器。P2-003B尚未证明最终Web路径、fragment和票据放置方式，Gateway默认不允许任何handoff path，P2-003D/E取得证据后再写入公司配置；不把猜测路径写进正式交付。 |
| D-036 | ACCEPTED | P2-003D将Gateway拆为受控控制面和专用数据库面 | Gateway 需要自己的MySQL 8.4持久化库，但不得加入Guacamole后端网络；Compose中Gateway加入internal的`remote-ops-control`、`gateway-db`和扩展控制网，API/同步worker不加入`gateway-db`；详见已接受ADR-0035。该接受不等于公司现场通过。 |
| D-037 | ACCEPTED | P2-003B生产扩展使用独立的`guac-extension-control`网络和第四把扩展密钥 | 该internal网络仅连接Gateway与Guacamole；扩展从HttpOnly ticket Cookie读取短期票据，通过受控redeem/event接口与Gateway通信；不进入`guac-backend`/`rdp-egress`，不把票据或目标信息放入URL；详见已接受ADR-0036。该接受不等于真实浏览器闭环通过。 |
| D-038 | ACCEPTED | P2-003D采用单服务专用Ingress网络、最小迁移Secret和可重复Schema初始化 | API/Gateway/Guacamole分别加入仅连接自身的非internal `api-ingress`/`gateway-ingress`/`operator-ingress`，宿主端口仍只绑定127.0.0.1；Ingress bridge显式关闭IP masquerade/ICC，但不把非internal网络当作无外联边界，现场仍需IT批准的无外联或主机防火墙证据；Gateway迁移接收最小方向Secret并等待健康数据库；Guacamole schema一次性root初始化并由消费方只读挂载；验证器检查 API/Gateway/Guacamole 实际 HostConfig/NetworkSettings/Compose/`ss` 端口、网络options/成员和 CA HTTPS 健康。2026-08-07本机审查与隔离真实容器回归通过；接受不等于公司 Ubuntu/IT 无外联或P2-003E现场通过，详见ADR-0038。 |
| D-039 | ACCEPTED | P2-003D运行时验证器必须以真实Docker元数据字段契约和负向回归为发布门禁 | 不再使用会混合镜像EXPOSE与宿主映射的`NetworkSettings.Ports`判断“无宿主端口”；实际端口只读取`HostConfig.PortBindings`。验证器必须固定Compose项目名、严格要求每个服务唯一容器、完整检查所有服务网络集合和Internal/driver、检查全部worker运行态、one-shot停止且ExitCode=0、配置健康检查为healthy、入口端口完整集合仅允许指定回环绑定，并清除大小写代理变量执行直连TLS。个人电脑静态/语法/真实容器与字段回归通过后才允许重建唯一正式ZIP；公司Ubuntu现场证据仍是最终门禁。 |
| D-040 | ACCEPTED | P2-003E采用公司侧显式Fixture描述文件和只读预检作为浏览器闭环硬门禁 | P2-003有独立Compose项目和`app-mysql`命名卷，不能假设其他运行时已有医院/环境/实例/用户数据。医院仍仅通过飞书同步进入当前库；管理员仅通过API/受控界面创建脱敏`TEST`环境、实例和操作员。公司侧`runtime/p2-003e-fixture.env`只引用对象标识，预检必须验证同步医院、启用环境、可用实例、catalog映射、操作员和近期安全PVE快照；未通过时不得申请租约、启动handoff或写成现场通过。 |
| D-041 | PARTIALLY_SUPERSEDED_BY_D-099（egress、cookie-only和现场门禁保留） | P2-003F补齐现场可执行性：最小功能egress、Nginx HTTPS与cookie-only browser handoff | `sync-worker` 仅加入受控 `feishu-egress`，`guacd` 仅加入受控 `rdp-egress`；Docker成员隔离不能替代公司目标allowlist，`validate`必须读取IT/安全脱敏批准证据。P2-003E的多表就绪判断进入应用只读CLI，Shell仅编排；公司Nginx是唯一浏览器入口；本地账户通过Secure HttpOnly Cookie和Origin/Referer CSRF检查进入受控验收页；Gateway ticket只存在HttpOnly Cookie，并固定handoff到`/guacamole/`。D-099仅取代“当前浏览器外层必须HTTPS”的子结论，其他边界保留。 |
| D-042 | ACCEPTED | P2-003E的Windows RDP认证仅使用公司侧受控catalog的最小测试账号边界 | NLA 不得降级。受控catalog为公司主机只读文件/Compose Secret，仅Guacamole和P2-003E readiness命令可读取；其中可含`username`、`password`、可选`domain`和`security=nla`。API、Gateway、浏览器、Git、镜像、日志和交付包均不得得到或回显这些值。账号由公司IT/平台管理员按单一脱敏Windows测试VM、最小权限、可轮换和可停用原则创建；验收结束后旋转/禁用并删除catalog/临时Fixture。该边界已通过本机静态、正向和负向复审；公司真实NLA连接证据仍由P2-003E取得。 |
| D-043 | ACCEPTED | Docker Hub不可用时允许P2-003显式使用可追溯历史业务镜像进行离线继承重建 | 默认在线Dockerfile不变；离线路径必须基于完整commit的git archive，在断网状态卸载旧项目并以`--no-deps --no-index`安装当前项目，验证依赖specifier、pip check、源码/迁移/入口精确覆盖、import来源和linux/amd64；新镜像及Manifest记录基线Image ID/原revision/构建模式且禁止retag。2026-08-08真实断网实构及TAR/Manifest/SHA交叉核对通过，详见ADR-0042。 |
| D-044 | ACCEPTED | P2-003候选ZIP不得跨越项目台账/知识库提交继续使用 | D-033的完整源码SHA绑定同样覆盖项目台账和本地知识库镜像。本次提交后，已生成的ZIP只是过期候选，不得传入公司；必须以新的完整SHA重建业务镜像、Manifest、JAR和唯一最终ZIP，再启动P2-003E公司执行。 |
| D-045 | PARTIALLY_SUPERSEDED_BY_D-099（单一Origin和fail-closed保留） | P2-003浏览器 origin 使用三变量精确、HTTPS、fail-closed 初始化契约 | `APP_CORS_ORIGINS` 与 `GATEWAY_BROWSER_ALLOWED_ORIGINS` 各含一个 JSON origin，并与 `GATEWAY_GUACAMOLE_BROWSER_ORIGIN` 原始值完全一致；三者无路径且必须为 canonical origin。D-099将当前 scheme 从强制 `https` 改为由统一模式显式选择 `http` 或 `https`；Compose、preflight 和 Backend/Gateway controlled config 仍同时校验，`.env.example` 只含保留占位符。 |
| D-046 | PARTIALLY_SUPERSEDED_BY_D-098（API 基线保留；FE-012 worker 范围由 D-098 接管） | P2-003F 缺陷 #4 为 API 增加独立 Proxmox egress | 原 API-only 成员范围被 D-098/ADR-0067 扩展为 FE-012 的 API + revoke-worker；非 internal、`masquerade=true`、`ICC=false`、IT/主机防火墙证据、不得复用 Feishu/RDP/Guacamole/Gateway DB 网络等约束继续有效。 |
| D-047 | ACCEPTED（本机集成；现场待验证） | P2-003F 五项公司验证缺陷统一以 `2bccd6a` 为基线整合 | admin-cli TTY、浏览器 Origin、sync-now runtime-env、OPERATOR `name` 和 API Proxmox egress 必须共同保留；重叠文件按合同合并并经本机静态/负向/相关测试验证。该集成不生成交付包，不替代公司 Ubuntu、IT、真实 Base 或 Guacamole 证据。 |
| D-048 | ACCEPTED（范围冻结；实现与现场待验证） | P2-003H 统一处理 r6 现场剩余缺陷 | 将 Proxmox 出口默认路由与 URL 合同、Guacamole Secret/数据库密码启动边界、Gateway revoke reason、ticket cookie TTL 和容器内 helper 证据纳入同一修复批次；公司现场 Nginx/helper 若与当前源码不一致先按版本漂移核对，不把临时修改直接视为源码修复。全部实现、测试、审查和台账冻结后只生成一个新最终 ZIP；P2-003E 在新包上重新执行完整闭环。 |
| D-049 | ACCEPTED（本机实现；公司待复验） | P2-003H 本机修复保持 fail-closed 的运行时证据边界 | API 仅通过显式 `proxmox-egress` 获得默认出口；PVE URL 在配置、provider、preflight 和容器内只读 GET 中统一要求 HTTPS `/api2/json`；Guacamole wrapper 保留官方 `MYSQL_PASSWORD_FILE` 合同，仅规范 root-only Secret 到临时 `guacamole` 用户只读文件；Gateway revoke reason 和 ticket TTL 合同由测试锁定。上述结果只代表个人电脑本机实现和门禁通过，必须以最新冻结 SHA 重建唯一 ZIP并在公司 Ubuntu/PVE/Guacamole 现场复验。 |
| D-050 | SUPERSEDED（历史 r7 已作废） | P2-003H 修复后的唯一 r7 交付包绑定冻结提交 | 历史 r7 曾完成离线业务镜像、Manifest/SHA、扩展 JAR 和唯一 ZIP 组包；由于 P2-003I 新提交，其 `SOURCE-COMMIT.txt`、镜像 Manifest 和外层 SHA-256 不再是当前主线交付绑定。当前必须按最新冻结提交重新生成唯一 r8，未取得公司现场脱敏证据前不得关闭阶段。 |
| D-051 | ACCEPTED（本机实现；公司待复验） | P2-003I 对 r7 三项现场缺陷采用最小 fail-closed 修复 | Compose 渲染的 `{}`/`null` 仅等价于 API 非出口网络的优先级0；Proxmox egress 仍必须显式100。Guacamole wrapper 只把受控密码导出给容器内官方子进程并保留文件边界。Gateway 仅对已持久化事件的迟到/重复回放返回幂等确认，撤销票据不得创建新事件，真实 body 冲突仍为409。r7 包因新提交失效，全部测试/台账冻结后重新生成唯一 r8 包；Windows VM 自签名证书不通过代码放宽校验处理。详见ADR-0044。 |
| D-052 | ACCEPTED（本机实现；公司待复验） | P2-003I 补齐 Compose 网络成员解析缺陷 | `has_service_network` 必须接受 Docker Compose 2.40.3 将声明成员渲染为 `{}`、`null` 或空值的形式，同时继续拒绝未知成员；`proxmox-egress` 的优先级仍必须显式为100。r8 因该修复产生新提交而失效，必须按最新冻结 SHA 重建唯一 r9 包；Windows VM 自签名证书仍不通过代码放宽校验处理。 |
| D-053 | ACCEPTED（本机实现；公司待复验） | P2-003 readiness 必须绑定运行中 Guacamole 实际 catalog | r8 的 extension redeem 409 与 catalog 在 gate/launch 后变化一致；保留 `GUACAMOLE_CATALOG_BINDING_MISMATCH` fail-closed。precheck/gate 先比较主机 catalog 与运行中 Guacamole 文件且不输出摘要；任何变化均要求 reload、fresh precheck/gate 和全新 launch/ticket。当前不接受 `ignore-cert`，证书例外需另行安全决策，详见 ADR-0045。 |
| D-054 | ACCEPTED（短期例外；r10实现待完成） | P2受控测试短期允许catalog使用`ignore-cert=true` | 仅限公司内网、指定脱敏Windows测试VM、TEST/DEDICATED环境和最小权限账号；必须保持`security=nla`，不适用于医院、预生产或生产。须在源码allowlist、测试和r10包中正式实现，不再允许现场修改Python/Shell或容器挂载；catalog变更仍执行reload、fresh gate和新ticket。受信任证书具备后移除，详见ADR-0046。 |
| D-055 | ACCEPTED | Phase 2正式前端拆分为FE-002、P2-004、FE-003和FE-004 | P2-003E受控验收页只证明API/Gateway/Guacamole/RDP链路，不是产品前端；FE-001仅含登录、医院目录/详情、远程环境配置和同步状态。先实现FE-002普通用户连接闭环，再实现P2-004管理看板/审计与FE-003用户管理，最后由FE-004统一完成前端镜像、同源部署、单一ZIP和公司联调；范围冻结前不生成正式包。 |
| D-056 | ACCEPTED（本机实现；公司待验收） | FE-002、P2-004、FE-003 统一进入 FE-004 最终交付 | 三项功能的代码、测试、接口合同和本机审查已完成，统一由 FE-004 冻结部署范围、生成唯一最终ZIP并执行公司浏览器验收；不生成中间交付包，最终包绑定最新完整提交。 |
| D-057 | PARTIALLY_SUPERSEDED_BY_D-099（镜像、路由和回环端口保留） | FE-004正式前端采用专用不可变镜像和同源入口 | 前端使用`remote-ops/frontend:<冻结标签>`专用`linux/amd64`镜像，仅加入`frontend-ingress`，主机端口仅回环发布；Nginx同源代理`/`、`/api/`、`/v1/browser/`、`/guacamole/`，不得静默改为宿主静态文件。D-099仅取代当前浏览器外层必须HTTPS的子结论；镜像、路由、网络和交付绑定仍有效。 |
| D-058 | ACCEPTED（项目经理验收校准） | FE-004 r1 记为核心链路通过，不作为阶段无条件 FINAL PASS | 公司证据证明部署、同源路由和正式 Vue→API→Gateway→Guacamole→RDP 核心链路通过；但 API 时间缺少 UTC 标识违反 FE-002/P2-004 合同，且 rollback/redeploy 和部分浏览器验收无证据。新增 FE-004A 修复与补验，冻结后只生成唯一 `v0.4.0-r2` 包；r1 保留为核心链路证据。 |
| D-059 | ACCEPTED（项目经理范围冻结） | FE-004B纳入r1补测缺陷和全部UX建议 | DEF-1～DEF-4与UX-1～UX-10纳入FE-004A/B同一修复范围；用户不采用硬删除，保留停用以维护审计和外键历史；force-release必须同时证明租约终态和RDP不可操作。所有代码/测试/台账冻结后只生成唯一r2。 |
| D-060 | ACCEPTED（本机实现；公司待验收） | FE-004B采用Gateway session-status与Guacamole受控断开完成释放闭环 | 普通/强制释放在外部会话可能存在时均保持`RELEASING`；Gateway仅向生产扩展提供固定`ACTIVE/REVOKED/EXPIRED`状态；扩展收到撤销/过期后关闭tunnel，API只在撤销和disconnect双事实成立时终态释放。查询失败不得假报成功；详见ADR-0048。唯一r2生成前保持公司现场待验收。 |

| D-061 | ACCEPTED（本机实现；公司待复验；区域部分已被D-063取代） | FE-004C处理r2补验缺陷并增加UX-11 | revoke-worker必须有独立固定日志和提交前快照；区域 option ID 映射要求仅保留为历史背景，当前由D-063/ADR-0051移除区域读取和展示；extension events 409 保持 fail-closed 并要求固定 code 诊断；RDP handoff 在新标签页打开，原平台页提供返回/断开控制。r2因源码变化失效；详见ADR-0049。 |
| D-062 | ACCEPTED（本机实现；公司待复验；区域部分已被D-063取代；历史物料已作废） | FE-004D处理r3主动断开、重连、Lookup和UX-12缺陷 | Gateway revoke 在同一事务内失效 browser session；生产扩展真实 Listener 在 connect 后启动 session-status 轮询并关闭已撤销 tunnel；释放后新 lease 使用新 ticket/session，首次 connect 2xx，旧/冲突/跨租约请求继续固定409；Lookup 显示映射要求仅保留为历史背景，当前由D-063/ADR-0051移除区域读取；申请成功弹窗自动关闭。r3因源码变化失效，r4曾按冻结提交生成但已被FE-005源码变化作废；详见ADR-0050。 |
| D-063 | ACCEPTED（范围冻结；本机实现/公司待复验） | FE-005移除区域依赖并改为医院名称搜索 | V1 不再同步、解析、请求元数据、写入或展示区域；`hospitals.region` 仅保留历史兼容列，更新不覆盖，新记录为空；旧配置中的`region`键兼容忽略。API和前端只按医院名称包含搜索，唯一标识仅作只读消歧，同名医院全部展示。r4因新源码变化作废，完成本机门禁和台账冻结后只生成唯一r5；详见ADR-0051。 |
| D-064 | ACCEPTED（本机实现；公司待复验） | FE-005A 先诊断再改变会话行为 | Gateway extension event 对外继续保持固定409和既有 fail-closed 合同；只新增白名单诊断 reason 与不可逆 tunnel hash 前缀，按 Lease-B 时间窗口关联证据后才决定下一行为修复。缺少 disconnect witness 不得提前释放租约；详见 FE-005A 任务书。 |
| D-065 | ACCEPTED / COMPANY_VALIDATED | FE-006 统一前端异步交互与工作空间申请状态 | 申请分为 acquire/connect/opened/failed 状态，连接失败不得重复申请租约；成功 handoff 后父页面卸载弹窗；目录/审计 URL 状态、局部刷新、防重复、键盘/焦点和脱敏反馈统一实现。公司 r11 已完成真实浏览器、新标签、焦点、断开关标签和管理页面矩阵。 |
| D-066 | ACCEPTED（本机实现；公司待验证） | FE-007 采用服务端 Cookie 轮换和独立用户断开语义 | 同源服务端在 redeem/handoff/reconnect 时同时清理 `/` 与 `/guacamole` 的旧 HttpOnly ticket/session 路径并签发 fresh cookie；前端不得接触 `document.cookie`。用户断开只撤销当前 tunnel、保留租约并等待 disconnect witness 进入 `DISCONNECTED`；普通释放、管理员 force-release 和 409 fail-closed 合同不改变。详见 ADR-0052、FE-007 公司 AI 交付说明。 |
| D-067 | ACCEPTED（本机实现；公司待验证） | FE-007A 采用唯一 handoff 窗口、动态迁移 head、失败 session 回收和无会话安全收口 | 每次 handoff 使用不可预测的唯一窗口名，避免同浏览器复用旧 Guacamole SPA 上下文；readiness 从 Alembic graph 读取唯一非空 head；Gateway 只回收超过 grace 且没有 connect 事实的过期 browser session；断开超时兜底必须同时满足 revoke 成功、无活动 RemoteSession、无 CONNECTED intent，并保留独立审计，不伪造 disconnect witness。首连失败且仍为 LEASED、只有已消费 handoff claim 且无活动事实时，普通释放仅启动同一安全时钟并先进入 RELEASING，不得立即终态。旧 ticket/cross-lease/revoked event 409 继续 fail-closed。详见 ADR-0053。 |
| D-068 | ACCEPTED（本机实现；公司待验证） | FE-007B 断开后创建新会话并清理 Guacamole SPA 认证上下文 | `DISCONNECTED` 租约的下一次进入必须创建新 pending launch intent；旧 claims/intents 先失效并排队 revoke。`INITIAL_REDEEM` 仅对新 `PENDING` intent 允许 `LEASED`/`DISCONNECTED`，旧 intent、旧 ticket、cross-lease、revoked event 继续 409。handoff 前只删除 `localStorage.GUAC_AUTH_TOKEN`，前端不得接触 `document.cookie`。详见 ADR-0054。 |
| D-069 | HISTORICAL / SUPERSEDED_BY_D-070 | FE-007C 由服务端首轮 session-status、共享 handoff 注册表和活动租约刷新收口 r8 DEF-15/DEF-16 | Production Listener 在 connect 后立即查询一次 session-status，再按有界周期轮询；REVOKED/EXPIRED 关闭实际 tunnel，前端窗口只作辅助。handoff Window 引用放在模块级注册表，详情页与会话页共享；RDP 已在新标签页打开时不提供只会聚焦当前平台页的“返回工作空间”按钮，平台页显示标签切换提示；“断开连接/释放”才关闭登记窗口。r9 公司回传证明 Listener 运行时链路仍未可达，历史 UX 结果保留但 r9 不再执行。详见 ADR-0055。 |
| D-070 | ACCEPTED（本机实现；公司待验证） | FE-007D 监听器可达性与跨平台交付 | 生产扩展必须在注册、事件接收、认证用户凭据回退和首轮 session-status 轮询处输出固定脱敏日志；缺少运行时配置或浏览器 Cookie 时继续 fail-closed，不放宽 409。发布 ZIP 必须显式使用 `/` 条目名并在公司执行 `unzip -t`/条目完整性检查，避免 Windows 反斜杠导致 Ubuntu 跳过文档。详见 ADR-0056。 |
| D-071 | ACCEPTED / COMPANY_VALIDATED | FE-007E 复用 revoke-worker 完成到期清理并收敛同步/旧事实/失败租约语义 | `expire_due_leases` 接入现有 revoke-worker 受控周期，保留活动会话、CONNECTED 事实、revoke 成功和审计 fail-closed 门禁；撤销消费后旧 Ticket/旧幂等键的新事件固定409，精确重复仍可幂等；API 不读取 Feishu Secret，前端不提供即时同步按钮；纯失败 `RELEASING` 显示“释放中（自动清理）”，与真实断开等待区分。公司 r11 已完成到期、旧键、同步、浏览器和回滚矩阵；详见 ADR-0057。 |
| D-072 | ACCEPTED | 公司验收后的凭证提交不反向改变已执行发布包 | 发布冻结 SHA 继续唯一绑定 ZIP、Manifest、JAR 和镜像；公司验收后的提交仅可更新任务/ADR/验收矩阵/公司手册的状态与非执行性摘要，以及项目台账和本地知识库镜像，并明确引用已执行包/SHA。该凭证提交不进入包、不触发重打包，也不得伪装成新的 `SOURCE-COMMIT`；若需修改命令、合同、包内执行内容或运行时代码，则原包失效并重新发布。 |
| D-073 | ACCEPTED | Phase 3 前端优化采用“试点前基线、首批受控优化、其余版本冻结” | 前端体验直接影响耗时、失败率和满意度，不能等试点结束后才处理；但持续改版会污染指标。FE-008 先关闭 P0/P1，再由 2～3 家或代表用户执行固定版本，最多一次受控优化后冻结剩余十家版本；大型视觉和信息架构重构后置。 |
| D-074 | ACCEPTED（FE-008范围补充） | Phase 3 试点前纳入管理员看板运营筛选 | FE-008 在现有管理员租约查询契约上实现医院名称、用户和日期范围筛选，使用可读标签、URL/query 恢复、清空和分页重置；不接受原始 UUID 作为产品搜索输入，不恢复区域概念，不修改后端状态机。持续自动刷新、内部枚举优化和文件传输另立后续任务，避免污染试点基线。 |
| D-075 | ACCEPTED（FE-008原型基线） | Phase 3 试点采用现有领域页面加局部状态反馈 | 采用方案 A：医院目录/详情/申请、我的会话、管理员看板、审计、用户和同步保持独立页面，仅补齐可观察状态、筛选、错误恢复、焦点和防重；方案 B 的统一工作台/分步向导后置到 Phase 3 评估，不在试点前引入新状态或跨端合同。看板筛选 URL 中若保留 `hospital_id`/`user_id`，它们只能来自已加载的受控可见选项；首次加载会校验并清除未知值，用户不能自由输入或通过 URL 注入任意 ID。 |
| D-076 | ACCEPTED（FE-008交付边界） | FE-008 以完整运行时包承载试点前端基线 | FE-008 只修改前端和文档，但公司执行需要与已验收 FE-007E/r11 运行时同一套 API/Gateway/Guacamole/镜像/JAR 输入；组包器新增 FE-008 release family，包内唯一入口为 `FE-008-company-ai-runbook.md`，版本采用 `0.6.0-r1`。任何前端新提交都会使该包失效并要求重建；公司执行状态由 D-077 记录。 |
| D-077 | HISTORICAL / SUPERSEDED_BY_D-078 | FE-008 r1 核心验收凭证与后续试点边界 | 历史记录：公司先回传首批 3 站点核心 PASS，因此当时未外推为十家整体通过；后续十家固定模式试点已由 D-078 收口。 |
| D-078 | ACCEPTED / COMPANY_VALIDATED | FE-008 r1 十家固定模式试点收口与后续边界 | 公司已回传 SITE-01～SITE-10 使用同一 r1 完成 dedicated-instance T1/T2/T3，10/10 成功、无失败、无协助、满意度 5/5；关闭固定模式试点，不外推为 POOL、多连接 catalog 或实例管理界面已完成。`ROLLBACK_REDEPLOY` 因无失败未触发，保持 PENDING。FIND-01/02/03 分别登记为 P2/P2/P1 后续任务；用户管理权限专项仍不属于本轮阻塞。依据 D-072，本次仅更新凭证/台账/知识库，不改变已执行包。 |
| D-079 | HISTORICAL / SUPERSEDED_BY_D-082 | FE-009 以深模块和串行切片统一收口三项试点后续 | 深模块、串行切片、人工受控清理和不增加 PVE 写权限仍保留；其中“FE-009 不单独出包、最终与 FE-010 联合交付”的子范围已被 D-082 取代。详见 ADR-0058。 |
| D-080 | ACCEPTED（FE-010 设计） / SUPERSEDED_BY_D-082（联合包子范围） | FE-010 在独占租约上提供受控协作和唯一控制权交接 | 单主租约、实名参与者、control_epoch、关闭见证和受控重连仍是 FE-010 历史设计；其中“FE-009/FE-010 最终联合单包”的子范围已被 D-082 取代，FE-010 当前 DEFERRED / POC_BLOCKED。详见 ADR-0059。 |
| D-081 | ACCEPTED（本机实现；公司待复验） | FE-009 接续 FE-008-DEF-01，补齐到期扫描可观测性与 RELEASING 安全收口 | `revoke-worker` 每轮记录固定计数；`LEASED`/`DISCONNECTED` 继续保留活动/外部事实 fail-closed 门禁；到期 `RELEASING` 仅在超时、revoke 全部成功且无活动/外部事实时安全收口，其他情况继续 `RELEASING`。worker 与 API 使用相同宽限/告警/扫描配置；详见 ADR-0060。 |
| D-082 | ACCEPTED（FE-009 独立试点） | FE-009 在 FE-010 POC 阻断期间独立发布 `v0.7.0-r1` | 解除旧的“FE-009/FE-010 必须联合出包”口径。FE-009 builder 显式要求 frontend image，包名固定为 `FE-009-remote-ops-v0.7.0-r1.zip`，README 唯一入口为 FE-009 公司手册；仅纳入 FE-009 当前任务/ADR/手册/报告和必要历史运行基线，排除 FE-010 POC、`docs/project`、evidence、旧执行入口和其他正式 ZIP。包级有效性以冻结 SHA、包内 SOURCE-COMMIT、MANIFEST-SHA256、JAR/image SHA 和 validator 结果判定；本机/包级 PASS 不代表公司 PASS。 |
| D-083 | ACCEPTED / DEFERRED / POC_BLOCKED | FE-010 因 Guacamole 同连接 join 与控制交接 POC 架构阻断延期 | FE-010 不进入 FE-009 包，不修改 FE-009 运行代码；重新启动前必须取得新的 POC 可执行性证据、解除阻断并重新评估范围、验收、回滚和交付边界。 |
| D-084 | ACCEPTED / COMPANY_CORE_PASS / FOLLOW_UP_REQUIRED | FE-009A 采用当前释放撤销代际与受控恢复 | 历史 housekeeping dead letter 不得永久阻塞当前释放，但当前 required revoke 必须真实成功；仅同 lease/reference 已撤销或不存在可幂等成功，其他冲突固定409。公司 r2 已完成 DEDICATED/POOL 各三次固定序列、真实 MySQL/Java/Compose 和 rollback；`CONCURRENT_RETRY` 因无安全现场 seam 保持 PENDING。详见 ADR-0061。 |
| D-085 | ACCEPTED / LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING | FE-009B 采用受保护配置三态与包内版本化 JAR | `compatibility_key`、`vm_ip`、`guacamole_connection_id` 在通用 PATCH 中省略/null 均保留，非空才替换；归属字段 null 仍用于 DEDICATED/POOL XOR。Guacamole JAR 必须从当前解压包绑定并校验 realpath/SHA，rollback 显式进入上一批准包。POOL 文案改为“池内实例/可复用实例”，不扩大全站 UI。实现与本机门禁已通过；公司运行时/浏览器/rollback 仍待验证。详见 ADR-0062。 |
| D-086 | ACCEPTED / POLICY_ACTIVE / TOOLING_SHADOW_COMPLETE / REUSE_DISABLED | 后续发布采用变更分级与组件级制品绑定 | 新任务使用 `RC-PATCH/RC-RELEASE/RC-CRITICAL` 固定分类接口和强制升级规则；REL-001B 已在本机完成 Manifest v2、Git blob 输入摘要、制品 SHA、工具链、来源包校验和 shadow mode。正式 builder 复用仍关闭；首次启用前另行接受决策并执行定向验证，期间继续整仓 HEAD 绑定，禁止人工例外。详见 ADR-0063、REL-001B。 |
| D-087 | ACCEPTED / LOCAL_GATES_PASS / PACKAGE_PENDING / COMPANY_PENDING | 首个运维受控试用包采用申请前按需Proxmox刷新 | r3继承FE-009B并增加两阶段按需刷新：只刷新缺失/过期候选，外部I/O不持租约锁，刷新后重新进入既有事务；DEDICATED最多1个、POOL最多2个。同幂等键的可重试外部状态失败安全 reopen，provider 单次调用硬上限10秒、单次申请刷新预算硬上限20秒。保留900秒fail-closed、只读PVE权限和管理员手动刷新；周期worker、PVE启停、FE-010和完整视觉重构延期。详见ADR-0064、FE-009C。 |
| D-088 | ACCEPTED / VISUAL_DIRECTION_SELECTED | FE-011 采用“角色任务侧栏”完成渐进前端重构 | 保留 Vue、三个独立路由、API、权限和租约状态机；用户从三套同内容方向中选择第一套 16:9、1920×1080 修订版。1920×1080 仅为主要设计视口，1440×900、1366×768 和更窄桌面必须响应式重排；表格不得推宽整页。中文主标签、次级诊断码和危险操作合同保持；不纳入自动刷新、PVE启停、FE-010、文件传输或权限模型。详见 ADR-0065、FE-011 和视觉方向选择记录。 |
| D-089 | ACCEPTED / SCOPE_FROZEN / FE012-01-03_LOCAL_PASS / FILE_TRANSFER_POC_COMPANY_PASS / FE012-05_READY | FE-012 以资源配置、新鲜度/到期释放和租约文件传输形成内部试用累计包 | 服务端统一资源配置评估；申请和 DISCONNECTED 新会话按需刷新 PVE；到期立即复用受控 force-release 链关闭 RDP。释放原因与复用状态正交，主动/到期/强制释放在 revoke、会话、文件清理、PVE 和绑定门禁全部成功时自动 READY，只有真实异常才人工复核。文件传输采用租约隔离 RDP virtual drive，新环境上传开/下载关、既有双向关；接受不扫描/不限扩展名/无单文件与租约额度的内部长期策略，但保留路径、磁盘、并发、审计、kill switch 和清理。rc3 公司 POC 已满足正式实现前置条件，FE012-05 可开始；最终 `v0.9.0-r1` 仍须等待正式实现、本机门禁、累计公司验收和发布冻结。详见 ADR-0066、FE-012、FE-012-05。 |
| D-090 | ACCEPTED / LOCAL_GATES_PASS / REVIEW_PASS / RC_ONLY / COMPANY_PENDING | FE-012-04F 采用证据分层和字节级两阶段 RC 收口真实文件传输 POC | 已确认修复仅包括 guacd uid 1000 的 tmpfs 可写性；公司六步协议序列必须冻结，但“第二个成功 ACK 抛 FILE_TRANSFER_STREAM_NOT_STARTED”与当前源码/包内字节码不一致，不作为已确认根因。解释器在既有公共 seam 内增加 socket-scoped、有容量/TTL/方向上限且可被合法新流覆盖的 metadata 终态幂等及脱敏异常诊断，未知流继续 fail-closed；实现及 Spec/Standards 复审已通过。先生成唯一 `v0.5.5-rc1` 非交付候选，公司用同一字节完成真实 Windows 5 分钟、RDPDR、BOTH 上传下载和审计；PASS 直接认定原 RC，不重建，FAIL 才另开 rc2。FE012-05 继续阻断。 |
| D-091 | ACCEPTED / RC2_COMPANY_FAIL / PARTIALLY_VALIDATED / SUPERSEDED_BY_D-092 / NON-DELIVERY | FE-012-04G 以真实协议语义修复外来 Guacamole 流并生成 rc2 POC | 公司五次真实浏览器会话和脱敏抓包确认：`audio`/`clipboard`/`audioinput` 等未注册流的 `blob/end/ack/error` 被解释器误送自有传输状态机，`FILE_TRANSFER_STREAM_NOT_STARTED` 杀死 tunnel；此前“第二成功 ACK 跨流不匹配”正式勘误。解释器只对自身注册的传输/metadata/终态流执行策略、审计和 fail-closed，其余结构合法指令原样转发且不抛异常；自有流策略拒绝使用逐流 abort 保持 RDP。公司 rc2 已证明该原始缺陷关闭，并验证真实下载、清理、租约隔离与 NLA；但上传路径、BUSY、紧急开关语义和审计故障注入仍使整体 FAIL。rc2 只保留为历史，后续由 D-092 接管。详见 FE-012-04G。 |
| D-092 | ACCEPTED / RC3_COMPANY_PASS / POC_COMPLETE / NON-DELIVERY / FE012-05_UNBLOCKED | FE-012-04H 以真实上传路径、逐流拒绝、显式紧急开关和可注入审计收口 rc3 POC | rc3 接受受控根路径/嵌套上传名并拒绝越界；STREAM/DIRECTION BUSY、方向拒绝、kill switch 和审计开始失败只终止当前文件流，不杀 tunnel；普通方向策略按租约冻结，全局开关即时生效；POC-only generation 注入不进入默认生产 JAR。精确包 `v0.5.5-rc3` 绑定 SOURCE `4af238c1…`、SHA-256 `ef2238ff…`，公司真实 Guacamole/guacd/Windows RDP/RDPDR/Compose 取得 11/11 与 `POC_RESULT=PASS`。fresh UPLOAD_ONLY 策略快照和 25 字节协议上传证明映射正确，初版 DEF-POC-16 撤销为自动化注入测试伪影；无 rc4。FE012-05 可进入正式实现，但原生 Guacamole 文件选择器人工 UX、生产接线、累计公司验收及 rollback/redeploy 不由 POC 代签。详见 FE-012-04H 与 FE-012-05。 |
| D-093 | ACCEPTED / FE012-05_LOCAL_IMPLEMENTED_REVIEW_PASS / RELEASE_PREP | FE-012 累计试用包必须以单一冻结 SHA 绑定发布链和公司入口 | FE012-05B/FIX-01～04 已完成正式实现并通过第七轮 Spec/Standards 双轴复审；旧 FE-009 validator 的真实源码树误报已修复，敏感扫描仅放行非引号 `setting(*_PROPERTY|*_ENV)` 解析器标识符并保留硬编码负向。FE012-07 使用专用 builder/validator 生成 `FE-012-remote-ops-v0.9.0-r1.zip`，包内排除 POC/evidence/docs/project，绑定当前生产 JAR、linux/amd64 镜像 Manifest、SOURCE-COMMIT、根 Manifest 和外层 SHA。发布冻结后任何包内代码、脚本、合同或文档变化都使包失效并必须重新冻结；公司浏览器、真实文件选择器、RDP、审计、清理和 rollback/redeploy 证据仍保持 `COMPANY_PENDING`。详见 FE-012 主任务与 RELEASE-CHECKLIST。 |
| D-094 | ACCEPTED / FE012-09_LOCAL_IMPLEMENTED_REVIEW_PASS / MAIN_INTEGRATED / v0.9.0-r1_COMPANY_FAIL | FE-012 公司阻断以一个原子任务修复 HTTP 状态适配、terminal event durability 和 revoke reason | `v0.9.0-r1` 继续 `COMPANY_FAIL/PACKAGE_SUPERSEDED`。FE-012-09 已在 Gateway HTTP adapter seam 规范化 transfer status，并在事件存储 seam 以精确 ticket/launch/lease/tunnel 身份、固定长度内部 marker 和 terminal fence 闭环 missing-predecessor；MySQL lock conflict 与 Java close 使用类型化有界重试。旧票新 connect、跨租约、payload conflict 与 backend witness 继续 fail-closed；`NEW_SESSION_AFTER_DISCONNECT` 仅为 housekeeping。最终 Spec/Standards 无 P0/P1/P2并已合入 main；重新冻结前不得生成 `v0.9.0-r2`。 |
| D-095 | ACCEPTED / FE012-10_LOCAL_IMPLEMENTED_REVIEW_PASS / MAIN_INTEGRATED / COMPANY_PENDING | Guacamole 协议流身份与平台业务传输身份必须分离 | Guacamole stream number 只在当前 socket/tunnel、方向和代际内路由，允许跨连接复用；每个被接受的文件传输由 production 扩展生成不可预测、全局唯一的业务 ID，并在 START/COMPLETE/FAILED/CANCEL 及有界重试中保持稳定。Gateway/backend 既有 exact replay、payload conflict、全局唯一和 fail-closed 合同保留，不以删唯一约束或吞 409 绕过。r2 的 `FOREIGN_OR_LATE_STREAM_DROPPED` 先按业务 ID 冲突的下游症状处理，只有修复后独立 RED 才另立根因；本地实现和双轴复审已完成，仍等待下一候选包公司验证。详见 FE-012-10。 |
| D-096 | ACCEPTED / FE012-11_LOCAL_IMPLEMENTED_REVIEW_PASS / MAIN_INTEGRATED / COMPANY_HYPOTHESIS_TEST_REQUIRED | RDPDR 协议盘名使用固定 ASCII 值，中文只作产品显示 | 公司 r2 补验已排除 RDPDR 协商、drive-path、guacd 挂载和目录权限，观察到硬编码中文共享名损坏/截断并导致 Windows 入口无法打开。后端、Gateway 与生产 Java 扩展已统一使用精确 `RemoteOps-Files`，不拼接医院、用户、租约或目录信息；旧值和任意漂移继续 fail-closed。FE012-11 本机合同/HTTP seam/双轴复审已通过，但该修改仍是待公司 `\\tsclient` open/read/write 证伪的兼容性假设；若 ASCII 名完整但 BOTH 仍失败，停止并另立设备级诊断任务。详见 FE-012-11。 |
| D-097 | ACCEPTED / FE012-12_RELEASE_FREEZE_PREP / COMPANY_PENDING | FE-012 下一候选包固定为 v0.9.0-r3 且回滚状态不得在现场漂移 | r1/r2 保留为 superseded 审计证据；r3 builder/validator 只接受固定版本并只能写入独立 `artifacts/fe012-r3/`。唯一公司入口累计 FE012-10 的业务传输身份与 FE012-11 的 `RemoteOps-Files` Windows 合同，八个新增字段必须逐行存在；当前没有批准兼容回滚包，故包内固定 `ROLLBACK_TARGET=BLOCKED`。冻结后任何包内变更使候选失效；公司真实 RDPDR、传输、审计、清理和 rollback 未通过前不得标记正式试用 PASS。详见 FE-012-12。 |
| D-098 | ACCEPTED / FE012-15_LOCAL_IMPLEMENTED_REVIEW_PASS / COMPANY_PREFLIGHT_PASS / COMPANY_PENDING | FE-012 到期 worker 扩展只读 Proxmox 出口并贯穿收口预算 | 在保留 ADR-0043/D-046 的网络属性、最小权限和 IT/主机防火墙证据前提下，FE-012 的 `revoke-worker` 与 API 共同加入独立 `proxmox-egress`；worker 从 root-only Secret/CA 受控入口读取 HTTPS PVE 配置，refresh deadline 贯穿到期收口。缺配置、TLS/认证/超时/离线、活动 tunnel、缺 witness 或清理失败继续阻断 READY；本机门禁和双轴复审通过，2026-09-10 真实公司 VM 只读预检确认接线、Secret/CA、专用出口、默认路由和容器内只读 PVE GET 通过，但自然到期/专属与共享池复用、错误 fail-closed 及 rollback 仍待公司验证。详见 ADR-0067、FE-012-15。 |
| D-099 | ACCEPTED / SCOPE_FROZEN / LOCAL_IMPLEMENTATION_COMPLETE / REVIEW_PASS / COMPANY_RUNTIME_PARTIAL / NO_PACKAGE / COMPANY_PENDING | 公司内网在内部 DNS、匹配证书 SAN 和可信 CA 具备前，浏览器外层入口采用显式 HTTP 基线，HTTPS 作为后续升级能力 | 浏览器工作机到公司主机 Nginx 的外层链路允许 HTTP，以解决当前 Codex 内置浏览器无法信任 IP HTTPS 的可操作性问题；这不是临时诊断开关。单一无路径精确 Origin、Cookie-only handoff、HttpOnly/SameSite/CSRF、同源路由、WebSocket、loopback HostPort、最小网络、Secret/票据边界和 API/Gateway 内部 HTTPS+CA 校验继续有效。HTTP Cookie 省略 Secure，HTTPS 模式恢复 Secure；模式、Origin、Cookie 和 Nginx 模板必须统一且不一致即 fail-closed。仅取代 D-041/D-045/D-057 及 ADR-0041/ADR-0047 中“当前浏览器入口必须 HTTPS”的子结论，详见 ADR-0068/P2-003L。 |
| D-100 | ACCEPTED / FE012-18B_COMPANY_PASS / REVIEW_PASS | `Download` 固定目录是一次性投递口，不能按普通共享目录验收 | 租约根目录承担普通 CRUD；固定 `Download` 只承担 Windows→浏览器的一次性投递，投递项不承诺持久化或可回读。backend 继续以租约受控组和 `0770` 预创建投递口；同源候选的正向、真实 RDPDR 方向拒绝、显式删除、清理和回滚/重部署均已通过，双轴复审无未关闭 finding，18D 可以按独立任务书启动。未采用历史延迟创建或 basename 特殊准入。详见 ADR-0069 与 FE-012-18B。 |
| D-101 | ACCEPTED / FE012-18D_COMPANY_PASS / RED_DISPROVED / REVIEW_PASS | API 容器替换以 post-health 和端到端双预算判定 Gateway 收敛 | 真实 force-recreate、8 秒和 51 秒停机对照使用同一活动 RDP 与 2 秒分层观察。三轮均在 API healthy 后约 7.3 秒形成连续 3 次端到端健康；期间 Java/Gateway fail-closed，恢复后 Java/Gateway/API 回到成功，RDP 存活且无需重启 Gateway。既定 RED 被证伪，因此不修改 Gateway 单次请求连接/DNS seam；双轴复审无 finding。旧 6.5 分钟长尾继续 PENDING。详见 FE-012-18D。 |
| D-102 | ACCEPTED / FE012-19_SCOPE_FROZEN / RELEASE_BLOCKING / PARTIALLY_SUPERSEDES_D-017_D-018_D-026 | 历史 r4 保持不可变，先批准 r5 回滚基线，再以 r5 为精确回滚目标发布 r6 | r4 已是公司失败且修复后失效的历史制品，不复用名称或目录。RB-BASELINE 与 CONTROLLED-RELEASE 是两个独立阶段，每个冻结只保留一个最终 ZIP；r5 只用于完整包、数据库兼容、原生加载和同包重部署验证，批准后成为 bootstrap rollback baseline，r6 必须实测 r6→r5→r6。因当前 Codex 已在公司 Windows 工作机且本机无 Docker，本决策只在 FE-012-19 范围内替代 D-017/D-018/D-026 的“个人机构建”位置：允许公司 Ubuntu 的隔离 builder 工作区离线构建，但验收目录仍只允许校验、load 和运行，禁止 pull/现场补依赖；两者不得共享源码可写目录或 Compose project。详见 FE-012-19。 |

| D-103 | ACCEPTED / WORKFLOW_ACTIVE / RELEASE_VALIDATION_PENDING | 公司开发采用源码归档迭代，正式冻结后组包 | 用户于 2026-09-09 确认：Windows Codex 管理提交，SSH 传入 commit 绑定源码，Ubuntu 隔离 builder 构建并部署候选；zcode 可按任务书在独立开发目录修改，回本机审核后集成。日常不生成正式 ZIP，Windows 无需 Docker；正式发布沿用 D-102 的 r5 回滚身份和 r6 冻结、八镜像、native-load、唯一 ZIP、同包验收及回滚门禁。执行细则见公司手册第 0 节。 |

## 待决策事项

### D-107：FE-013A本地复核收口并授权B本地开发（ACCEPTED，2026-09-11）

固定A实现`7a3e24fbd34002ffe50864c260da2118c1318ed2`已由独立报告完成增量复核，结论为`LOCAL_ACCEPTANCE=PASS_WITH_BASELINE_WARNINGS`，Spec/Standards无新增finding；既有mypy错误和全仓`TRANSFER_VOLUME_THRESHOLD`失败保留为基线，不改写为PASS。用户/项目经理批准FE-013B仅在独立worktree以该SHA为基线本地实现资源页与状态解释，并要求完成独立自动化、Spec/Standards及权限矩阵复核。该授权不包括公司MySQL、VM、浏览器、部署、现场验收、受限试用、19D/19E/19F、main、推送或正式ZIP；FE-013C继续受D-106及其启用前置条件约束。详见[FE-013A最终复核](../reports/FE-013A-最终复核-7a3e24f.md)和[FE-013任务书](../tasks/FE-013-日常运维可用性与资源目录.md)。

### D-106：FE-013文档集成并授权A切片本地开发（ACCEPTED，2026-09-11）

用户明确批准先整合固定设计与PM任务书，再在独立worktree按`A→B→C`开发。固定设计`602e35d217f3192117ce4567fafc4e722df298e9`必须与PM最新未提交任务书（含§5.1）原样纳入纯设计提交；FE-013A获本地实现授权，FE-013B待A提交和项目经理复核，FE-013C仍受`DESIGN_PASS_WITH_ACTIVATION_PREREQUISITES`约束。activation capability发行/验证/撤销、专用canary、全局排空窗口/超时、UNBOUND运行profile和`vm_name`语义落定前不授权C实现或启用。19D继续`PAUSED_NOT_WAIVED`，19E/19F未执行；本轮不改main、不推送、不做现场/VM/浏览器/数据库操作、不部署或组包。技术基线为`028678c0bbc3cb488d682b7b4c27a19820e7632f`，执行分支为`codex/fe013-dev-20260911`。

### D-105：受限试用准备与开发并行（ACCEPTED，2026-09-11）

用户批准暂停19D剩余验收，先准备少量人员、专用资源、有人值守的内部低风险试用。人员/资源/负责人/时间窗尚需确认，不自动开放权限。此决策不豁免19D原合同，不代签19E/19F；r6仅为试用候选。运行基线固定，独立分支开发，部署另排排空窗口；不推main、不生成正式ZIP。HTTP风险、安全负向缺口和用户暂停问题继续保留，详见[任务](../tasks/FE-012-受限试用与并行开发.md)。

### D-104：现有主机升级优先（ACCEPTED，2026-09-09）

用户批准取消同机第二个 Docker daemon 强制要求。D-103 日常源码迭代保留；替代 D-102/19C 中 clean daemon 作为当前发布前置的子要求，正式验证范围为现有主机升级，仍须实际 load、八镜像身份、同包验收和回滚。换服务器或对外分发时另立干净安装任务。权威步骤见 `docs/development/公司日常迭代规则.md`；旧打包器/sidecar 合同适配待完成，当前不宣称发布 PASS。


- Windows 工作空间的具体版本和授权方式。
- 物理机最终配置、存储冗余和备份方式。
- Ubuntu 24.04管理VM的公司补丁、备份和基线加固策略。
- 共享 VM 的清理/还原策略，或是否全面退回固定 VM。
- VPN/堡垒机共享凭据的密钥管理方案。
- Guacamole 会话事件同步采用轮询、扩展事件还是其他机制。

新决策应追加 ID，不直接改写历史结论；被替代的决策标为 `SUPERSEDED` 并注明替代 ID。
