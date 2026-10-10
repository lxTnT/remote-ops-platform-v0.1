# GOV-V2-01 工具与迁移实施设计

2026-10-10，PM。状态：R1设计冻结待增量审查。本文为本轮唯一实施设计；原设计工作稿及e56d310b冻结原件保留推导过程。R1集中补齐4dd86982审查D-01/D-02，规范V2的16项共识保持，不执行现场迁移。

## 1 基线和范围

源码基线 `7d3ed558724aa048abd53b9684ff469843e6d847`，现有运行SOURCE `1ff539a5d7bf2404860ec3a9ddf094932f763e8a`。规范SHA `cde8f5fa132fa0a219a95a62637168fb07da4f19e0f31936c2686725c0ce9cf2`。本设计修复部署材料与运维接口的分散问题，不夹带业务功能、schema迁移、组件复用或数据库恢复演练。

固定事实输入：运行结构报告d2a848cb07008f99b34b495a028b9af351963f98de65cebb47bc7464794be9da；差异等价补充abb24e68f6c4c993a957a3629c45c53767a19335c2347dd6652265a2884b8b53；源码消费者报告11784fc59344d777fc50dfcf3b38abdf55e3af7058f03c9a398732a8362f47f5；native事实e60974cef5dcf1186b048aeb2f88e51549d842613ee93424c30b9edc05d3b96f。原证据位于开发/验证ignored目录，真实配置只留VM。

当前12个运行对象来自4组配置，2个退出迁移job另有缺失历史来源，2个停态测试DB属于另一项目。测试项目不纳入业务栈。standard与actual三DB初始化env不同，但actual到7个客户端的库名/用户名映射全部一致；20组差异Secret源文件内容相等；Guac entrypoint代码三方相同但mode/inode不同。以上均为采样事实，不代迁移前重新核对，也不代数据库认证。

CHANGE_CLASS=RC-CRITICAL，原因是部署、配置和控制信任链变化。测试覆盖受影响入口完整正负路径；原业务矩阵继承。GOV-V2-02实施须基于本设计的独立接受结果，GOV-V2-04现场迁移须另绑定实际新候选/对象清单和窗口。

## 2 结构及模块接口

保留Git源码中的deploy/p2-003以及镜像内/usr/local/bin命名空间，改变运行输出布局。新增版本装配/配置/编排实现集中于 `tools/runtime_release/`；源码中的薄CLI调用它，交付时将同源实现作为受信脚本装入版本scripts目录。所有可执行依赖逐件进入静态清单和控制输入闭包，不从evidence/helper拼接产生运行脚本。

| 接口 | 明确输入 | 输出 | 副作用 |
| --- | --- | --- | --- |
| release prepare | 完整源码SHA、对应native成功结果、合法产品版本、新输出根、对应变更说明 | MATERIAL_READY版本目录/静态清单 | 只生成新目录；不load/up/迁移/业务请求 |
| config import / plan | 明确环境别名、actual结构快照或已登记配置revision、目标版本 | 私有初始配置草案或PLAN及完整语义diff | import只保存草案，plan只读；均不更新运行 |
| config apply / reconcile | 固定plan身份、基准revision/实际指纹、明确允许差异 | 新配置revision、版本.env/唯一Compose、受影响服务结果 | 仅授权字段和角色；检测外部改动，不静默覆盖 |
| deployment plan / apply / resume | 固定版本、环境、当前来源/服务集合、允许动作 | 可核对计划或一次部署journal/实际结果 | 按第6节串行执行，UNKNOWN不盲重放 |
| status / logs / pve enable-disable | 可信当前版本记录或明确版本参数、动作 | 脱敏状态/日志或原控制回执 | status/logs只读；PVE动作沿原控制协议 |

CLI拟提供 `remoteops release prepare`、`remoteops config import|plan|apply|reconcile`、`remoteops deploy plan|apply|resume`、`remoteops status|logs`、`remoteops pve status|enable|disable`。这些是待实现接口，不是本阶段执行命令。目标必须可显示为产品版本、source、实际根和项目；字段未知时拒绝运行变更。

统一宿主入口只负责定位和校验版本实现，不复制业务编排。首次安装/迁移才部署该入口；其安装来源和摘要登记，版本选择通过root-owned普通文件完成，不依赖current符号链接或操作者cwd。普通Compose状态/日志查看仍允许，变更入口不可转调旧全栈up/remove-orphans或带业务probe的validate来冒充轻量检查。

## 3 版本目录及材料合同

运行根 `/opt/remote-ops-platform/<产品版本>/`：.env、docker-compose.yml、VERSION.json、RELEASE-NOTES.md、MANIFEST-SHA256.txt、scripts/、extensions/、offline-images/；另包含当前H确需的Dockerfile.app/gateway、nginx模板及所有被调用的验证/入口材料。源码模板放templates/，不在运行目录内保留第二份可执行group配置。

VERSION.json为schema_version=2的静态记录，至少包含产品版本、layout=flat-v2、source_commit、native_run_id、native_input_digest、镜像Manifest摘要、JAR摘要、配置schema版本、要求的DB schema集合和静态材料角色列表。schema集合来自该提交迁移/服务合同，不手写未经核对的head。版本字段和native tag允许不同命名，但必须明确一一绑定。先核已有版本索引再分配实际版本号，不在本设计预占号码。

装配映射：native八TAR/四元数据→offline-images；native生产JAR→extensions/remote-ops-guacamole.jar及原格式sidecar；固定源码脚本/模板→根对应位置；按原格式产生SOURCE/provenance并绑定相同native结果。只接受完整阶段和来源校验成功的结果；UNKNOWN或缺失材料不接受。归档复制普通文件、LF和权限按真实消费者要求校验。

静态MANIFEST覆盖VERSION、变更说明、模板、Dockerfiles/nginx、全部脚本、JAR/sidecar、镜像元数据及归档；manifest自身除外。准确集合必须核无遗漏/未声明文件，允许的生成/私有目录显式排除。.env、运行docker-compose.yml及私有部署记录是CONFIGURED阶段的生成输入，单独按版本/环境revision记录，不伪称它们等于源码模板字节。

发布使用新独占stage、明确归属、逐件校验、同文件系统no-replace及fsync；目标已存在时仅检查同一journal是否允许接续，不覆盖。不能默认硬链接或从其它版本复用文件。完整目录就绪状态必须同时具备静态材料完整和本环境配置完成；MATERIAL_READY不表示可启动。离线包只封静态材料及配置示例，真实.env/Secret不进入包。

包根解析统一为一个受信layout模块：flat-v2以scripts父目录为R=P，验证静态VERSION与manifest/source；新代码的legacy消费者只在明确legacy格式及实际旧层级成立时使用R=P/deploy/p2-003。JAR validator、binder、rollback及package validators一起适配相对key/旧env路径/父目录约束。旧1ff材料不改写，跨布局回退不得通过放宽sibling检查自动成立。

## 4 配置模型和唯一权威

集中配置位于 `/etc/remote-ops/environments/<环境别名>/`，root-owned；普通私有文件0600、私有目录0700，不含Git工作区或用户可写父路径。保存不可变revision文件、current-config普通指针及角色Secret/外部依赖引用。真正密码等不导出到Git/日志，Secret内容相等检查只回布尔。

配置schema必须区分下列字段归属，拒绝未知键和跨归属写入：

| 归属 | 内容与权威 | 生成/变更规则 |
| --- | --- | --- |
| 环境参数 | 项目名、明确角色DB参数、端口/网络卷映射、角色环境值、Secret/CA/catalog和host-runtime引用 | 由受控配置revision管理，不从旧standard猜值 |
| 版本生成值 | source/image/JAR/路径/provenance/静态摘要 | 从固定版本材料派生，不能通过config adopt随意覆盖 |
| 受控能力 | 现有APP_PROXMOX_BACKGROUND_REFRESH_ENABLED | 配置源记录resolver=inherit_active；值的唯一权威仍为当前受审控制入口管理的.env键，不另存一份可写布尔 |
| 数据库控制状态 | PVE admission、owner/pending等，及文件传输kill-switch等独立控制 | 以各原DB协议为权威，不放进环境配置源，不因渲染或启动写入 |
| 观测状态 | 当前worker/CID、健康、最近集成结果 | 现场读取/回执；版本记录不能代替实际检查 |

集中配置是按字段归属解析的统一接口。生成下一版.env时，在运维锁保护下解析active版本的受控能力及其已确认来源；新安装无active时使用false。配置源只存继承规则，避免enable写成功后还必须向第二个布尔副本补写。普通enable/disable仍只按原协议改变其拥有的env/DB字段，下一版本显式继承。

runtime字段的正常变更以原控制完成记录与当前输入绑定认定；导入时记录初始已验证基准。无法证明归属的手改标CONFIG_DRIFT，不能因该字段被排除静态摘要就无条件信任。语义等价的effective configuration版本由环境revision、物料身份和当前受控能力观测共同标识。维护前的admission_before单独写部署journal，用于决定升级后是否恢复ON，不由.env=true推断。

config import从actual有效角色和挂载生成草案，绑定采样时点及源身份；不能直接将现行standard当运行真值。现有三DB和对应客户端字段保留实际匹配值，禁止借生成器修正数据库账号/名称或初始化数据。正常参数、引用和生成字段逐键建立到模板/消费者的映射，覆盖现有113键及所有实际运行引用，重复/无法表达字段拒绝。

20组已证等价Secret在迁移前再次核目标文件及其实际挂载读值的一致性，才能将同用途源归一到稳定受控引用。仅复制同用途内容，保留角色允许集合和容器target，沿现有可读性/安全权限要求检查；内容或有效权限冲突则停该映射，不扩大权限取绿。原H required/forbidden逻辑名称保持，不为统一路径任意rename。catalog等环境数据保持单独受控引用。

host Python以显式受信词法路径和依赖身份登记，由入口构造原最小PATH；不依赖操作者继承PATH。外部持久依赖迁到稳定位置前保留原件，核新源身份后再切引用。出网证据可按原bytes搬入受控证据位置，原NOT_RUN含义不变，不伪造网络通过。

### 4.1 受控能力漂移的有限处置 D-01

受控能力不支持普通config reconcile的adopt。检测到该键手改时，adopt返回CONTROL_FIELD_ADOPT_UNSUPPORTED，既不改文件/DB，也不创建新的owned基准；其他普通字段可另以不含该键的计划处理，但依赖该能力的运行变更须先解决漂移。用户想停用应走原pve disable，不能把手改.env=false等同于已停用。

提供owner专属的有限能力恢复操作，语义为“恢复已验证owned基准”，不接受调用者指定任意布尔值。基准必须绑定当前版本根、source、已提交配置revision和本角色能力；来源仅为已接受初始导入、成功配置应用、原控制完成记录或本恢复完成记录的root-only快照及关联信息。旧版本/旧revision、未完成记录、无法唯一证明的基准拒绝。能力值仍从实际.env解析，快照是变更来源证明，不是第二个可写配置值。

恢复计划绑定基准、当前.env完整bytes/metadata、非受控字段等价性、原输入闭包、实际admission和唯一worker身份。仅“一个合法布尔能力键发生差异、其他字段不变、文件身份安全”的场景适用；重复/非法键、无关字段漂移、未知owner/worker/DB或已有inflight不自动处理。高层/原锁按第6节取得，原root动作期间不并行写env。

恢复的final-state只允许preserve（保留本操作开始时实际admission）或明确授权的off。不能根据手改布尔推断启停意图。有限决策如下，B为已验证owned能力，D为手改后的当前能力：

| 现场条件与请求 | 允许动作 | 成功条件 |
| --- | --- | --- |
| 任意B/D差异，请求adopt | 明确拒绝普通受控字段adopt；如用户意图停用，单独执行原disable，再按后续restore-off规则整理能力漂移 | 不把拒绝写成已采纳，不将disable当作能力已修复 |
| B=true、D=false、DBtrue且worker已知，请求restore-preserve | 原disable确认DBfalse/排空后，原enable从false fence恢复能力true及实际ON；每个动作计划内最多一次 | 原enable成功/ENVtrue健康/DBtrue/无inflight，原完成记录形成新owned基准 |
| B=true、D=false、DBfalse，请求restore-preserve；或明确restore-off | 原disable确认false/排空及对应worker确停，然后执行下述有限快照恢复；不调用enable | env恢复true、DB仍false、worker保持停止，能力基准更新但业务保持OFF |
| B=false、D=true、DBfalse，请求restore-preserve；或明确restore-off | 原disable确认false/排空及worker确停，有限快照恢复到已验证false；不调用enable | env恢复false、DBfalse、worker停止 |
| B=false、D=true、DBtrue，请求restore-preserve | CONTROL_BASELINE_CONFLICT，变更前拒绝；不能一边恢复能力false一边保留ON | 可由明确restore-off任务沿原disable后恢复false，不暗自改变用户的preserve请求 |
| 关键身份/DB/drain未知，或有原gate | 停止新动作，保留journal、原gate和backup | 不手写DB、不重放控制、不产生owned成功记录 |

“有限快照恢复”是V2受控owner的窄接口：只有原false fence与排空/精确worker停止确证后，在原控制锁下用可信快照恢复能力键的已知值，检查其他所有bytes未变。使用新的本操作before备份/恢复记录、同目录独占stage、原子replace和file/dir fsync；不得改写或重用历史COMPLETE事务。不提供任意key/value setter，不执行worker重建或DB APPLY。它是新增受审恢复分支，不能谎称现行仅写true的helper已经支持。

两条ON/OFF路线都先记录动作意图和证据，再写阶段终态。原disable并未改变能力，不能据它给手改值登记owned基准。新owned快照/指针只在目标文件、目标OFF或ON结果与事务收尾已验证后登记；记录发布失败为FINALIZATION_PENDING，能力恢复/启停已完成事实保留，禁止重做。中断时先只读核本操作原件；无法证明写入/控制结果时维持UNKNOWN。恢复失败不能偷偷切换成adopt，也不能以普通config apply重置该键。

## 5 配置生成和应急差异

唯一运行Compose由版本模板和已确认配置revision生成，保留每个角色的environment、Secret source/target、命令/用户、端口、network和volume语义；保持PVE能力的标准变量表达以供原env控制生效。生成.env使用所有真实读取者都接受的确定语法，列0唯一键、无重复、LF、无隐式shell求值；逐键编码必须通过env解析及Compose实际渲染回读证明等价。不能只检查文本里存在同名变量。

受控config变更必须重新生成受影响.env/Compose，而非单改固化的group JSON。前后完整render按字段类型比较，秘密差异只标用途/是否变化。变更plan包含base revision、版本/source、输入身份、允许字段、预期render摘要、影响服务及需排空的任务；实际apply重新核对，陈旧plan或未授权变化拒绝。

应急手改遵循三方比较：已接受的生成基准、当前磁盘/运行事实、拟用配置revision。reconcile必须明确adopt或restore及字段清单；ordinary参数可在已有授权内纳入新revision，生成字段或运行控制字段转交其唯一拥有者处理，不直接覆盖。不能依据“配置文件被修改”自动改变数据库或PVE开关。

配置写入采用同一个有限journal：PREPARED→FILES_STAGED→QUIESCED→FILES_PUBLISHED→SERVICES_APPLIED→FEATURES_RESTORED→POINTER_PUBLISHED→COMMITTED。它复用部署已有的维护、原owner排空和恢复语义，不新增通用事务系统。配置revision先新建为不可变草案，双文件publish期间由锁/gate阻止其它变更。

PREPARED绑定base/target revision、active版本/source、原生成快照与当前实际指纹、影响角色、need_drain和必要维护；存在第4.1节能力漂移时先拒绝此普通apply，不能把repair混在文件生成中。对PVE worker或其控制/DB/凭据依赖的运行变更，need_drain必须包含PVE；在任何排空前用原协议取得并保存admission_before及其证据，不能以env=true替代。

FILES_STAGED可在中断服务前准备，但publish前必须QUIESCED。need_drain包含PVE时，无论之前ON还是OFF，原disable须确认DBfalse、排空和worker确停；其它任务按明确的既有活动/安全停止合同处理，未知的排空策略拒绝计划。need_drain为空时明确记NONE，不伪造排空证据。实际文件发布/角色更新仅在该前置完成后进行。

SERVICES_APPLIED不等配置成功。PVE原ON时，按原enable从false fence恢复ON并核env/worker/DB；原OFF时不调用enable，确认DB仍false。FEATURES_RESTORED记录实际结果和owner回执。完全不影响PVE的普通配置apply不调用PVE控制，也不为追随无关的新观测状态强行启停；完成条件限计划内受影响对象。普通apply不得借恢复原意图清除新出现的保护或time_block/circuit，原owner拒绝时记录未完成，不绕过。

文件发布前失败可精确清自己的stage。发布后只在身份、DBfalse/排空与相关服务停止边界均确证时恢复本操作before；部分服务变更、恢复功能失败或结果未知，保journal/现场，不自动回退或提前推进配置指针。resume先核实际结果，只有证据证明可以继续时才续下一步，不重放未知disable/enable/up。

### 5.1 配置revision与收口 D-02

current-config是该环境最后COMMITTED的静态配置revision唯一指针，包含revision及其不可变配置文件摘要。active-deployment只保存environment_ref和历史字段config_revision_at_selection（该版本选定时的目标快照）；这个历史字段以后不随config apply更新，不能被解释成当前配置revision。status与下一plan在无未完成操作时从environment_ref解析current-config，再核本版已应用配置记录及实际文件，不能因历史revision不同误判漂移。

存在未完成apply/deploy时，status分别显示last_committed_revision、journal target/applied revision和阶段，实际.env/Compose的事实单独展示；不得把它们拼成一个“当前配置已成功”。新的变更plan/apply拒绝未收尾操作，resume仅接受同一operation。目标配置可能已经运行而指针尚未提交，这一状态必须可观察，不能为了恢复两指针相同而重启服务。

FEATURES_RESTORED后写本操作配置效果回执，绑定目标版本/source、target revision、env/Compose身份、受影响角色与实际功能结果，再按比较base指针的新值发布current-config（临时文件、fsync、原子replace、父目录fsync），读回确认后进入POINTER_PUBLISHED。最后封存COMMITTED并清本高层占用；未验证的DB字段不能写成观测通过。

若current-config更新失败或结果未知，保持FINALIZATION_PENDING/UNKNOWN和journal，不宣称COMMITTED：读回等于目标且所有效果回执成立时只完成元数据收尾；仍为base且输入/实际效果仍符合本操作时只续指针发布；出现第三个revision或外部漂移拒绝覆盖。指针已成功而COMMITTED记录写失败，同样只补确证后的收尾，不重放运行副作用。

部署选择新版本时active-deployment的历史config_revision_at_selection可以先记录本部署target；它不替current-config提交。部署也复用本节指针发布/中断回读，功能恢复后才提交环境配置指针；两者暂时不同由同一未完成部署journal解释。无需每次config apply协调重写active-deployment，也不新增第二个“当前revision”权威。

## 6 运维锁和部署状态机

新增高层运维mutex串行化版本/配置操作，与原PVE全局控制锁分工明确。锁顺序固定为高层运维锁→原控制锁。V2变更入口必须遵守两者；新root入口可核验父操作的高层锁FD/父进程/可信journal后加入该操作，再独立取得原控制锁，不能信任一个环境变量就跳过锁。父层调用原root动作时不持有子层将重新取得的控制锁，避免同锁二次获取。实际文件发布/Compose服务变更步骤直接持原控制锁，和原控制命令串行。

高层journal不替换原inflight.json。它绑定环境、source、版本根、当前/目标身份、动作UUID、输入摘要、阶段、允许对象和before结果；任何未完成高层操作阻止新的V2变更。原gate存在、原DB提交UNKNOWN或输入身份漂移时保留原gate/backup，不由新journal清理或伪造成功。

首次跨布局迁移调用未改写的legacy root disable时，由高层持自己的运维锁、让legacy独占原控制锁，返回后重新取得原控制锁并核false/排空/对象身份。此短转换依赖本次独占维护窗口，禁止并行执行旧入口；不宣称旧脚本已实现V2高层锁协议。迁移后旧入口退出日常运行路径，归属和安全停用明确登记。

部署journal阶段：PREPARED→MAINTENANCE→OLD_DRAINED→SERVICES_SWITCHED→ACTIVE_SELECTED→FEATURES_RESTORED→CONFIG_COMMITTED→COMPLETE。阶段只在证据成立后前进。

- PREPARED：材料/配置已完整，绑定实际服务、网络、卷、受控依赖及允许diff；检查当前活动与原enabled意图。
- MAINTENANCE/OLD_DRAINED：站点维护，等待正常活动静止；若需切换PVE且原ON，调用原disable并确认排空。原OFF保持，不为迁移先开启。
- SERVICES_SWITCHED：按计划精确服务no-deps更新，初始化/迁移job仅当具体任务明确需要。不调用旧ubuntu-deploy的无差别up/remove-orphans。
- ACTIVE_SELECTED：新版本来源、schema、运行身份及健康成立后，原子更新root-owned active-deployment普通文件。它记录版本根、项目、source/物料、environment_ref、历史config_revision_at_selection和上一版本；当前环境配置按第5.1节解析，不把其中状态字段当DB控制证明。
- FEATURES_RESTORED：按journal的原意图通过原入口恢复ON/保持OFF，核实际结果；正常站点恢复和针对性业务验证完成。
- CONFIG_COMMITTED：沿第5.1节确认本次目标current-config指针及效果回执；相同revision时核身份而非重复发布。部署journal在该阶段前始终阻止新变更，失败只按有限收尾协议处理。
- COMPLETE：保存实际结果，释放运行窗口，停止追加观察。功能结果和文档状态分列。

任一外部动作结果未知都先保journal/真实状态，不再次调用成功或未知的enable、迁移、stop/up求绿。active指针发布不确定时读回确证，不能直接重启服务；新业务已运行但收尾未知应如实标明FINALIZATION_PENDING/UNKNOWN，不改成全部失败后全栈重做。

## 7 首次迁移的确定边界

GOV-V2-04使用GOV-V2-02的新源码完整候选，不把原1ff脚本搬平当新实现。新根静态材料绑定新SOURCE，Guac entrypoint来自相同受审源码，mode须符合实际调用/read-only需求；不依赖旧版本外的未登记代码。

迁移计划以actual完整集合为基线，将主项目12运行角色纳入唯一Compose及稳定项目名；两停测试DB保留独立归属。三业务DB使用已确认的原物理数据卷和实际匹配配置，迁移模式不得因缺卷或空数据卷继续初始化；须先证明该卷为既有目标并满足既有库身份/健康条件。网络物理ID/策略和数据卷身份保持。

为统一容器创建来源可能需重建DB/guacd容器，列为一次明确维护动作，不迁移/重建数据。数据库重建后若host预检连接定位取自容器网络地址，按指定服务/网络实际身份重新解析并生成受控连接输入；不能继承旧IP或猜地址。业务writer保持停止，DB/schema/认证检查成功后才启动应用，不改库或用户使错误配置通过。

已退出且配置/旧Secret绑定缺失的两个迁移job不参与启动，也不补造历史材料；只有归属/无运行引用及任务允许清理时才删除其容器。旧目录、host Python、Secret/catalog/证据原件在所有引用解除且保留要求满足前不删除。

旧1ff跨父目录回退不由当前rollback脚本自动承担。本阶段默认停止失败步骤并由PM选择正向修正；若具体迁移单要启用应用回退，必须绑定旧真实配置和持久依赖、schema兼容及对应受审适配器，不放宽旧sibling规则，不自动恢复数据库。

## 8 实施范围及不做事项

GOV-V2-02从固定main及本设计建独立分支。允许范围：新增版本/配置/运维模块和CLI；源码deploy/p2-003/scripts中路径解析、H/JAR/binder/rollback/root-control的必要适配；Compose模板/.env.example及静态装配映射；native仅为导出稳定来源接口所必需的小范围连接，不重写其build/UNKNOWN协议；对应目录/控制/配置/交付validator与直接相关测试和使用说明。

具体已有路径按consumers.json的32行/31文件表核定，实施前给净白名单；跨出该表的真实调用依赖须一次集中说明再调整，不擅自改业务代码。backend业务、数据库模型/迁移、provider、allocator、Frontend功能、Java业务、依赖升级和组件复用均不在本范围。GOV-V2-03工作区skill自动化另项，不混入运行工具。

不生成通用集群部署平台、多环境控制面或新的工作流服务。高层journal只用于本工具已定义动作的身份、阶段和接续。具体文件格式/错误码由实现保持本设计语义，不能自行改变成功定义、权限或恢复路线。

## 9 定向验收矩阵

| 组 | 必测行为 | 不代签的范围 |
| --- | --- | --- |
| 完整装配 | 同源native到flat目录、全部静态集合/LF/权限、缺/多文件、错误source/tag/JAR拒绝、已存在不覆盖、rename/fsync UNKNOWN | 不重native内部既有所有构建矩阵 |
| 真实路径消费者 | flat根H/JAR/binder/相关validator实际消费；明确legacy路径正反例；错误布局/清单key/父目录拒绝 | 不改写旧冻结fixture/历史PASS |
| 配置生成 | actual导入、113键和所有角色引用映射、7客户端DB匹配、Secret角色隔离、完整render等价、字面美元/引号/重复键/未知键、缺持久依赖 | 不把配置映射代实际认证 |
| 配置漂移与接续 | 普通字段adopt/restore、陈旧plan；受控adopt明确拒绝；手改false/DBtrue的restore-ON及restore-OFF、owned=false恢复与冲突拒绝、可信快照/非能力字节/身份漂移、记录发布失败只收尾；两文件发布中断 | 不提供任意布尔setter，不引入自动数据库恢复 |
| 能力和意图 | 首装false、继承active能力、DBfalse+envtrue合法；配置apply与部署各自ON排空后恢复ON、原OFF保持、无关配置无PVE动作；保护拒绝不强开、原gate阻止新动作 | 不把记录里的bool代实际控制 |
| revision收口 | active历史revision与current-config当前revision分列；效果已完成但指针仍base、指针已target但journal未完成、第三revision/外部漂移、恢复功能失败不commit；所有resume不重放外部动作 | 不用双指针相等代成功，不新增泛化事务层 |
| 锁与身份 | 高层/原锁固定顺序、父锁加入证明真实FD校验、竞争拒绝、不死锁、新helper闭包、旧入口转换窗口及异常后阻止并行变更 | 不扩大为所有历史并发矩阵 |
| 运维动作 | status/logs/plan无业务写或同步请求；apply只作用计划角色，不全栈remove-orphans；误目标/版本/source拒绝；主动业务动作显式 | 不强制每版执行全量Feishu/PVE验证 |
| 首次现场迁移 | 单权威Compose、12运行角色来源、原物理网卷/角色Secret、数据库和应用实际健康、原功能状态与最少真实业务结果 | 不代干净安装/医院试用/正式发布 |

先在本机及隔离Linux/数据库按真实接口做正常和必要故障路径，注入依赖仅隔离环境；通过后再一次实际迁移。每个结果注明真实环境、采样和字段边界。开发完成自测，独立固定SHA审查规格与工程标准，PM接收后绑定具体迁移单；不在规范阶段重建现有服务。

## 10 实施交接条件

本设计须先经独立设计审查，集中解决具体阻断。通过后PM签GOV-V2-02净路径/模块任务和验收矩阵；已确认设计选择不再逐步问用户。GOV-V2-03可在其独立合同就绪后并行。

设计阶段的事实已收齐，未实施任何新工具或现场变更。当前工作是设计冻结与审查，不把审核通过写成迁移完成。最终结果文档按V2自动检查加PM复核一次归档；执行合同和源码继续对应独立审查。
