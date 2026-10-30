# AUTH-DOMAIN-001：公司现有LDAP域账户登录

## 2026-10-30 最新：材料阶段关闭，CA与实际接入待完成

固定S13411b9的v0.15.0-rc.1八镜像/JAR/81静态材料已独立Spec/Standards PASS、mustfix=0，PM接受MATERIAL_READY/configured=false；[统一结果](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md)登记身份/首失败/精确收尾。构建与材料窗口结束，源与版本根均保持，不再重复full或制造新rc；以下原冻结记录保时点，不作仍需构建的指令。

查询身份/测试输入已填，当前尚未发送密码，真实TLS链仍待可信CA。用户可提供公司AD/LDAP CER/CRT/PEM公开链，JSON仅可选导出格式，不需私钥。提供公司内可读路径后PM按原技术范围接私有输入/严格链和名称→只读GUID/属性→正常配置/单次业务备份/27升级→开通域用户/实际登录及工作空间；此前实际部署/enable仍未执行，保持LOCAL和原功能意图。后续具体私有事实正常绑定，无需新用户逐步批准，不用本次凭证重标材料SOURCE。

## 2026-10-30 当前：已填账号，CA待核，先准备唯一候选

用户已回复“已填写”，公司私有输入字段齐备；查询用户名只作一次固定UPN规范化，不轮换格式/域或重试口令。凭据尚未发送：严格TLS已确认原别名与peer名称不匹配，现有五个DNS地址的域控链均不能由已知可信库验证；匿名公开AIA读取被拒绝，不改为明文密码bind或自动信任服务端返回的新CA。只读公开证书导出命令已准备，等待已信任域电脑/AD管理员的公开CA资料。

PM已核版本无冲突，分配[v0.15.0-rc.1](../releases/v0.15.0-rc.1.md)。原开发在固定源码S上连续完成一次正常Ubuntu native full、完整八镜像/JAR与标准静态版本根，目标MATERIAL_READY/configured=false。S在本次纯文档提交后由PM外置绑定；源码算法与2069已审字节不变，继承未变证据。允许同一现有daemon及批准离线缓存、独立builder Git树/输出、原生工具自有临时对象及正常精确清理；密码、CA及其他公司私有输入不进入builder，不运行真实目录、公司DB/API、迁移/重启/部署/启用或正式ZIP/Release。

构建/材料不依赖实际CA，先推进；实际接入、升级和LDAP启用仍受可信TLS、只读稳定身份、正常配置及业务活动/备份门禁控制。角色/Secret/配置和Linux真实归档必须按共同消费者绑定，不能移植原Windows资格清单、手改材料或放宽来源。原运行17/12、现有配置/数据/来源及ignored文件保护；完整before和after私有投影都留存，已知Mounts列表无序与其他字段分开比较，不等时不删before或恢复环境。既存PROJECTION_ATTRIBUTION_NOT_OBSERVED不倒签。

当前授权仍到任务完成，无人工短截止或新用户逐步批准。正常参数、路径及源码传输接续自主处理；真正身份/数据/未知效果冲突只停受影响部分并通知PM。原开发完成材料后交准确来源/Manifest/角色和实际回执，验证仅独立核受影响材料闭包；CA齐备后PM在同任务接真实目录与正常升级，不重做已接受HTTPS/剪贴板。

## 2026-10-29 当前：源码接收，实际目录接入待输入

累计实现`2069eb08899f3b66ef484d9f472deef3fabc4627`已独立Spec/Standards PASS，唯一宿主完整前检P1关闭，mustfix=0；本地main已fast-forward接收。实现、合成TLS/隔离MySQL及完整前检证据分层接受，真实AD、候选构建/部署和域用户功能验收尚未执行。详[源码接收与接入准备](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md)。

公司私有入口已准备，但尚未收到填写完成回复；查询身份、可信CA及测试主体齐备后，继续受控目录资格、一次完整候选和正常升级。LDAP默认关闭，本地维护管理员保留；恢复优先同版关闭LDAP。当前不分配产品候选，不以源码通过代签已部署或试用开放。

以下实施合同及准备记录保留原时点。实施冻结原件21795字节/SHA-256 `c8dbff68b5b3c7d2bc8a8447a24d018bfb57cf52b301e7bc012d16d516963688`已在PM本地证据保存；本次只增加接收记录，不改变其技术范围。

## 原实施授权及准备记录

2026-10-29，PM；DEV-FAST-20261012。状态：IMPLEMENTATION_AUTHORIZED / COMPANY_DIRECTORY_INPUT_PENDING。用户已要求在受限试用前实现此功能，并确认Windows AD、平台输入域账号密码、管理员逐个开通和公司现有LDAP服务。当前源基线`5685456b48573148df7ee5478423ceecd5265a56`，tree`d21e9cbc290c6b266e76d67444ce6efc092c97f4`；公司Business仍06b/v14、Controller7d。下节为当前冻结实施合同，授权源码实现、必要隔离验证和原子提交，不等待公司凭据填写；真实AD访问、正式构建和部署在相应门禁与输入齐备后由PM正常接续。

## 当前冻结实施合同（2026-10-29，替代下方历史草案）

### 责任、权威工作树与结果

原开发父负责本功能后端、前端及直接配置/离线构建接线，目标是可交审的完整实现；不是继续只做报告。复用已附加且干净的`C:/Users/admin/.codex/worktrees/fe013d-onboarding/remote-ops`，新分支`codex/auth-domain-login-20261029`从固定568建立；原ops-https分支/7d和ignored证据保持。主树只读，PM持有任务/架构决策，开发不擅改本合同，不再派生子智能体。按此合同持续实现、测试、修复、原子提交并交最终固定SHA双轴；不得因普通字段命名、路径绑定或缺少尚不影响隔离测试的公司参数再停止整任务。

允许修改：backend/app下直接认证、API、Settings、身份/会话模型及CLI/配置检查必要模块；新增Alembic迁移及直接backend测试；frontend登录、用户管理、API types/调用及直接测试；正式部署模板/Compose/API入口/宿主前检；tools/runtime_release的LDAP配置schema、角色/Secret映射与直接测试；native_build/离线后端安装接线、对应受支持PowerShell退路、backend依赖锁及artifact-input descriptor与直接测试。仅为本功能完整闭包，不顺带重构工作空间/文件协议/VM控制或新造通用执行器。VERSION、产品rc、全局项目台账和知识库由PM统一收口，开发不自行分配候选、merge/push或部署。

### 协议与目录边界

首版采用公司参考记录的389+StartTLS+SIMPLE/UPN，固定一个配置域后缀及服务端配置目标；不新增多域/NTLM/SASL/OIDC或仅改端口冒636支持。裸用户名补固定后缀，完整UPN仅接受该后缀；不自动尝试多种账号格式或其他后缀。用户名本地部分保留大小写，最终相同主体由目录稳定标识判定。空用户名/空密码在任何bind前拒绝；密码不strip、截断或Unicode归一化，UTF-8超过4096字节整体拒绝。LDAP host、后缀、BaseDN、CA和凭据均由私有输入/受控配置提供，不能将参考包真实值硬编码或进入Git。

先建立并严格验证StartTLS（CERT_REQUIRED、可信CA、目标hostname、TLS>=1.2），再发送任何查询或用户bind密码；升级失败不bind、不降级，不自动认证referral。每次验证独立连接、使用后可靠关闭；不缓存员工密码、不保留员工绑定连接作后台轮询。连接/接收默认各5秒，整体请求预算20秒，API进程目录工作并发上限4，等待队列有界。同步调用不得阻塞事件循环；响应超时不代表底层线程已取消，许可须保持到实际结束/关闭，超预算不再启动后续阶段。发送过凭据但响应不确定时拒发平台会话且不自动重发。

目录查询采用明确配置的只读查询身份，单对象最少属性、固定BaseDN和转义filter，无全员同步/任意filter/目录写操作。服务查询是管理员主动查找开通和状态复核的依赖，不是声称LDAP密码认证本身必须服务账号；缺该配置时本轮这些域能力失败关闭、本地入口保持，不能拿未验证bind_only偷偷降低稳定身份要求。用户未回复“已填写”前不读取凭据作真实LDAP请求；公司只读目标与能力验证在后续绑定。

### 管理员逐人开通、稳定身份与权限

管理员流程为查找单个域用户→显示最少身份→设平台显示名/角色→开通；默认OPERATOR，ADMIN只能由既有平台管理员显式授予，AD组不自动映射管理员。查找/创建均为管理员权限和既有CSRF；创建时重新按固定目录及objectGUID核身份、状态，不能只信前端姓名/UPN或旧lookup。未开通、平台禁用、身份不明的域用户即使口令正确也不能创建业务会话；不JIT建ACTIVE用户、不自动合并同名本地用户或邮箱。

沿用users内部UUID和user_identities；LDAP外部键为明确绑定的目录标识+规范化objectGUID。目录标识取并核当前AD目录稳定身份，由受控接入检查发现/绑定而非要求人类猜填；目录切换不得复用旧身份。GUID读取失败/多对象/主体不一致即停止该域能力，不能把UPN填成“稳定GUID”。改名/OU移动保持同UserID，删除重建同名因GUID不同拒继承旧权限。并发重复开通靠真实数据库唯一约束/事务保持唯一，明确冲突，不按先查后插赌并发。

用户管理列表能显示LOCAL/LDAP来源，通用显示名/角色/平台启停操作可用于LDAP；域账号没有local_credentials，不生成影子本地密码。重置密码/本地解锁等接口及按钮均明确LOCAL-only，不能修改AD密码/锁定；域用户停用撤销其LDAP平台会话，重新启用须管理员正常操作。保留现有LOCAL用户/ID/凭据/审计和其他身份流程。所有管理员启停/降级路径共用并发安全保护，既保持至少一个有效管理员，也保至少一个ACTIVE且有LOCAL身份/有效本地凭据的管理员；锁内重读后计数，SQLite通过不能代签MySQL竞态。

医院主数据仍由飞书提供；权限继承当前ADMIN/OPERATOR与启用环境过滤，不新增逐医院人员ACL。域密码不传播到RDP/VPN，Windows VM继续使用受控连接凭据。

### 登录、会话、限流与失败

保留现有随机服务端会话、token哈希、platform_session及浏览器HTTPS Cookie/CSRF合同，不引入JWT或改Guacamole handoff。登录明确选择LOCAL或LDAP，不能本地失败后拿同一密码自动试域。公开登录方式接口仅给启用/配置状态，不泄露目录地址、DN、CA或账号；本地入口始终保留。LDAP未配置/服务故障不阻塞本地认证或整体API健康；缺库/坏配置仍由构建/部署前检拒绝，运行期域能力失败关闭，不以不可达自动放行。

LOCAL会话与密码策略保持。LDAP会话绝对有效期沿既有上限且不滑动；增加每300秒目录身份/启用/账号有效期复核（配置范围30–900秒）。每个受保护请求先核平台状态，复核过期须以只读服务按GUID核目录身份/必需状态；真实禁用/删除/过期撤销该主体LDAP会话，读取失败/不可达返回固定503且不延长已知新鲜度，不影响LOCAL。缺必需状态不能默认allow。/me、业务API与连接/handoff等共同认证消费者必须接同一规则；logout始终能正常撤销自己会话。既有RDP会话不在本功能新增自动强断，仍遵守原租约/释放路径，不宣称域侧禁用会直接杀Windows会话。

已开通主体默认5次失败后平台登录限制15分钟，计数并发/进程重启不能绕过；另有可信请求来源速率限制及目录并发保护，不信任任意X-Forwarded-For。前端防重复提交，后端每次至多一次用户密码bind，不以多域/DNS/格式重试增加失败计数。实际域锁定阈值未知，不在公司反复错密验证。凭据/未开通/禁用/锁定对外通用401，传输/目录能力不可用503；审计只含必要用户ID/提供方/固定原因，不含密码、原DN、完整LDAP result或请求。LDAP49子码分类需先确认结果49再严格解析；0x701为账号过期，0x532为密码过期，0x773为必须改密。低层异常转成固定安全结果后再抛应用错误；from None或清单个属性不等于整个exception cause/context/traceback/locals已脱敏，必须用秘密哨兵测试完整可达图。

### 配置、出站、依赖及关闭兼容

LDAP默认关闭；disabled时旧修订/role facts无新字段、无目录CA/Secret仍可导入、计划、prepare/stage并保持LOCAL与其他角色。冻结字段语义：开关、单一host/port/UPN后缀/BaseDN/预期目录ID、查询用户名及密码文件、CA文件、连接/接收/总预算、新鲜度和登录限制。采用APP_LDAP_前缀及现有host-source到固定容器路径的SecretBinding模式；具体键名/文件target在实现中形成一张完整映射表，固定测试覆盖所有消费者，不再为普通命名停工求批。

API-only投影/Secret/CA只读挂载，目录密码按原始UTF-8从文件读取，不导出给所有worker/镜像env，不trim合法空白；私有JSON解析生成密码文件时不添加换行。test_password永不进入运行配置或镜像。CA可从现有公开证书受控复制为专用root-private源，复用现有读取安全规则，不放宽PVE CA特例。共同schema/生成/角色render/实际Compose/Secret源指纹/受影响服务识别/宿主前检必须闭合；禁止手改冻结role facts、移植错误Source或放宽generated/controlled字段。

复用API现有受控默认出站通道，只允许代码访问配置目录目标，拓扑/默认网关优先级保持，不接入RDP/operator/Feishu网络、不添加第二默认网关。仅API获得目录配置/凭据；不能据此声称现有网络已实现未观察的防火墙级AD隔离。真实DNS/CA/路由若需外部权限变更，报告准确边界，不修改域控/安全策略。

冻结依赖ldap3==2.9.1和pyasn1==0.6.5（官方wheel及hash见资格锁）；两者已在S06b准确API镜像Python3.12.14断网隔离资格通过，不重跑版本比较。新增hash锁和完整两包离线输入纳入正常native/backend artifact身份、复制/恢复；在已有候选后端安装阶段先安装固定闭包，再原项目no-deps wheel与既有来源/依赖/pip check。保持network none/no-index，不联网补包、不改运行基线或放宽verifier；受支持PowerShell退路接同合同。定点验新模块真实来自新镜像和依赖正确，不建通用包管理器。

### 迁移、恢复与验收

迁移仅新增LDAP身份显示/限流和会话复核所需字段/约束，不改或删除旧LOCAL凭据/业务行；迁移编号核实际head后分配。需要独立状态表时限身份管理所需并说明，不扩通用IAM。MySQL DDL部分成功须识别准确列/类型/约束后安全继续或明确停住，不把marker或IF-NOT-EXISTS当成功；升降级保护现有数据。公司升级前仅按变化备份一次业务MySQL并核兼容，不默认三库备份/恢复演练。

首选恢复是同版受控关闭LDAP、继续LOCAL，保数据和原功能；不承诺跨schema旧代码可直接回退。任何实际旧码切换前必须按正常平台路径排空并禁用/撤销LDAP身份会话，且验证旧schema门禁，不能留下会被旧认证代码接受的LDAP token、直接stamp或盲目downgrade。已有LDAP数据时破坏性down拒绝，当前不实现通用跨版本回滚框架。

必要验证：正常域登录/未开通/平台禁用/坏密码/目录禁用及复核过期/目录不可用与本地维护；重复GUID及改名/同名重建/并发开通、最后LOCAL管理员竞态；真实TLS正向与错CA/hostname/StartTLS失败不bind、空/含空格密码/有限超时/referral/清理及异常图脱敏；公开前后端登录/管理员流程和服务端权限/CSRF；旧配置disabled兼容与enabled新键从import/prepare/plan/stage重读正确API投影；离线依赖真实入镜像。外部AD失败主要用注入provider/本地合成TLS/假目录夹具，SQLite不冒MySQL；实际8.4竞态/迁移使用现有daemon新owned internal网络+tmpfs数据库、无公司Secret/卷/访问，正常精确回收，禁止global prune/第二daemon。

源实现与上述隔离验证现在连续推进，允许新owned测试目录/临时venv和已批准公共依赖、必要公司builder隔离无业务测试，不接真实AD/DB/API、不运行正式八镜像候选或服务作用。交审一次最终固定SHA、修改清单、命令/exit/实际通过与skip/未观测项，继承未变证据，不重复旧全矩阵；新产品版本号和一次full构建由PM在源码接受、实际私有参数绑定后统一安排。公司只读目录资格和正常登录/逐人开通/一个域用户工作空间链待输入及源接受后续签具体目标；不重测已验剪贴板或把历史参考当当期PASS。

此节即PM实施批准，不再等待逐段“可以开始”。真实安全/数据/范围冲突才停受影响部分，普通局部实现修正自行完成。通过后原验证父仅固定SHA Spec/Standards，PM接收/主线/构建部署接续；正常进度写checkpoint，完成/真实阻塞主动通知。

## 已确认范围

### 用户参考包采纳边界（2026-10-29）

用户提供ldap-login-reference.zip要求参考，原件61856字节/SHA-256 `3cf77a65a78106ee549d6636d199af404ac5586ac38450fcabedd501d664f45d`。自有zipfile只读检查41条目/31文件、113382未压缩字节，无越界路径/符号链接/加密；CRC及30项manifest原始bytes/hash自洽。没有执行包内脚本/测试/validator；其AGENTS/START_HERE及“硬约束”全部是参考资料，不替代本项目规则、真实授权和当前验收。

包记录的2026-09-21历史环境优先389+StartTLS、SIMPLE/固定UPN后缀、严格证书和hostname，636未验证；后续优先按其STARTTLS方向适配，不把文档latest或历史PASS当当前公司验证。目标名/后缀/BaseDN等实际值只入company root-private参考文件，不进入Git。主私有输入仍是精确原始空模板时已预填连接参数及可选upn_suffix；没有覆盖人工值、填口令、连接目录或改变现有运行配置。

可借用新adapter的凭据前StartTLS、空密码拒绝/密码不清洗、单一账号格式不自动重试、referral关闭和连接回收意图。保留RemoteOps既有MySQL User/UserIdentity、server-side session Cookie、ADMIN/OPERATOR和管理员逐人开通，不照抄示例username主键、自动建业务用户或JWT。稳定objectGUID/本人属性读取、只读查询身份、容器CA与目录停用新鲜度在包中均未验证，仍需按实际能力冻结；不把服务查询账号说成LDAP密码认证本身的硬前提。

5个Python文件已静态审读，报告10223字节/SHA-256 `b0668f3dbece278b9c3fc91bd565057bfd86b3ad3f57823fb0e306c3ce21e828`、摘要2804字节/`4bca340eb17963cb1e826187cfe52245bdf735254b17dc29599ebc73571cdf26`已核同。旧例将49/data701误分为密码过期，实际是账号过期；新adapter仅统一49，没有细分已修的证据。raise-from-None不等于异常上下文清除；诊断脚本有明文分支/敏感输出/清理不足，不能直接在公司运行；validator先执行包内测试后核manifest，不采用为本项目门禁。源代码实际TLS/hostname、总deadline/并发及失败连接回收需在适配后定点验证，不因包内Fake测试数量冒当前PASS。

- 接公司现有LDAP/AD目录，登录页支持域账号密码；本地维护管理员入口保留。
- 管理员在平台逐个查询并开通域用户；未开通不能登录，不自动导入公司全员或自动提权。
- 目录认证与平台角色/启用状态分开；继承当前ADMIN/OPERATOR和启用环境的可见性规则，不将现状描述成已实现逐医院人员ACL。
- 平台域身份不自动合并同名本地账号；历史角色、资源归属、审计及本地凭据保持。RDP仍使用原受控资源连接配置，平台域密码不转发给RDP/VPN。
- 用户密码仅用于本次目录校验，不持久化或回显。后台域用户管理不提供AD密码重置、解锁或目录写入。

## 历史设计准备草案（以上冻结合同优先）

优先复用现有加密目录入口，支持明确配置的LDAPS或先成功StartTLS再bind；真实地址/端口、Base DN、只读查询身份与可信CA取自公司私有配置。禁止明文密码bind、证书校验关闭、URI嵌凭据或自动追随未批准referral。当前执行Windows不是域成员，不能据该机器臆造公司目录参数；PM已向人类请求现有私有配置来源，尚无目录查询授权目标。

管理员先查单个域用户，开通时用已验证目录身份及稳定objectGUID绑定，服务端重新核身份/状态，不仅凭姓名/UPN自动合并；同名重建、改名/移动及重复开通的处理须在最终规格中固定。域用户按平台现有角色管理，保至少一个可用本地管理员。域账户停用/删除、目录不可达、密码错误/过期、会话复核时限和平台登录限流的完整行为，由PM根据现有公共认证入口冻结；不得静默继承24小时旧会话而宣称即时域停用，也不得顺带增加强断既有RDP语义。

用户管理页面、统一认证消费者、默认关闭配置、Secret/CA读取、API-only角色投影、Compose、宿主前检与离线依赖必须一起闭合。新增域字段在旧role facts中缺失的迁移需通过共用投影处理；不得手改冻结事实或在旧业务包开启占位LDAP开关冒实现。

## 已完成设计取证

PM已亲读当前认证/身份/会话与本地管理路径：LDAP仅enum/开关占位；管理列表和更新仅处理有local_credentials的用户；_current_user当前只核平台状态/24小时会话。配置/依赖消费者静态报告13615字节/SHA-256 `d904f0daf6afb12cb54a84cf42905742b6733e4f7c8512eb29f94c5a5fc8d94e`已核同，位于主树ignored evidence/auth-domain-001-design-20261029/REPORT.md；非实现/测试/现场PASS。

离线builder当前从固定基线用no-deps/no-index替换项目wheel，不会自动带入新LDAP库。API出站拓扑与LDAP许可、CA权限和传递依赖输入方式仍须集中裁定。默认方向是复用既有受控API出站，固定目录端点及严格TLS、API-only密钥，不增加第二默认网关或给其他角色目录凭据；最终需与实际网络合同核对，不能夸称已有防火墙级目录隔离。

## 当前允许的依赖资格准备

原开发父负责，源基线568只读、旧fix7d保持；不再派子智能体。允许在本机新owned ignored目录读取官方PyPI元数据/下载固定候选及必要传递wheel，记录版本/来源/原始bytes/hash/许可证，不全局安装。首选官方稳定ldap3 2.9.1，wheel SHA-256 `5869596fc4948797020d3f03b7939da938778a0f9e2009f7a072ccf92b8e8d70`；其兼容性不足时可仅比较官方2.10.2rc4并明确预发布属性，最终选择由PM按资格结果冻结。不得把latest文档2.10.2误认为PyPI已有同号稳定版。传递依赖同样固定官方版本和hash，不将直接pin冒完整锁。

允许只读查现有公司API镜像的Python/包元数据，原业务S/镜像必须先核身份；不打印全Env、Secret或任何公司凭据。确需目标Linux解释器资格时，可使用原已加载准确API镜像ID，在现有Docker daemon新建最多两个自有临时诊断容器：覆盖入口只运行资格Python、network none/pull never、只读输入wheel/合成脚本、无公司配置/Secret/卷/DB/API/AD访问，临时安装只在tmpfs。不得exec当前API进程、pull、联网补包、改基线或运行原应用入口。每个自有对象标记唯一任务归属并正常精确回收，未知归属/残留先查明，禁止全局prune。

资格只证明当前Python下真实import/metadata/pip check、SIMPLE客户端/严格TLS配置和有限timeout/referral关闭能构造；不连接真实LDAP、不使用实际密码，不把配置对象检查当真实TLS握手或AD验收。复用未变证据，不跑业务全矩阵/benchmark/构建候选。仅写本机ignored evidence/auth-domain-001-dependency-20261029/和公司自有资格目录；没有源码commit/合并/推送、浏览器或运行服务/权限变化授权。

## 后续集中实现与验证边界

协议/身份、管理/会话、配置/依赖入口和迁移/恢复合同冻结后，同一连续任务完成实现、受影响离线与真实MySQL验证、固定SHA增量双轴、一次新业务候选/正常升级及公司AD证据。新版本携带此前Controller修复；不为普通参数/证据补充反复分配rc或构建。

公司真实目录联通须绑定明确现有服务、可信CA、最小权限查询账户及允许测试用户，凭据仅留私有入口。不得修改域控策略/账号或用真实员工反复错密制造锁定；故障与锁定/身份重建测试优先隔离夹具。现场正常本地维护登录、一个未开通用户拒绝与开通后域登录/角色/会话、必要正常工作空间链按真实变化验证，RDP剪贴板旧通过可继承。新增schema的兼容/备份与回退须提前固定，禁止回滚旧代码后留可被旧认证逻辑误接收的LDAP会话。

完成/真实阻塞/需PM决定主动通知；正常进度写检查点，不持续轮询。当前没有部署、公司AD访问或实现完成声明。

## 原始技术参考

- [Microsoft：LDAPS与证书要求](https://learn.microsoft.com/en-us/troubleshoot/windows-server/active-directory/enable-ldap-over-ssl-3rd-certification-authority)
- [Microsoft：objectGUID稳定身份](https://learn.microsoft.com/en-us/windows/win32/ad/using-objectguid-to-bind-to-an-object)
- [ldap3：TLS配置](https://ldap3.readthedocs.io/en/latest/ssltls.html)
- [ldap3：连接与referral参数](https://ldap3.readthedocs.io/en/latest/connection.html)
- [PyPI官方发布与校验信息](https://pypi.org/project/ldap3/)
