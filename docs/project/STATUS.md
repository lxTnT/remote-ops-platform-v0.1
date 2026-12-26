# 项目状态

## 2026-12-26 v0.57.0 开发验证

[Windows 动态寻址与连接保护](../tasks/v0.57.0-PVE动态寻址与连接保护.md) 基于 `4d770fb8`，产品提交 `40f6c8ba`，13 项开发、本机回归、独立审查和指定实机只读寻址及 RDP 就绪检查完成。目标应用库 `20261226_0041`，Gateway 不迁库。API、Gateway、Guacamole 扩展、登记主机及电源服务需要成套切换，旧协议不能混用。独立环境 MySQL、真实换址、启停与桌面登录等验收待做。当前公司运行 `v0.56.1-rc.1`，部署须另行确认。

## 2026-12-26 v0.56.1 Windows 证书安装包

用户已实测试用包。[平台集成](../tasks/v0.56.1-Windows证书安装包.md)将下载入口统一为 Windows ZIP。[v0.56.1-rc.1](../releases/v0.56.1-rc.1.md)已部署到公司环境，入口、证书和数据库保持原样。已核对在用 HTTPS 链与 ZIP 内容；管理员页面实际下载和新员工首次安装待人工验收。

## 2026-12-26 v0.56.0-rc.1 已由下一版接续

长期 CA 和服务器证书已随 [v0.56.0-rc.1](../releases/v0.56.0-rc.1.md)上线，两者继续用于安装包版本。根 CA 私钥留在工作机的受控目录。原版本保留用于回退。

## 2026-12-25 v0.55.0-rc.1 公司部署完成

[部署记录](../releases/v0.55.0-rc.1.md)。运行源码 `25bee1b5`，原 IP 入口和证书沿用，12 条基础凭据密封并通过运行校验，历史验收入口关闭，10 个业务容器启用日志轮转。真实域登录、RDP 和文件传输待业务验收。等待中失效的资产登记原任务已解除占用，[通用修复](../tasks/DEF-024-资产登记等待失效收口.md)待开发。

## 2026-12-25 v0.54.0-rc.1 公司部署完成

任务分支已合入 `main`，GitHub 回读合并提交 `2fc13b5b`。仅同步源码和记录，保留原运行版本与验收边界。

[部署记录](../releases/v0.54.0-rc.1.md)。运行源码 `f49d3067`，IP、证书与跳转不变。证书服务已启用，发布权限关闭；管理员操作待实测。域名尚待申请，独立主机验证与域名切换另行登记。

## 2026-12-24 v0.53.0-rc.2 公司部署完成，待业务验收

任务分支已合入 `main`，GitHub 回读合并提交 `27d41d8a`。本次仅同步源码与记录。

[部署记录](../releases/v0.53.0-rc.2.md)。用户授权切换后，修复正式运行配置下动态 RDP 解析误拒绝，增量独立复核通过，运行源码 `dc56fab4`。应用库已升级 0040，Gateway 保留 0004。节点观测已生效，尚未核准策略或开启资产托管。真实 MySQL 并发、宿主机重启、Windows/RDP 和故障注入仍待验证。

## 2026-12-23 v0.52.0-rc.1 公司部署完成

应用与部署工具已合入 `main`，GitHub 回读合并提交 `5270d643`。本次源码同步未改变运行版本。

[部署记录](../releases/v0.52.0-rc.1.md)。运行源码 `fe8f3626`，独立部署控制器 `f5342fb0`。登记拒绝后关闭隧道、按资产更新连接配置已上线。现场只读检查通过，用户手动验收和独立环境验证待完成。

## 2026-12-23 v0.51.1-rc.1 已部署

[部署记录](../releases/v0.51.1-rc.1.md)。库存资产编辑与跨医院占用提示已上线。现场连接策略已统一，资产分配由管理员选择。实际页面保存和跨院共用场景待业务验收。

## 2026-12-23 v0.51.0-rc.2 已部署，待用户验收

已按本次授权恢复现版服务、修复启动目录并升级[十二项需求](BACKLOG.md)。[部署记录](../releases/v0.51.0-rc.2.md)。用户负责上线后的正常业务验收，独立环境异常回归及回退演练待资源。

## 2026-12-11 域账号直接认证已部署

公司运行 [v0.49.0-rc.1](../releases/v0.49.0-rc.1.md)。API 使用员工本人凭据认证。域会话最长 24 小时。切换前后 7 张用户、身份与授权关系表的内容核对一致。公司 AD 已验证短账号和完整登录名，线上仅做只读核对，员工实际网页登录待观察。

## 2026-12-08 租约分配资产历史已部署

公司运行 [v0.48.0-rc.1](../releases/v0.48.0-rc.1.md)。管理员会话列表与详情显示当时分配的资产名称和 VM 编号。实际候选 MySQL 验证了释放和换绑后两条租约各自保留分配结果。公司保留原有 25 条租约和授权记录，预置了 [v0.47.1-rc.2](../releases/v0.47.1-rc.2.md) 兼容回退制品。

## 2026-12-08 医院目录紧凑卡片已部署

公司运行 [v0.47.1-rc.1](../releases/v0.47.1-rc.1.md)。目录按有效内容宽度保持多列紧凑布局，候选四宽验收通过。线上前端与网关扩展同候选一致，原数据库、文件中转卷及授权记录已核对保留。

## 2026-12-07 目录与操作安全整改已部署

公司运行 [v0.47.0-rc.1](../releases/v0.47.0-rc.1.md)。医院目录、详情和全局租约提醒等新版前端已验收，线上资源、12 个运行服务及原数据库和授权记录已核对。

## 2026-12-07 前端优化与远程桌面交接已部署

公司运行 [v0.46.0-rc.2](../releases/v0.46.0-rc.2.md)。实际候选的 RDP 新标签、重连、桌面到期提醒及释放已在 VM112 隔离验收，线上前端和网关扩展回读一致。原数据库及授权记录保留。

## 2026-12-07 工作空间容量与预计释放时间已部署

公司运行 [v0.45.1-rc.1](../releases/v0.45.1-rc.1.md)。已确认 0 台的远程环境禁用申请入口，可见占用租约显示预计释放时间。隔离实际候选和公司线上资源回读通过，应用及 Gateway 数据库沿用原版本。

## 2026-12-04 命名授权规则已部署

公司运行 [v0.45.0-rc.1](../releases/v0.45.0-rc.1.md)。旧逐院授权已按对象和精确有效期归入命名规则，并完成迁移前后核对。

## 2026-12-04 编辑医院范围与授权交接已部署

[v0.44.0-rc.1](../releases/v0.44.0-rc.1.md) 交付医院范围差异编辑与授权对象交接。

## 授权有效期与撤销影响已部署

[v0.43.0-rc.1](../releases/v0.43.0-rc.1.md) 交付已有规则的有效期修改和撤销影响预览。操作日志记录原有效期和新有效期。

## 2026-12-02 医院授权办理与批量配置已部署

[v0.42.0-rc.2](../releases/v0.42.0-rc.2.md) 交付为一个人或组批量配置多家医院、新人入组预览及按医院独立查询授权规则。

## 2026-12-02 站内使用手册已部署

[v0.41.0-rc.2](../releases/v0.41.0-rc.2.md) 交付右上角按角色展示的使用手册，医院详情、我的会话、Windows 资产和等待授权页可直达相关指引。

## v0.40 会话排障与资产页面优化已部署

公司 [v0.40.0-rc.1](../releases/v0.40.0-rc.1.md) 交付看板首屏占用和释放异常、分类审计入口、会话历史详情及再次申请、Windows 资产详情和医院环境卡片改进。

## 2026-11-27 医院目录、登录与仪表盘已部署

公司 [v0.39.0-rc.1](../releases/v0.39.0-rc.1.md) 交付首屏医院目录和按角色展示的仪表盘。管理员可查看近 7 天或近 30 天的每日工作空间占用峰值，点选日期查看租约。公司入口、实际前端资源和线上统计读回已核对。

## 2026-11-27 Windows 资产磁盘快照已部署

公司 [v0.38.0-rc.3](../releases/v0.38.0-rc.3.md) 将全部 10 台已登记资产纳入正式快照范围，PVE 能力和登记授权均通过。8 台当时可操作，另 2 台历史库存保留待复核状态。已通过一台真实 Windows 桌面的标记恢复和两医院占用互斥验收。

## 2026-11-27 Windows 资产自动启停和复用修复已部署

公司部署了 [v0.37.0-rc.4](../releases/v0.37.0-rc.4.md)，电源执行器已启用。正式登记的测试资产通过租约释放、正常关机、单次申请冷启动、真实 RDP 键盘和双向文件目录验收。公司原有的一台误判资产已核实并恢复可申请。

同日扩大电源托管范围后，现有 10 台已登记 Windows 资产全部进入执行器名单。1 台满足专属条件，自动启停已生效；其余 9 台等待专属绑定。后续新增资产仍需核实 VM 身份和 RDP 绑定后加入执行器名单。

## 2026-11-27 公司域短账号登录已部署

公司部署了 [v0.36.1-rc.1](../releases/v0.36.1-rc.1.md)。短账号和跨后缀完整 UPN 的公司目录映射及既有身份已核实，协作、资源登记和 PVE 状态刷新已恢复。

## 2026-11-26 平台设置与同步控制已部署

公司部署了 [v0.36.0-rc.1](../releases/v0.36.0-rc.1.md)。业务库备份和 0032 迁移完成，Gateway 沿用 0004。12 个服务正常，线上设置读回、浏览器入口证书、定时同步及管理接口权限均已核对。

## 2026-11-26 用户、用户组和医院授权管理已部署

公司部署了 [v0.35.0-rc.1](../releases/v0.35.0-rc.1.md)。入口、12 个服务及授权查询通过复核。使用隔离数据完成域账号首登、一次入组继承及叠加撤销验证，现场以只读方式核对 4 个运维账号的有效范围。数据库头与中转卷保留。

## 2026-11-26 医院目录与管理员配置直达已部署

公司部署了 [v0.34.0-rc.1](../releases/v0.34.0-rc.1.md)。HTTPS、12 个运行服务及线上目录分页已核对。隔离浏览器完成从第 5 页进入选定医院配置并返回的验收。VM112 的独立前端升级与回退试验已通过并回收。

## 2026-11-26 文件传输审计导出已部署

公司部署了 [v0.33.0-rc.1](../releases/v0.33.0-rc.1.md)。管理员可按已应用的筛选导出文件传输审计 CSV。隔离环境核对跨页下载和操作留痕，公司环境核对 HTTPS、12 个服务、线上资源和导出接口的未登录拦截。应用库、Gateway 库与文件中转卷沿用原配置。

## 2026-11-26 v0.32.0-rc.1 界面控件与工作流程样式已部署

公司部署了 [v0.32.0-rc.1](../releases/v0.32.0-rc.1.md)。公司 HTTPS、12 个服务和新前端资源通过核对，数据库版本、容器和文件中转卷保留。现网已只读验证医院筛选与可申请状态，同版合成浏览器已完成工作空间申请和新标签页交接。

## 2026-11-26 v0.31.0-rc.1：域账号自助准入已启用

公司运行 [v0.31.0-rc.1](../releases/v0.31.0-rc.1.md)。应用库为 `20261126_0031`，Gateway 保留 `0004_fe010_collaboration`。自助准入仅在 API 启用，医院授权由原有四角色同步执行。HTTPS、12 个服务、LDAP 实际目录及数据卷保留均通过复核。公司真人首登、等待授权和授权后访问待现场验收。

## 2026-11-26 v0.30.0-rc.3：医院访问授权已启用

公司运行 [v0.30.0-rc.3](../releases/v0.30.0-rc.3.md)，业务源码 `1fd7a4497db9f814e4b22d5a57ffb735c43f2654`。业务库迁移到 `20261125_0030`，Gateway 保留 `0004_fe010_collaboration`。已导入并逐位核对 4 名运维、1 家医院的既有授权。HTTPS、12 个服务及四角色授权校验通过。

[域账号自助准入](../tasks/AUTH-DOMAIN-003-域账号自助准入.md)已调整为现有 LDAP 搜索范围内自助开通，并通过隔离 MySQL 8.4.11 验收和真人首登。已核对一条成功开通审计和零默认医院授权，隔离资源已回收。

## 2026-11-25 上线前：医院访问授权完成隔离验收

公司当前运行 v0.29.0-rc.1，HTTPS、12 个服务及登录能力通过只读核对。医院授权用同一构建生成两个独立物料目录。[v0.30.0-rc.2](../releases/v0.30.0-rc.2.md)用于迁移和配置，[v0.30.0-rc.3](../releases/v0.30.0-rc.3.md)用于启用。真实 MySQL、Gateway 回执固定顺序和普通及协作 RDP 已验证，等待正式切换。

## 2026-11-25 当前：默认域账号登录已部署

公司运行 v0.29.0-rc.1，源码 `f3bbfd64d38f57825da2c8666d4cbdccd96387bb`。域登录默认与本地入口、同名身份区分、错密及域服务故障路径通过隔离验收。公司 HTTPS、实际登录页前端资源、认证配置和 12 个服务通过核对。详见[版本说明](../releases/v0.29.0-rc.1.md)。以下为历史。

## 2026-11-25 当前：常用医院已部署

公司运行 v0.28.0-rc.1，源码 `e1148a26f471a13f48307ac9a8af7c99e8e3b1a0`。常用医院筛选、跨页收藏、刷新重登与换账号验证通过。公司 HTTPS、12 个服务和目录查询通过复核，数据库容器和文件中转卷保留。详见[版本说明](../releases/v0.28.0-rc.1.md)。以下为历史。

## 2026-11-25 当前：后台任务审计已部署

公司运行 v0.27.0-rc.1，源码 `b851b736ec6417015c77904d116eb2de160f6b0c`。三类任务记录、结果与时间筛选、健康页跳转及普通运维权限通过隔离验收。公司 HTTPS、12 个服务和任务审计接口通过检查，数据库和文件中转卷已核对保留。详见[版本说明](../releases/v0.27.0-rc.1.md)。以下为历史。

## 2026-11-25 当前：跨租约文件中转审计已部署

公司当前运行 v0.26.0-rc.1，源码 `cc52f86f0cbe44c13763061c0e10a72b06e17b68`。跨租约筛选、分页、精确追查及权限通过隔离验收，公司 HTTPS 和 12 个服务检查通过。见[版本说明](../releases/v0.26.0-rc.1.md)。以下为历史。

## 2026-11-25 当前：运维快捷体验已部署

公司当前运行 v0.25.0-rc.1，源码 `7b644901aa3292b12e0b0b94405f5bdd98edaeae`。协作邀请提醒、申请说明和历史回退通过隔离验收，公司 HTTPS 与 12 个服务检查通过。见[版本说明](../releases/v0.25.0-rc.1.md)。以下为历史。

## 2026-11-24 当前：系统健康总览已部署

公司当前运行 v0.24.0-rc.1，源码 `57f36e07d9442cb23002e97b71abeb155c8af5a8`。管理员只读总览的四类状态与精确跳转通过隔离验收，公司 HTTPS、12 个服务及四类读回通过。见[版本说明](../releases/v0.24.0-rc.1.md)。以下为历史。

## 2026-11-24 当前：资产检索与医院配置直达已部署

公司当前运行 v0.23.0-rc.1，源码 `15c7ab217648b0ab2bf883d4a7afc82eb8ad6078`。隔离浏览器验收和公司 HTTPS、12 个服务、10 条资产的只读核对通过。见[版本说明](../releases/v0.23.0-rc.1.md)。以下为历史。

## 2026-11-24 当前：分类审计与租约详情已部署

公司当前运行 v0.22.0-rc.1，源码 `5af37c2d294ec93b6ff8e3c8bb210fdaf7cf6b12`。分类日志、按租约聚合事件和权限已通过隔离验收，公司入口及服务检查通过。旧审计清理与查验结果见[任务记录](../tasks/FE-015-分类审计与租约详情.md)，部署与验证见[版本说明](../releases/v0.22.0-rc.1.md)。以下为历史。

## 2026-11-24 当前：Windows 资产统一登记已部署

公司环境运行 v0.21.1-rc.1，源码 `74bb3991a8012bc9cc683213b77cf5ec96a503b0`。Windows 资产库通过一个入口定位现有资产、沿用获准连接或引导填写新连接。隔离浏览器验收及公司 HTTPS 检查通过，读回 10 条现有资产记录。详细范围与回执见[部署验收](../releases/v0.21.1-rc.1.md)。以下为历史。

## 2026-11-02 当前：LDAP按用户要求暂停

用户说明Ubuntu VM尚无公司LDAP访问权限，AUTH-DOMAIN-001进入USER_PAUSED_PENDING_DIRECTORY_ACCESS_PERMISSION。后续连接、CA验证、凭据使用及升级启用均停止，CA文件暂不要求继续准备；[当前任务](../tasks/AUTH-DOMAIN-001-公司LDAP域账户登录-20261029.md)顶部覆盖旧接续指令。此前技术可达观察不能代正式授权，本次不再探测确认网络。

源码及v0.15/S13411b9已接受静态材料保留，LDAP未上线；最近确认运行仍v0.14/LDAP关闭，本次只记录暂停、不访问VM/AD或改运行。平台继续使用既有本地账号；本地账号试用可按原范围准备，未自动新增权限或扩大开放。用户明确恢复且访问权限具备后再核目标/CA/输入，补实际域验收，旧通过与缺口分层保留。以下为历史。

## 2026-10-30 当前：LDAP候选材料已接收，等待实际CA链

v0.15.0-rc.1/S13411b9正常八镜像/JAR和标准静态根独立Spec/Standards PASS、mustfix=0，MATERIAL_READY/configured=false；源码2069结论继承。Node/cache环境纠正后最终full110.964秒、prepare47.446秒，原FAILED保留，不新增rc或工具框架；详[当前统一接收](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md)。

账号输入已填，实际签发链仍缺，严格TLS未通过前没有发送密码。等待公司CA公开证书链（CER/CRT/PEM或域电脑导出JSON），再正常目录资格和升级/启用/登录验收；目前仍Business06b/v0.14、Controller7d，LDAP关闭，不能自测域登录。原17/12、9记录和440ignored等保护已接收，旧归因缺口保留；以下为历史。

## 2026-10-29 当前：LDAP源码已接收，实际目录接入待配置

用户将公司现有LDAP域账户登录列为试用前优先项，采用平台输入域账号密码、管理员逐人开通。累计2069eb0已独立Spec/Standards PASS，唯一完整宿主前检P1关闭，mustfix=0；本地main已fast-forward，详[源码接收与剩余项](../reports/AUTH-DOMAIN-001-源码接收与接入准备-20261029.md)。

LDAP默认关闭，LOCAL维护入口保留；编码及隔离TLS/MySQL/前端/离线安装结果不代真实AD。私有查询身份/CA/测试用户尚待填写确认，之后一次候选和正常升级/实际登录开通及工作空间验证。最近接收运行仍Business06b/v14、Controller7d，本轮无部署；清理投影归因缺口保持NOT_OBSERVED，不改标原环境全同。试用尚未扩大，以下为历史。

## 2026-10-28 当前：HTTPS/RDP剪贴板人工功能验收及正常收尾接收

人类已在VM112确认无证书警告、双向中文/换行复制正常、远端改B后回粘首行匹配、重连成功。后台独立证实1 lease已释放、2 session均断开、连接/断开各2事件提交及2 revoke成功，18审计保留；8项活动0。本轮测试环境正常DISABLED、实例MAINTENANCE并保留。详[最终功能及分层证据](../reports/OPS-HTTPS-001-HTTPS与PVE恢复分层接收-20261026.md)。

严格API HTTPS健康、PVE enabled/admission ON及Nginx/onboarding保持，Business06b/v14、Controller7d及原178f/2dc不变。用户所需HTTPS可信访问与双向文本恢复已人工确认；自动JS/Cookie/WS101诊断未直接观测，不计自动全项或正式发布通过。下一步按人员/医院/资源范围准备受限试用，未广泛开放；旧暂停项/发布门禁保持。以下为历史。

## 2026-10-26 当前：HTTPS、正常API与PVE恢复接收，浏览器/RDP待桌面

OPS-HTTPS-001服务器入口已激活，严格批准CA/hostname的health与SPA200、HTTP308精确跳转通过；正常ADMIN/OP身份/权限、Secure Cookie、CSRF及退出通过。原178f配置COMMITTED、D10/catalog10一致，原2dc正常PASS/COMPLETE，PVE env/DB/admission ON、worker健康。当前环境/实例0，WAITING/NO_ELIGIBLE_TARGET为正常空目标报告，不代签VM刷新。详[分层接收](../reports/OPS-HTTPS-001-HTTPS与PVE恢复分层接收-20261026.md)。

Business06b/v0.14.0-rc.1及八镜像/JAR/schema保持，独立Controller7d已审查并实际执行，owner源码同步7d；纯凭证提交不反标SOURCE。初始化遗漏的原8连接未绑定声明已通过正常producer补齐，目录/凭据/NLA保留。当前仅真实浏览器安全上下文/Clipboard/WebSocket及RDP双向文本/重连/释放PENDING，待公司交互桌面解锁；没有新测试资源。整任务未完成、未开放试用，不重做已完成配置或停PVE。以下为历史时点。

## 2026-10-23 当前：试用前数据初始化完成，资源待按需建立

OPS-DATA-001已PM接收：14环境/10实例及关联测试行共631删除，16表清零，按用户要求无历史备份。账号、医院主数据、资源池配置和原audit保留；正常ADMIN/OP认证、空列表及403、两VM重新可登记通过。原PVE ON与17/12服务恢复，空资源eligible0/stale0正常。详[初始化结果](../reports/OPS-DATA-001-试用前测试业务数据初始化结果-20261023.md)。

运行仍v0.14.0-rc.1/Business06b35a5、Controller85300。原生控制入口替换1个PVE worker、其余身份及角色配置保持，不称所有CID未变。当前试用为PREPARING_RESOURCES_EMPTY；下一步按需求新建环境、登记首批资源并确认人员/负责人后开放。旧C3验收和19D暂停/19E/19F等边界不改；下方B10与旧数据保持为初始化前历史时点。

## 2026-10-22 当前：两批容量清理完成

OPS-DISK-001第二批已接收，43批准文件实际删除43、跳过0，释放分配块16.705GiB；最终可用56.987GiB、df70%，全轮普通可用净增32.199GiB。两批大物料共104文件。17容器/12运行与固定配置/来源、安装原件保护保持，无重启或部署。详[容量治理结果](../reports/OPS-DISK-001-开发主机容量治理结果-20261022.md)。

C3验收与v0.14.0-rc.1/Business06b35a5、Controller85300运行保持；原P2边界及未验收项不变。本轮停止容量扩查和清理；剩余旧安装镜像仅审查池，未批准新增删除。以下为此前时点。

## 2026-10-22 当前：C3完成，根盘清理完成

OPS-DISK-001已PM接收：61个旧镜像TAR/ZIP按准确清单退役，大件释放13.666GiB；全轮可用空间24.789→40.321GiB，df87%→79%。17容器/12运行及配置/挂载/来源保护保持，无重启、部署或业务变更。见[容量结果](../reports/OPS-DISK-001-开发主机容量治理结果-20261022.md)和[任务](../tasks/OPS-DISK-001-开发主机容量治理-20261022.md)。

C3公司开发验收继续有效，运行v0.14.0-rc.1/Business06b35a5，Controller85300。下一业务方向仅候选设计，尚未开始新功能；通用冷首启、默认DATA选择与T2仍按原P2边界。当前容量无立即扩盘要求，未设置自动清理或监控。以下为此前状态记录。

## 2026-10-22 当前：C3运行与功能恢复完成

公司已实际运行v0.14.0-rc.1/BusinessS06b35a5，Controller85300独立接受并完成原操作恢复；12角色健康，登记/onboarding/公司测试证书例外/PVE原意图true，PVE自然刷新eligible8/stale0，四DATA/B10/旧历史保持。实际升级窗口关闭，最终39文件已独立接受，无未解决缺证项；Git/知识库按本次凭证归档，详[本次公司接收](../reports/FE-013-C3-公司开发验收接收-20261022.md)。

同S隔离111→112真实网页换绑、两次RDP/NLA、RECORDED历史及正常收尾已独立接受。生产C3空D-B/角色权限和旧历史UNKNOWN如实接收，本窗无生产换绑或新RDP；旧快照缺失不回填。当前配置c3-functions-restored-75360c6d；两测试实例MAINT/环境DISABLED，活动/预留/pending0。T2不采用/full、R-045及FE-012旧暂停/正式发布边界保持；以下为历史快照。

## 2026-10-21 当前：C3源码接受，full候选准备

累计0aa92b1源码已合主线，独立37e4fa2b增量Spec/Standards PASS、两P2闭合，与原7ba94aa8其余范围合并接收，mustfix0。140/31原件核同；真实MySQL及未变算法证据继承，mypy原10诊断不冒PASS。详[源码接收](../reports/FE-013-C3-源码接收与候选准备-20261021.md)。

[v0.14.0-rc.1](../releases/v0.14.0-rc.1.md)进入一次正常full及完整材料/配置准备，当前无业务维护。只读准备显示catalog/B/D=10/10/2、新D-B0，可信新Windows/地址待用户；正向验收不豁免，不阻断源码/构建准备。公司仍Business5a9/rc.3，T2不采用/full及R-045保持，以下为历史。

## 2026-10-21 当前：C3设计接受，开始实现

C3固定设计73fcdb54经独立aea7d1be报告Spec/Standards PASS、mustfix0，PM已核同，进入一个连续实现任务。首版保持归属，仅旧/新都在当前D的不同VM/CID安全换绑和准确/未知历史；不改catalog/重载或新建验证框架，连接沿正常租约。详[设计接收](../reports/FE-013-C3-最小设计接收-20261021.md)及[当前任务](../tasks/FE-013-C3-已有资源维护准备-20261021.md)。

当前只授权独立源码/测试和own隔离Linux/MySQL，未构建/部署C3或改公司配置；固定源码接受后同任务正常full候选/升级/定向业务验收。公司仍Business5a9/rc.3，T2不采用/full保持和R-045不变。下方准备/待审为历史。

## 2026-10-21 当前：T2实测不采用，转C3准备

T2 auto真实native192.536597487秒，对照同代码shadow113.475665685秒，慢69.67%；D全部45份及独立eaa8a001报告已接收，无缺证项，**性能目标NOT_MET，保full默认，本批不部署rc.4、不追加优化或benchmark**。A标准源码/包装闭包已完成主线整合；rc.4材料/配置仅候选，完整deployplan未发，原不可变目录及证据保留。详[最终实测裁定](../reports/TOOL-BUILD-002-auto实测与采用裁定-20261021.md)。

公司仍是已验收Business5a9/v0.13.0-rc.3，本批未改变业务运行。下一步为[C3已有资源维护只读准备](../tasks/FE-013-C3-已有资源维护准备-20261021.md)，开发核后端保护、PM定模型/页面与最小范围；未启动C3实现、迁移或公司写入。重复校验去重仅P2候选，R-045及旧暂停/正式发布边界保持。以下为历史快照。

## 2026-10-21 当前：S1资格独立接受，唯一auto候选待执行

真实shadow S1/run6007一次COMPLETE/cleanup COMPLETE、QUALIFIED_FOR_AUTO，113.475665685秒为同修正代码基线。PM与独立66fa488c报告核同24文件、outer b9a6dd83/privatejournal、三共享reader/JAR182测试/原17与6保护/owned收尾；旧S0失败资格和全部原件保持。详[资格接收](../reports/TOOL-BUILD-002-S1真实资格接收与auto准备-20261021.md)。

内部版本[v0.13.0-rc.4](../releases/v0.13.0-rc.4.md)已核无冲突，下一源仅非执行文档child，代码/组件输入与S1不变。auto、实际收益、完整候选和公司维护截至本记录均未执行，默认full未切；执行值由PM外置freeze绑定，非新增技术合同。公司原业务验收和R-045保持，以下为历史。

## 2026-10-21 当前：真实OCI修正接受，匹配新源资格

原S0一次native COMPLETE117.14秒、cleanup COMPLETE，但资格因新T2 reader误拒runtime+attestation图而BLOCKED。PM已核原26和修正9封存；固定919共享reader/发布接线经a884bb23独立Spec/Standards PASS、mustfix0并入主线，真实三archive及retag副本三reader对照通过，旧成功/失败均保持。见[接收记录](../reports/TOOL-BUILD-002-真实shadow与OCI修正接收-20261021.md)。

当前按[任务C1](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)冻结匹配919的新源做一次shadow/no reference资格，不重放原S0、不auto或业务部署、不增加产品rc。新source输入绑定完成后直接执行，无用户补充；实际提速须以后续同修正代码shadow/auto总wall证明。公司业务未由本批改变，以下为先前快照。

## 2026-10-21 当前：T2累计源码接受，开始真实shadow资格

累计b637源码两P2经715e0120报告Spec/Standards接受、mustfix0，与原931313da其它已查范围合并接收，已无冲突合主线。原149、首失败、106/81和FE-013D公司验收继承，不重整轮。

[同一任务C](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)当前只开放一次现有daemon/离线缓存的完整真实shadow资格，采集实际Maven/npm/save、wall time及原投影/清理。资格不是产品候选，不分配rc、不为构建停用/排空业务；结果接收后PM立即绑定非执行文档child的唯一auto来源再连续落地。实际收益/部署尚未执行，公司运行未由本批改变，以下为先前快照。

## 2026-10-21 TOOL-BUILD-002：A主线整合完成，B实现中

标准confirm原3fd源码已保原提交集成，A装配闭包固定2ed550e0独立Spec/Standards PASS、mustfix0（报告3849d79f），已fast-forward主线。新/旧精确材料集合、实际受控module加载及receiver接线接受；原完整ControllerSource导出ABI保持，不将flat lazy import外推为flat直接成功confirm。原106/81继承，本批未切换公司运行。

T2设计16044bytes/daa4e03b已独立增量Spec/Standards PASS、2项P2闭合（报告6d226e08），开发已在同一树/分支base2ed连续实施。首版仅frontend/JAR及合格官方TAR复用，api/gateway保持BUILT；允许定向本机/隔离Linux验证，最终native/产品候选和公司部署待固定源码接收后同任务绑定。详[当前任务](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)和[冻结设计](../design/TOOL-BUILD-002-T2最小复用方案-20261021.md)。FE-013D公司验收保持完成，以下为先前快照。

## 2026-10-21 最终：FE-013D公司开发验收接受

本批部署启用、网页唯一维护登记、真实WAIT/同job接续、正常OPERATOR Windows/NLA及安全收尾均已接受，详[最终接收](../reports/FE-013D-rc3公司开发验收接收-20261021.md)。Business5a9/rc.3与独立Control3fd分列；原64/65与新29文件已由PM核同。实际10实例/10连接/2声明，旧九和四DATA保持，12服务/PVE ON；目标侧纠正密码后原平台配置一次新连接成功，未新CREDENTIAL_UPDATE/登记/构建。

最后111 MAINTENANCE、原环境DISABLED、活动0/fence IDLE-gen1、窗口释放。标准confirm尚未合main，下一正常源码批次优先整合；R-045/统一测试证书例外及正式发布边界保持。此更新只记录原冻结来源验收事实，不改变运行SOURCE；以下日期记录为历史。

## 2026-10-20 当前：共享恢复矩阵源码接收，rc.3准备

累计d7b4f0e标准源码已独立Spec/Standards PASS、全部必须修正关闭：向导options50、普通deploy真实观察、180/240预算及deploy/config/向导共享完成证明、origin/active/current有限恢复和历史ID守卫。PM全链复核/统一矩阵及DEV-FAST§0规则已落文档，受审代码已集成，接续[v0.13.0-rc.3](../releases/v0.13.0-rc.3.md)一次冻结、完整native和正常同head升级；不再逐局部修正构建候选。

实际公司f732/v0.13.0-rc.2已部署、统一政策/向导和限定ADMIN入口独立接收，12running、原九/catalog/四DATA/原ON保持。原upUNKNOWN/exit1与7d受审确认结果分列；新目标首窗口因options缺陷在0提交/租约/Windows认证处停止，资源正常收尾，唯一新环境DISABLED/member0保留复用。VM111地址/共享凭据公司私有已就绪，目标登记/WAIT/Windows-NLA仍待新候选续验。见[源码接收](../reports/FE-013D-共享恢复矩阵源码接收-20261020.md)、[公司接收](../reports/FE-013D-rc2部署策略与入口接收-20261020.md)，以下为历史。

## 2026-10-20 当前：统一测试证书策略源码已接受

4c71340累计策略增量已独立Spec/Standards PASS、两P1 CLOSED，当前SOURCE_ACCEPTED / COMPANY_POLICY_PENDING，接续[v0.13.0-rc.2](../releases/v0.13.0-rc.2.md)主线/公司同步、一次完整native及正常部署/typed启用。用户已批准全部公司测试Windows RDP、现有/后续、POOL/DEDICATED及既有管理员账号，NLA保持，不逐VM请批。实际仍792/rc.1/head26，9条现有RDP均NLA+ignore-cert；新向导统一策略、新目标/Windows尚未现场通过。见[源码接收](../reports/FE-013D-统一证书策略源码接收-20261020.md)，以下为历史。

## 2026-10-19 当前：FE-013D部署、启用和入口已接受

COMPANY_DEPLOYMENT_ENTRY_ACCEPTED / TARGET_PENDING。实际[v0.13.0-rc.1](../releases/v0.13.0-rc.1.md)/SOURCE792，物料/配置/部署/受限服务启用/真实ADMIN入口五层由独立fc4c70df接受，必须修正0；Backend26/Gateway0003、12running、原ON与原8自然SUCCESS恢复，原九/catalog/D1/精确例外和四DATA保持。新target登记及Windows/NLA仍PENDING，operations0/fence IDLE0，未发新目标认证。默认STRICT，新的测试证书草案未批准。见[本次接收](../reports/FE-013D-公司部署与入口接收-20261019.md)与[矩阵](../reports/FE-013D-验收矩阵-20261019.md)；以下为历史时点。

## 2026-10-19 当前：FE-013D源码接收，候选准备中

[管理员资源接入向导](../tasks/FE-013D-管理员资源接入向导-20261019.md)累计实现5f690095c5848986989144b1a35df44c151372d4已获独立Spec/Standards PASS，最后R1/R2/R3全部关闭；冻结设计8211保持。当前SOURCE_ACCEPTED / COMPANY_PENDING，拟用[v0.13.0-rc.1](../releases/v0.13.0-rc.1.md)。正在接续主线/公司源码同步与一次原生候选准备；新服务安装、025→026升级及真实网页接入尚未执行，见[源码接收](../reports/FE-013D-源码接收-20261019.md)和[矩阵](../reports/FE-013D-验收矩阵-20261019.md)。

实际业务仍717/v0.12.0-rc.4、独立宿主0d；C2已接受范围继承，原九登记/四DATA及历史保留。新向导默认STRICT/NLA，测试证书选择补充仍待政策决定，新Windows候选可信地址待确认。以下各节为历史时点。

更新：2026-10-19。维护人：PM。[需求](BACKLOG.md)、[缺陷](DEFECTS.md)、[决策](DECISIONS.md)分别维护唯一条目。

## 2026-10-19 最终：C2公司开发验收完成

COMPANY_ACCEPTED_WITH_EXCEPTION。独立3f685fa5接受921成功增量，最后真实RDP、普通用户断开/v1/对应USER_DISCONNECT revoke、release和同singleton真实重新申请连接均通过；此前发现/登记/部署/原八/限定UI等继承。实际业务717/rc.4与宿主0d保持，仅目标私有password修正。指定环境DISABLED/实例MAINTENANCE、活动0，原八/四DATA/Backend25/PVE ON/catalog9/登记历史保持。单目标管理员证书例外保持NLA及撤销条件、R-045开放；正式发布与其它独立验收分列。无需新增输入或认证窗口，后续C3/T2/维护工具整合另定范围。见[最终接收](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)，下方为历史时点。

## 2026-10-19 当前：认证停止窗口已接收，Windows原因待输入

独立b9586236接受新增367的三次正常配置、8个实际认证失败客户端记录和正常有session的release/revoke安全收尾；用户批准唯一测试连接原管理员账号忽略证书且NLA保持，无Windows变更/新构建。业务717/rc.4、宿主0d、原625/101及旧八/四DATA/Backend25/PVE ON保持。未取得桌面，用户disconnect和再次申请未执行，C2仍PENDING；现无可用日志管理路径，需Windows失败码或已有可信端点。指定环境DISABLED/实例MAINTENANCE、活动0。见[同一接收凭证](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)，以下为历史时点。

## 当前：rc.4公司部分验收已接受，真实RDP待输入

实际业务717538c/v0.12.0-rc.4已部署，独立宿主0d7fa33已完成原25eb后段/严格ON/effects-current-active-owner；正常新包ACTIVE、Java9、原8自然新SUCCESS及四DATA/Backend25保持。独立报告cd8c50f7接受限定真实双角色页面、新NO_FILE一次201及UI普通释放/slot0/READY与安全关闭。原503原key仍失败、up UNKNOWN与缺失输出不补造；指定新环境DISABLED/实例MAINTENANCE、catalog9及登记保留。实际RDP/NLA、真实session v1断开/远程revoke尚未执行，Windows最小权限事实与证书处置待确认，完整C2仍未关闭。见[本轮接收](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)、[任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)与[矩阵](../reports/FE-013-C2-验收矩阵-20261016.md)。本文为非执行凭证，不反标业务SOURCE或重构建；以下为历史时点。

本轮本地知识库首页/风险/运维/推进四页已同步飞书并逐段精确回读，revision19/22/45/37；见[同步凭证](../reports/FE-013-C2-rc4部分验收知识库同步凭证-20261017.md)。以下保留原日期快照。

## 2026-10-16 FE-013C2源码接受与候选接续

当前[rc.3](../releases/v0.12.0-rc.3.md)准备：0a4停止兼容/未来worker正常停机累计Spec/Standards PASS，SQ1/SQ2关闭，实际company source发布链输入核对后一次新native/升级。原rc.2 b289在DDL前停止，5078外置controller已恢复原a60/rc5及ON且独立接收8b3d57f0：12running/三loopback200/原8自然新SUCCESS、源24/current/四data保持。新候选/升级/登记连接PENDING，OPERATOR输入仍待人类；原材料/首失败保持，下方rc.2及更早准备段是历史时点。

当前推进[rc.2](../releases/v0.12.0-rc.2.md)：rc.1/0bbb/c630完整native/八load/目录已通过，正式Bash入口模块登记漏项在配置前拒绝，旧服务/DB/current未改。9e7仅wrapper及真实入口tests修复已独立双轴接受；新冻结复用Node24/全锁cache后一次native与同任务升级/目标验收，不重业务设计或已通过组件。下段rc.1初次接续说明保历史，当前版本/路径以任务顶部rc.2绑定为准。

PVE只读发现与管理员显式登记已实现；f5源码审查的I1–I4经29fe9371定点复核全部关闭，累计Spec/Standards PASS，设计v2及未变证据继承。[v0.12.0-rc.1](../releases/v0.12.0-rc.1.md)已分配，按[唯一任务](../tasks/FE-013-C2-资源发现与显式登记-20261016.md)连续主线同步、一次完整native、正常源24→25升级和真实目标验收。私有Windows输入READY/INACTIVE；合法普通OPERATOR登录路径仍需绑定。新候选构建、部署、启用和登记连接的实际状态按[矩阵](../reports/FE-013-C2-验收矩阵-20261016.md)分列PENDING。

旧业务a60/rc.5、host a4及原8刷新恢复结论保持，不因合入新源码反标运行材料；四data保留实际创建来源。C3、19D/医院试用、干净安装与正式发布不随本次代码通过。worktree整理已有32确认归档、16应用请求排队，保留脏树及未合历史，不阻当前批次。

## 2026-10-14 GOV-V2-04L功能恢复与主线代码接收

- **PVE自动刷新已恢复，独立公司封存证据ACCEPTED。** 2026-10-14上海19:01:41至19:06:27，原八个合资格实例全部自然新SUCCESS、失败组0、控制连续失败计数真实归零，原ON恢复。迁移遗漏三PVE消费者旧显式ExtraHosts是已证实原因；已持久登记配置并恢复三角色映射。current revision为`pve-mapping-91fac247-7d70-48a9`，接续8fb4 COMMITTED，四data及其它对象保持。controller现为`a4d2683cbe720d980df9acb66076f9bb2e86bfde`，业务仍a60/rc.5。四页知识库正文精确回读完成，剩余代码主线归档；下方10月13日快照中的PVE未通过及controller fb为历史状态。见[恢复报告](../reports/GOV-V2-04L-PVE映射与自动刷新恢复-20261014.md)。 主线代码整合commit为`6f27d66f9f09b2ba83e638288ce0ea8faa312639`，未来包来源清单修正`290d36c`已审且未部署；运行host仍a4，业务仍a60/rc.5，来源不反标。

当前顺序：2026-10-14 04L功能执行与独立凭证接收完成：原8自然SUCCESS/原ON/目标配置登记已真实封存，78项核同；台账及四页知识库精确同步完成，现只完成代码主线和结果归档。不重业务构建或已完成服务效果，旧FAILED/UNKNOWN/COMPLETE保持。

## 2026-10-13 rc.5迁移与入口恢复结果

本节是业务制品a60e446f5d46bad32cf2c326b1da2c3d42fab8c6的非执行验收凭证；凭证提交不改变SOURCE，不触发重构建/加载。详见[PM迁移接收](../reports/GOV-V2-04K-rc5迁移与入口恢复接收-20261013.md)。

- 本次公司开发环境目录迁移及入口恢复已独立接受：child3fc266e8-8a60-435c-b1ec-0833601155d7 COMPLETE、五effects CONFIRMED，主页/API健康/Guacamole均200，12角色running；根目录/opt/remote-ops-platform/v0.11.0-rc.5的.env和完整Compose为权威，current/active/owned一致。
- 业务产品v0.11.0-rc.5/SOURCE a60；独立宿主controller fb4299b74cb74de60d5cb9abea35c218da012317未并产品main。API健康字段0.1.0与产品版本分列，匿名管理401不代登录功能验收。
- 四data保rc.4/F2准确对象与库身份、旧Secret/配置挂载依赖；旧目录不可误删。旧9f7 UNKNOWN及原停止native UNKNOWN/事件缺口按受限采纳保留，不假优雅关闭、不重放。
- PVE ON及heartbeat不代刷新成功：本轮8实例自然刷新NOT_PASSED/OPEN，名称解析EAI_AGAIN，宿主/worker同失败、现上游SERVFAIL；旧成功URL/Token引用/CA与现配置同，缺权威FQDN/企业搜索域/合法映射。无新值不重探测、不猜写或重控。
- 已接收证据与四云页正文精确回读revision17/20/43/35；正式发布、医院试用、干净安装和历史恢复未随本次自动通过。原下列执行前摘要保冻结历史时点。

## 2026-10-13 当前04K部分迁移与rc.5候选

- 当前任务为[同04K](../tasks/GOV-V2-04K-rc4加载与配置连续执行准备-20261012.md)，D119/D120已接收；D121/D122首交7f9独立审查确认动作前窗口/项目绑定两项缺陷，其余来源/配置/数据/锁/父FD/发布链通过结论继承。0b0的R1/R2与续窗已独立通过；仅R3普通登记bootstrap拒不适用参数的b2eed85540d4c14647f733e00d4001edc5a3b5e2已独立通过，累计源码已接受，不代构建或现场通过。
- 公司事实沿2026-10-13上海13:40:33只读刷新：原9f7 UNKNOWN/WORKER_STAGED/start-writers UNKNOWN，四data原确认CID且healthy/nonOOM；frontend健康、Guac运行，API/sync/Gateway restarting exit1，其余应用worker/PVE created。站点四路503、PVE OFF/无pending/inflight；高低锁无持有者，原maintenance上海10:53:42已过期。原current/active历史指针不能冒实际12容器已同源完成。
- [rc.5](../releases/v0.11.0-rc.5.md)为文档集成候选PREPARING：非文档字节沿b2eed；最终SOURCE待一次冻结提交产生，新native/镜像/JAR/加载/正式配置与真实有限替代均未执行。四data明确保rc.4/F2创建来源，7writer和PVE才用新真实材料，不假全12相同创建root/SHA。
- DEV-FAST-20261012按结果连续执行、未变证据继承；原批准/链接/UNKNOWN/数据保留，显式续窗只授权同child/实际目标的新时段。材料和当前必要事实齐备后由PM绑定窗口，本次不启动倒计时、试用或正式发布。

以下旧日期章节保持原时点，不覆盖本段当前事实。


## 当前：2026-10-12 正式登记接收与D-117源码收口

[04F正式登记与配置](../reports/GOV-V2-04F-正式登记与配置接收-20261012.md)已接收：F/rc.3真实REGISTERED/COMMITTED、target import/prepare为CONFIGURED，原current/active/owned仍旧1ff，未迁移。旧approval/input、rc.3材料/配置及未执行a022计划保留，不重新登记或修改历史批准。

[04H/D-117源码617fe](../reports/GOV-V2-04H-D117源码接收-20261012.md)独立Spec PASS / Standards PASS、新增源码阻断0；精确Guac SIGTERM/143和完整登记证明/新维护授权分离均在新代码，普通登记时效与真实fresh采样保持。开发Windows37方法/1平台skip/76子例、隔离Linux28方法/0skip；独立本机9方法/37子例。外部daemon/SQL合成，公开组合止于下一数据阶段缺合成新对象的UNKNOWN，不签完整COMPLETE。首tmpfs详细trace丢失、旧1ff190项raw/739项CRLF表示LF归一及本机hash核对限度按报告保持。

[rc.4](../releases/v0.11.0-rc.4.md)现为文档集成候选PREPARING；最终冻结SOURCE由提交结果及材料SOURCE-COMMIT/VERSION绑定，新native/物料/load、target配置/new plan和新维护窗口下真实迁移仍PENDING。公司业务依最后已验证事实仍1ff；GOV04未完成，DEF-014及恢复/医院试用/正式发布边界保持。本段未执行公司操作或新增现场验收。

以下rc.3冻结前及更早章节保原时点；其中“尚未正式登记”等状态不是当前结论。

## 历史：2026-10-12 GOV-V2-04C源码接收与rc.3冻结前准备

已接受产品代码基线 `08e60b46dcecb89314a2c3f69a0efc74c5db7a0f`，包含旧环境兼容、G7受信Secret实体消费、Guac静态入口投影、D-115目标角色归一及D-116登记稳定比较。见[兼容接收](../reports/GOV-V2-04C-旧环境兼容源码接收-20261011.md)、[G7源码接收](../reports/GOV-V2-04C-G7固定源码接收-20261011.md)、[D115接收](../reports/GOV-V2-04C-D115源码接收-20261012.md)、[D116接收](../reports/GOV-V2-04C-D116源码接收-20261012.md)。源码独立双轴通过；D116只经本机合成登记/恢复验证，尚无公司正式登记。

真实读取分项分别绑定各自来源：2026-10-11默认读取使用sample producer1b86/run24e516，default/G7 43用途、原status/Guac/H及scanner按[原分项接收](../reports/GOV-V2-04C-G7现场读取分项接收-20261011.md)保留，其末端失败不改为整轮PASS；2026-10-12目标预览按[新执行卡](../tasks/GOV-V2-04C-D115目标预览执行-20261012.md)使用dbda/e94c、newrun5de49，保存前一分项样本，真实TARGET_PREVIEW_READY/唯一Compose1/严格目标Secret及回读通过。[独立两分项接收](../reports/GOV-V2-04C-提交前分项验收总接收-20261012.md)成立，本范围无具体缺证；18个默认/G7节点未变，dbda→08的application/config/material逐blob同，按来源继承，不签08e60一次新现场全链或阶段完成。

[v0.11.0-rc.3](../releases/v0.11.0-rc.3.md)登记PREPARING。只读核本机main/origin与远端main仍9eb，且为08e60祖先，rc.3本地/远端tag未占、GitHub Release列表为空。本轮仅独立候选文档准备，无提交、main移动、推送或VM操作；最终冻结SOURCE及GitHub/VM源码同步PENDING，在提交后外部绑定，文档不自嵌未来提交。

现有运行版本沿用2026-10-09部署接收的旧1ff；后续只读分项按各自窗口记录，PVE/ADMIN业务观察保原日期。rc.2/9eb为已验静态材料，供目标预览验证，不等于已load、配置、COMMITTED登记或迁移。rc.3完整native/物料、实际load、配置/登记/迁移与发布均PENDING；恢复未演练但不作为本次开发直接升级前置，DEF-014及医院试用限制保持。以下各旧日期段落保留原时点结论。

## 2026-10-11：侧车兼容接受与rc.2准备

接受源码 `3747ebfcbf33de79080de5e654b351afc6bb4ad9`，独立Spec/Standards PASS，R-B01 CLOSED、新增0。真实native schema1侧车消费、正式run/input摘要到VERSION一致性及两个局部Secret文件名改名成立；producer、业务/schema、迁移/队列/core与PS规则保持。见[源码接收](../reports/GOV-V2-04B-侧车兼容源码接收-20261011.md)。

rc.1保留固定b947、一次完整native及正式装配阻断历史，镜像/回执/失败输入不变；tool95cf/input b947的TEST_ONLY全链MATERIAL_READY不是修复候选。新[v0.11.0-rc.2](../releases/v0.11.0-rc.2.md)仅登记接受源码修复，最终SOURCE/新物料身份待本次集成冻结和下一完整native。构建与装配共同使用同一安全clean-Git源视图，不chmod原owner库、不补native marker。

本次仅主线文档、普通推送、受控VM源码同步和只读输入准备。公司load/config/registry/DB/服务迁移尚未执行，原运行1ff结果仅继承；DEF-014/恢复/发布/医院试用边界保持。以下正文仍为原时点记录。


## 2026-10-11：GOV-V2-04A源码接受与v0.11.0-rc.1准备

固定源码 `a4723f64e99ea3425a0a9390a41c14a52aad3d74` 已由PM接收，独立Spec/Standards PASS，首次迁移入口全部源码阻断关闭。默认actual多来源登记、数据库门禁先于writer、停止态PVE统一及正常/条件停止同UUID接续已验证；R01真实MySQL8.4.11单列表126子场景与相邻四项按实际范围接收。见[源码接收](../reports/GOV-V2-04A-首次迁移入口源码接收-20261011.md)。

本次只收口主线文档、[v0.11.0-rc.1候选说明](../releases/v0.11.0-rc.1.md)、知识库镜像及受控VM源码同步/构建输入准备。接受源码与最后冻结集成提交分列，候选SOURCE和不可变组件ID由该冻结提交及新Manifest绑定，物料尚未生成。没有tag/release、native构建、镜像加载、版本目录/registry创建或服务迁移。

公司运行1ff事实仅继承2026-10-09接收；本次未现场刷新、改名或重新验收。Backend0024/Gateway0003无新业务schema；公司schema/认证/事务/控制、实际Secret/网卷/迁移、DEF-014 OPEN及正式发布边界保持。以下历史正文保留各自日期与来源。


## 2026-10-10：GOV-V2-02工具源码已接受，目录迁移待验证

接受源码 `8a86d7120e93cd925c759f788002ab135665de5f`，独立Spec/Standards PASS，五项残余及原链闭合、新增0。主线集成与普通推送按本次集成任务执行；纯文档集成HEAD与接受源码分列。见[工具源码接收](../reports/GOV-V2-02-工具源码接收-20261010.md)、[规范V2](../development/开发与部署规范V2.md)及[统一工具入口](../development/版本目录与统一运维工具V2.md)。

现有运行仍继承1ff接收的SOURCE/Backend24/PVE ON事实，本次没有现场刷新、构建、加载或服务操作。真实schema/认证、Secret、网卷、目标控制效果与首次版本目录迁移由GOV-V2-04绑定候选/窗口后验证。worktree初始化自动化独立待办；工具源码接受不代表V2全部落地或正式发布。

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

## 2026-10-08：知识库同步回读完成

FE-014五个关键飞书页面已更新并逐段回读一致，技术验收与主线同步的外部知识库补充完成。此文档凭证不改变受测生产代码/制品或业务运行；真实PVE、业务部署与正式发布另范围。见[同步凭证](../reports/FE-014-知识库同步凭证-20261008.md)。以下旧日期的“飞书待同步”描述保留历史，不代表本次五页状态。

## FE-014技术验收检查点：2026-10-08

固定生产源码79c7c767c32a48e60afdeb967890d815cc92f032、兼容基线b7d9da62e3785bac9e68c5509db51592657db856的受控合成开发验收已接受：控制闭环/同CID/新CID持久性、A0同0024读写与原停用、真实认证/API/页面及精确收尾。测试资产和本文档收口不改变受测生产字节，也不把已有79c物料重新标为收口HEAD。真实PVE、业务部署、全部故障/正式恢复演练与发布不随之通过；飞书同步回读单独登记。

当前结论及精确边界以[验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)和[运行说明](../development/FE-014-root持久化控制说明.md)为准。以下带旧日期记录保留历史，不再把FE-014写成仅设计或Linux未运行。

2026-10-04 TOOL-BUILD-001 T1：受审实现52bed259已通过本机和真实Linux独立复核，PM裁定现有Ubuntu/daemon日常完整候选默认native；源码主线同步正在收尾，业务运行仍42d/PVE OFF，宿主端口发布NOT_PASSED、T2未启用。详见[真实验收与入口切换](../reports/TOOL-BUILD-001-T1-真实验收与日常入口切换-20261004.md)。以下既有阶段状态保持自身历史日期，不把本工具接收当FE-014/业务发布。

## 当前检查点：2026-10-02 隔离验证与前端修复接受

目标 **Unreleased**；已验证代码基线 **b848f0ab445e1d2b1e87d4ca5a24aa7a97dc9b37**。本轮仅集成PM检查点和最小台账，代码/测试不变；下一统一候选以本轮最终受审HEAD为构建输入，由执行窗口绑定，不把当前跨来源制品拼成完整候选。

| 状态轴 | 当前事实 |
| --- | --- |
| 既有门禁 | 核心L01–L06/A14/B7/F21十六节点、原十五累计15/15、H、旧双MySQL SERVICE/拒绝恢复及空identity精确回退均接受，保原SHA/run范围，不重复 |
| 当前制品实证 | e164真实JAR182项/原validator/八镜像构建接受；新5af API与9a Gateway六正向SERVICE接受；b848 Frontend诊断406在严格umask下权限/默认worker/静态HTTP接受 |
| 缺陷 | DEF-012原builder恢复及实际构建关闭；DEF-013单Frontend运行门禁关闭；旧dfc403、失败报告与PM单独回收记录保留 |
| 源码及运行 | b848代码基线已由PM正常推送GitHub并同步VM源码，原14运行投影保持；本轮文档变更不代表业务部署、PVE启用或现场业务验收 |
| 下一步 | 本文档候选独立审查→PM主线同步→固定单一来源完整候选；新制品身份/受影响消费与业务升级备份恢复另定，不改绑旧实测 |
| 文档与发布 | 本地检查点与镜像更新；飞书未同步回读，正式冻结/发布仍待；TOOL-BUILD-001独立设计排期，现行受控入口继续有效 |

完整证据摘要、制品来源与限制见[验证检查点](../reports/FE-012-20-21-验证检查点与统一候选准备-20261002.md)。19D暂停不豁免、19E/19F未关闭，FE-014保持设计边界。以下原日期记录均为历史时点，不覆盖本段，不构成新执行授权。

## 历史快照：2026-10-01 十五入口文档候选

目标 **Unreleased**，最终执行/测试源码 `2d1172ac603ddb3f8b0c0a0f72ab409dfb7ad655`，产品/部署/构建源保持S13。dc3a后五个fixture提交已分别独立审查；本批仅文档收敛，运行与原测试代码不变、不重跑。见[十五入口累计收口](../reports/FE-012-20-21-原十五入口累计收口-20261001.md)及[最终来源映射](../reports/FE-012-20-21-最终源码与证据映射-20261001.md)。

| 状态轴 | 当前事实 |
| --- | --- |
| 已接收证据 | 核心L01–L06、Profile A14、Profile B累计7/7、F21约定16节点继承；原十五入口另按四run/三个测试SHA累计15/15，不合计为同轮测试 |
| 原剩余入口覆盖 | 十五项证据缺口已关闭；对应原断言与隔离范围，历史失败/消耗UUID/root保留，不重跑 |
| 源码合并门禁 | 待最终文档/来源增量的独立Spec/Standards及PM正式合并裁定，尚未合并 |
| 后续制品/运行门禁 | H映射或原单node、双primary MySQL SERVICE、实际两镜像/OfflineRebase闭包、合法空identity回退及实际升级回滚仍待；不自动新设为全部源码合并前阻断，不提前豁免 |
| main / GitHub | 本机main/缓存origin/main仍015ea276；GitHub main同身份依据PM于2026-10-01只读核验，本批未合并或推送 |
| VM源码 / 运行 | VM源码上次2026-09-20登记015ea276；运行上次登记v0.10.0-rc.1 / fe01220-ebb-candidate-20260914a。本轮未现场复查或升级，不以源码同步代部署 |
| 发布 / 文档 | 无新rc或正式ZIP；本地文档镜像已更新但待最终独立增量，飞书未同步/未回读，不称阶段同步完成 |

FE-014仍设计准备，19D暂停不豁免、19E/19F未关闭；TOOL-BUILD-001不是当前前置。原失败和证据root保留，本批不清理。以下为各原日期的历史快照，其中“当前/下一步”不覆盖本段。

## 历史记录（保留原日期）

## 当前实施入口：2026-09-20 PVE核心集成

本worktree当前只执行[核心集成v1.1](../tasks/FE-012-20-main核心集成执行单-20260920.md)及[PM实施派发](../reports/FE-012-20-main核心设计通过与实施派发-20260920.md)。设计Spec/Standards已通过；生产源码起点015ea276，尚无新实现测试结论，不部署、不启用PVE，不恢复19D。按任务白名单迁入f701708核心，保留main的AB/C1；F21/管理入口/FE-014待后续派发。

全项目当前台账由PM资料根的docs/project/STATUS.md维护，资料根见实施派发。本工作区保留下方原主线历史，不将其中的待办/当前/下一步当作本次执行指令。首批本机结果与后续Linux/MySQL及公司验收分开回报。

## 以下为本批起点保留的历史记录

## 2026-09-20：C1主线集成（优先于下方历史快照）

本源码树包含已独立复核的C1实现及R1修复5d51a39，三个本机finding关闭；变更说明见[CHANGELOG](../../CHANGELOG.md)，证据及同步边界见[C1收口记录](../reports/FE-013-C1-主线收口-20260920.md)。公司专项验收、候选部署仍待完成，不能把源码集成当现场通过；GitHub及VM同步以PM执行回执为准。

后续为PVE/Gateway依赖集成及FE-014设计校准。19D剩余验收和C2/C3保持暂停；下面旧“当前/下一步”文字均为历史状态，不自动恢复旧任务。完整管理台账改版尚在PM工作区，本轮不混入其他阶段文档。

## 2026-09-11：FE-013A复核收口并授权B本地开发（D-107）

固定A实现SHA为`7a3e24fbd34002ffe50864c260da2118c1318ed2`；独立最终复核报告已归档为[FE-013A最终复核](../reports/FE-013A-最终复核-7a3e24f.md)，报告确认该SHA的受影响范围`LOCAL_ACCEPTANCE=PASS_WITH_BASELINE_WARNINGS`，无新增Spec/Standards finding。后端定向85项、前端定向3个文件59项、Ruff、类型检查、Lint、构建和格式检查均通过；mypy既有8项baseline错误及全仓`TRANSFER_VOLUME_THRESHOLD`失败集合保留，未改写为PASS。

当前路线为`FE013=DESIGN_INTEGRATED / FE013A_LOCAL_ACCEPTANCE_PASS_WITH_BASELINE_WARNINGS / FE013B_IMPLEMENTATION_AUTHORIZED / FE013C_DESIGN_PASS_WITH_ACTIVATION_PREREQUISITES / COMPANY_PENDING`。FE-013B仅限以A固定SHA为基线在本地实现资源页与状态解释，完成后仍须独立Spec/Standards复核和验收矩阵；不触发公司MySQL、VM、浏览器、部署、试用权限或19D/19E/19F。C的activation capability发行/验证/撤销、专用canary、全局排空窗口、UNBOUND运行profile和`vm_name`语义仍未获实现或现场启用授权。

## 2026-09-11：FE-013文档集成与A切片授权（D-106）

FE-013固定设计已集成到独立开发worktree：固定设计提交`602e35d217f3192117ce4567fafc4e722df298e9`，源码基线`028678c0bbc3cb488d682b7b4c27a19820e7632f`，开发分支为`codex/fe013-dev-20260911`。PM任务书采用最新未提交版本（含§5.1），本地文档集成提交和任务书SHA在提交后回传并作为本段的精确交接依据。

当前路线为`FE013=DESIGN_INTEGRATED / FE013A_IMPLEMENTATION_AUTHORIZED / FE013B_PENDING_A_REVIEW / FE013C_DESIGN_PASS_WITH_ACTIVATION_PREREQUISITES / COMPANY_PENDING`。本地仅实现FE-013A：当前/历史会话服务端筛选分页和普通用户最小占用摘要；A完成后须由项目经理复核实现SHA、测试、Spec/Standards和权限矩阵，才可进入B。C的activation capability发行/验证/撤销、专用canary、全局排空窗口、UNBOUND运行profile和`vm_name`语义仍是启用前置条件，未获C实现或现场启用授权。

本轮不改main、不推GitHub、不做VM/浏览器/数据库现场操作、不部署、不组正式包、不开放试用权限。FE-012-19D继续`PAUSED_NOT_WAIVED`，19E/19F未执行；本地结果不能代签公司证据。详见[FE-013任务书](../tasks/FE-013-日常运维可用性与资源目录.md)、[FE-013C设计复核](../reports/FE-013C-设计复核-20260911.md)和[ADR-0070](../adr/ADR-0070-FE-013C版本化脱敏资源目录与绑定.md)。

## 2026-09-11 当前路线（D-105，优先于下方历史状态）

当前证据来自验证提交`0c642a7fc2361196b112930a7b07654dc6c600d4`：[19D唯一当前矩阵](../reports/FE-012-19D-r6剩余验证与只读状态核对.md)。BOTH正向/双入口下载/RDPDR读写、UPLOAD_ONLY单连接上传、DOWNLOAD_ONLY单连接下载及正式策略恢复、正常重连、专属/池正向到期复用和三轮长尾恢复PASS保留。无下载观察不代签逐流审计；NO_FILE、跨连接传输配对、FE012-14/PVE负向及暂停问题仍未闭合。下方按日期的现场段落仅作历史快照，其中“当前/下一步”按本段D-105覆盖。

用户批准暂停19D剩余现场验收，转为受限试用准备与独立开发并行。`TRIAL=PREPARING / ACCESS_SCOPE_PENDING`：人员、专用资源、负责人和时间窗待确认，尚未开放权限。已有正向PASS保留，剩余负向/证据缺口与暂停问题不豁免；19D未完成，19E/19F未执行，正式发布仍阻断。详见[受限试用与并行开发](../tasks/FE-012-受限试用与并行开发.md)。试用r6固定，开发候选独立且部署另排窗口；不推main、不组正式ZIP。最新现场证据以验证任务2026-09-11追加报告为准，下方早期整体RED不是最新逐项结论。

最新公司状态（2026-09-11）：冻结 `967f9074ae251ae2ad81a2b8329cd84425efb13d` 的 r6 已成功部署，现有 daemon 八镜像实际加载、包校验、11 服务实际镜像身份及登录页检查通过；两次 fresh rdp-01 启动中的 `FILE_TRANSFER_STREAM_NOT_STARTED` 作为历史 RED 保留。正常重连生命周期已再次复测通过：同一租约完成连接→断开→重连→再次断开→释放，两条会话均已关闭且没有传输记录。当前分项已有 BOTH 浏览器落地、RDPDR 非零写读、正常重连、FE-012-15 DEDICATED/POOL 正向到期复用以及历史长尾三轮 600 秒未重现证据，但 UPLOAD_ONLY 逐流拒绝/审计、FE012-14 按租约故障、旧 monitor 交错、PVE 负向门禁及累计矩阵仍未闭合。详见 [r6 部署凭证](../reports/FE-012-19C-r6部署验收凭证.md)、[19D RED 记录](../reports/FE-012-19D-r6业务验收RED.md) 和 [19D 剩余验证核对](../reports/FE-012-19D-r6剩余验证与只读状态核对.md)。r6 当前为 `DEPLOYMENT_PASS / BUSINESS_ACCEPTANCE_PENDING / HISTORICAL_RED_RETAINED / POSITIVE_LIFECYCLE_PASS / RELEASE_BLOCKING`，19D 累计仍 `BLOCKED`，19E/19F 不得开始；未推送 GitHub main。磁盘精确清理后系统盘约 18 GiB 可用（91% 已用）。下方“构建部署进行中”均为执行前快照。

历史执行（2026-09-10，已由D-105暂停覆盖）：用户授权持续推进至 r6 业务验收。D-104 现有主机升级证据工具已实现归档实际标签/OCI 身份预检、受保护快照和行为测试；PowerShell 5.1/7 回归、14 项行为测试通过，真实 r5 八归档升级加载通过。r6 部署门禁通过；历史 fresh 启动的 Guacamole 文件流方向/ACK 解释器 RED 已保留，当前有效分项证据已分别登记，19D 累计仍按门禁阻断。临时诊断已撤销、测试租约已正常释放，下一步仅处理剩余受控负向门禁。以下早期隔离启动阻断与工具待适配描述仅为历史记录。

最新流程决策 D-104（2026-09-09）：默认现有 Docker daemon 完成公司迭代及升级验证；已取消同机二次 daemon 启动门禁，其失败不再是当前发布目标的问题。现有主机升级、r6 native-load、部署和基础运行态已通过；19D 已命中业务 RED，任何修复变更必须重新走审查/冻结/制品链。干净安装 DEFERRED，19E/19F 保持阻断。本段取代下方关于二次 daemon 阻断的历史状态。

最新进展（2026-09-09）：19B 的 r5 回滚基线已获批准，凭证见 `docs/reports/FE-012-19B-r5回滚基线验收凭证.md`。19C 进行中，Docker 29.1.3 isolated daemon 启动失败，正式 native-load 尚未通过；r6 未冻结、未组包，19D/19E/19F 待执行。D-103 已确认日常源码归档迭代、冻结后组包；新流程文档已登记，现场完整验证和飞书同步待完成。下方旧的 19B_PENDING、尚未生成 r5 和 ROLLBACK_TARGET_BLOCKED 属历史快照，以本段为准。

更新时间：2026-09-09
总体状态：Phase 3；P2-003L 公司 HTTP 运行基线已验证、HTTPS 后续升级；FE-012 r1/r2/r3 COMPANY_FAIL / PACKAGE_SUPERSEDED；FE012-10/11 COMPANY_PASS；13C EVIDENCE_RECEIVED；FE012-14/15 本机实现完成、公司待验证；FE012-16 16B/16C 本机门禁与 Spec/Standards 双轴通过；FE012-18A、18B、18D 公司门禁与双轴复审通过，18D RED 被证伪；NO_PACKAGE / PACKAGE_PENDING / COMPANY_PENDING / RELEASE_BLOCKING / ROLLBACK_TARGET_BLOCKED
当前阶段：FE-012-18 已按 18A→18B→18D 完成；FE-012-19 的 19A 发布合同升级及三轴审查已通过，下一步按 19B 集成本地主线、冻结并资格化唯一 r5 rollback baseline；尚未生成 r5/r6 包
健康度：黄色（HTTP 明文风险、18D 到期复用长尾、发布链及回滚目标仍阻断正式试用 PASS）

## P2-003L 公司内网阶段性 HTTP 浏览器入口（2026-09-08）

D-099/ADR-0068 已接受：在内部 DNS、匹配证书 SAN 和可信 CA 具备前，浏览器外层入口采用显式 HTTP
模式；HTTPS 保留为后续升级能力。该决策只取代 D-041/D-045/D-057 及 ADR-0041/ADR-0047 中当前浏览器
入口必须 HTTPS 的子结论，精确单一 Origin、Cookie-only handoff、HttpOnly/SameSite、CSRF、内部
API/Gateway HTTPS+CA、WebSocket、loopback HostPort 和网络隔离继续有效。

P2-003L 原在独立分支 `codex/p2-003l-http-baseline` 完成实现与公司临时运行验证；2026-09-09 为避免 FE-012
候选退回 HTTPS-only，按独立提交重放到有序分支。A→B→C→D 的实现和本机回归已完成；
Backend `401 passed / 19 skipped`、Gateway `167 passed / 5 skipped`、浏览器/部署负向矩阵 `21 passed`，
Ruff、Git Bash 35 个 Shell、PowerShell AST 4 个脚本和 `git diff --check` 通过。全仓 mypy 仍有既有基线错误；
公司临时 Docker/Nginx 和登录页已有部分运行证据；普通浏览器完整流程、网络边界及 HTTP/HTTPS 回滚仍待验证，不据此宣称公司全量通过。该整理不改变 HTTP 风险接受边界，
也不授权正式组包、合并或推送 `main`。

## FE-012 v0.9.0-r4：16B/16C 发布链闭环（2026-09-07）

主线冻结候选的最新收口提交为 `fd27a65`（包含 `918335c`、`173a1d9`、`90ea2ab`、
`fd27a65` 的 16C 所有权/清理/竞争防护）。16B 的 Guacamole 上传请求体边界已通过旧模板
RED→固定模板 GREEN；16C 的业务 3 镜像与官方 5 镜像在 Docker 29.7.2 上原样 load、归档
图、immutable ID/RepoTag 绑定和负向矩阵均通过。临时 Docker tag/container 已清零，未生成
JAR、镜像或 ZIP。

本轮本机门禁（package/static、P2-003D negative、offline rebase/transaction/archive、
P2 frozen-source、16B Nginx、Python provenance default/official）均 PASS；Spec/Standards
双轴复审均为 P0/P1/P2=0，可将 16B/16C 标为本机可签。官方 Docker 29.1.3 sidecar 与公司真实栈证据仍为
`PACKAGE_PENDING / COMPANY_PENDING`，16A/16D 继续 `BLOCKED/PENDING`。

最新证据：浏览器没有 `file,0`，实际 `file,1` 被 `FILE_TRANSFER_GLOBAL_DISABLED` 拒绝。
跨方向 `end,0` 拦截成立，尚未证明是本次上传失败原因；租约允许上传不等于全局门禁安全。
FE012-14 已通过本机状态轮询失败恢复、旧 monitor 代次/取消竞态、decorated socket 纵向链和 HTTP route 合同门禁；公司 UPLOAD_ONLY/BOTH 与审计仍待验证。FE012-15 已通过 worker 真实入口/Settings/Provider、TLS stub、expiry refresh budget/freshness 和专属/共享池负向门禁；公司 PVE/VM 到期复用仍待验证。以下历次“等待诊断回传”记录为历史状态，不要求公司重复采集 stream=0。

FE-012 已按 D-089/ADR-0066 冻结为累计试用包：管理员资源配置闭环、页面状态新鲜度、
DISCONNECTED 重连前按需 Proxmox 刷新、活动 RDP 到期自动受控撤销、安全完成后自动复用，以及
租约级 Guacamole 文件传输。文件传输接受内部长期“不扫描/不限扩展名/无单文件与租约额度”策略，
但必须保留身份、路径、隔离、磁盘、并发、审计、kill switch 和清理门禁。真实 Windows RDP POC
已由 rc3 公司 11/11 PASS 关闭前置阻断。FE012-14/15 已在当前分支完成实现、测试和 Spec/Standards
双轴复审；ADR-0067 将只读 Proxmox 出口扩展到 API 与 revoke-worker。历史 r4 已失败并失效；当前按
FE-012-19 先建立 r5 rollback baseline，再从新冻结 SHA 生成唯一 r6 正式候选。到期弹窗和飞书提醒不进入本包。

FE012-01 已于 2026-08-26 合入本地 `main`：环境启用与申请共用批量资源评估器，POOL 异常成员
隔离、活动事实重绑定保护、管理员检查清单和普通用户脱敏状态码已完成。本机后端全量
`319 passed, 12 skipped`、前端 `125 passed`，合并后定向回归 `61 passed`，Spec/Standards 均 PASS；
公司字段继续为 `PENDING`，不代表现场通过；该切片不单独形成正式交付物。

FE012-02 已于 2026-08-27 合入本地 `main`：相关页面采用可见性感知的 5s/15s 有界轮询、三失败
熔断、服务端时间校准和旧请求竞态保护；`DISCONNECTED` 重连前对精确实例执行事务外按需 PVE
刷新，失败继续 409 fail-closed。本机后端全量 `323 passed, 12 skipped`、前端 `143 passed`，
合并后后端定向 `93 passed`、前端关键页 `39 passed`，最终 Spec/Standards 均无 finding。

FE012-03 已于 2026-08-27 合入本地 `main`：到期租约复用现有 release generation/revoke/outbox/
disconnect witness，三种终态与 reuse 状态正交；只有当前代际、安全绑定、PVE 和可证明目录门禁全部
通过才自动 READY，否则保持 CLEANUP_REQUIRED。worker 空闲事务、批次上界和日志计数已修复。
本机后端全量 `343 passed, 12 skipped`、前端 `143 passed`，合并后定向 `78 passed, 1 skipped`，
Spec/Standards 均无 finding；公司结果仍为 `PENDING`。

FE012-04 已于 2026-08-28 完成本机隔离 POC 准备并合入 `main`：源码提交
`a20238d34be88454702d50c0ada9b3f5767a7995`；非交付包
`FE-012-04-POC-NON-DELIVERY-v0.4.0.zip` 的 SHA-256 为
`391a2cf49f775485c23a346350854312fbd0477e41aa3844a5ec2410dd1f3138`。精确包已通过
PowerShell/Python 包门禁、Linux 命名卷运行合同、空白 Docker daemon 离线加载，以及最终 Spec/
Standards 双轴复审；这些结果只证明公司 POC 输入就绪。真实 Windows RDP 12 字段仍全部为
`PENDING`，FE012-05 正式实现和最终累计 `v0.9.0-r1` 均未开始生成。

2026-08-29 公司 v0.4.0 回传为 `POC_RESULT=PENDING`：包/source/Manifest/四镜像和基础门禁通过，
但 Guacamole 缓存栈存在 db 网络、password-file 翻译、schema 初始化、companion 多网络解析及 opaque
用户 READ 权限五个装配缺陷，无法打开 RDP，11 个业务字段均无现场证据。前四项现场归因成立；
第五项由 `SimpleUser` 缺少当前连接 READ 权限和动态连接未声明 ROOT 父标识共同导致。FE012-04A
修复版已于 2026-08-30 完成本机、精确包、全新 Compose、空白 daemon 和最终双轴门禁，绑定源码
`45075df3d9f6820746c7750d87d247487a4404aa`，外层 SHA-256 为
`4ba4eab7b096fd0e72a59c2382317713a7cdc2bc483aa4c2aafd42ad7892f15b`。它仍是非交付 POC；公司
Windows RDP 12 字段重验继续为 `PENDING`，未解锁 FE012-05。

公司随后确认 DEF-POC-06：v0.5.0 仅挂 internal 网络却保留 loopback `ports`，Docker 未形成宿主
映射，故现场在 REST smoke 前 fail-closed 停止。FE012-04B v0.5.1 已恢复 Docker 原生 loopback
发布，并把 companion/Guacamole 拆到两张单成员非 internal ingress，避免共享入口网重新引入
`companion` DNS/ICC 歧义；runtime ownership gate 会在任何宿主 curl 前核验精确项目、容器、端口、
网络和成员。冻结源码 `776aa99020e77f6d881170be7935293f75dfe216`，非交付包外层 SHA-256
`76e000702ee6eabbb34f6fa38cc8109d23d37d901f97491873d82e829aef70c0`。精确 ZIP 在空白 daemon
完整通过 handoff→token→READ ROOT tree 和全部本机门禁，Spec/Standards 均 PASS；公司 Windows
RDP 12 字段仍全部 `PENDING`，FE012-05 继续阻断。

公司最新一轮对 v0.5.1 回传 `POC_RESULT=FAIL`：包与全部基础门禁 PASS，DEF-POC-01～06
闭环；真实 RDP drive 根索引 `body(..., index MIME, "/")` 被传输解释器误当文件并以
`FILE_TRANSFER_FILENAME_INVALID` 杀死 tunnel（DEF-POC-08）。现场还需手工向 prepare 产物补
`security=nla`/`ignore-cert=true` 才能协商（DEF-POC-07）。本机已在现有 socket seam 确定性复现
DEF-POC-08；FE012-04C 已完成协议元数据完整生命周期、真实下载分类、安全 catalog 参数、
v0.5.2 资源隔离与负向门禁实现，Java 73/73、Python 34/34 和 Spec/Standards 双轴复审 PASS。
builder/package validator PASS；Windows 本机无 POSIX sh，精确 ZIP 的空白 Linux runtime 全链及公司
Windows 四策略/12 字段仍为 `PENDING`。公司报告中的 `DYNAMIC_LEASE_POLICY=PASS` 因未执行四策略
应修订为 `PENDING`。FE012-05 继续阻断。

公司 v0.5.2 最终回传确认包/SOURCE/Manifest、完整部署门禁和 DEF-POC-07/08 均 PASS，但新增
DEF-POC-09（guacd 无可写 HOME 导致 NLA/CredSSP 失败）与 DEF-POC-10（server metadata body
注册后，client blob/end 被误送上传状态机并以 `FILE_TRANSFER_STREAM_NOT_STARTED` 杀死 tunnel）。
公司通过 `/home/guacd` tmpfs 绕行实证 DEF-POC-09；本机已用完整 socket seam 确定性复现
DEF-POC-10。FE012-04D 已完成双向 metadata 生命周期、guacd HOME 加固合同和 v0.5.3 非交付
POC 实现：server/client metadata ACK/blob/end、socket 隔离、未知流 fail-closed、真实传输回归均
已通过；guacd 仅增加 `/home/guacd` tmpfs，运行时门禁精确验证受控 `/transfer` Source 与两张网络
集合。Java default/POC 各 `79/79`、Gateway `106 passed / 4 skipped`、POC tools `45/45`，最终
Spec/Standards 复审均 PASS。v0.5.3 精确 ZIP 的 Manifest/JAR/四镜像/SOURCE/外层 SHA 与 package
validator 本机通过，但公司 Docker 29.1.3 / Compose 2.40.3 证明短语法 tmpfs 只出现在
`HostConfig.Tmpfs`，包内 runtime validator 却要求 `.Mounts` 有三项，`validate` 因
DEF-POC-11 fail-closed 停止；catalog 还缺显式 `port=3389`。v0.5.3 已更新为
`COMPANY_BLOCKED`。FE012-04E 已完成 v0.5.4 长语法 tmpfs、显式 `port=3389`、从候选 ZIP
启动精确 guacd 的真实 Docker inspect/cleanup 硬门禁以及失败不留伪成品的发布链修复。
本机 POC tools `50/50`、Gateway `106 passed / 4 skipped`、Java default/POC 各 `79/79`、
Compose/Shell/PowerShell/diff-check 通过；隔离候选的 builder、包级 validator、真实 Docker
runtime/cleanup 发布链也已实证。具体制品是否有效只以同目录 ZIP、外层 SHA、包内 SOURCE
和 Manifest 四联复核为准，Git 台账不记录动态生成状态。公司四策略/12 字段全部 PASS 前
FE012-05 继续阻断。

公司 v0.5.4 补充回传已勘误旧的 server blob/end 分流和 catalog port 结论：两项在包内已存在。
现场确认的缺陷是长语法 `/home/guacd` tmpfs 为 root:root/0755，uid 1000 不可写；同时捕获到
`body(index,"/")→ack(0)→blob→end→ack(0)→error(769)`。公司把第二成功 ACK 归因为
`FILE_TRANSFER_STREAM_NOT_STARTED`，但当前源码及包内字节码对成功 ACK 直接返回，本机精确序列也
不会抛错，因此该归因不记为已确认根因。D-090/FE-012-04F 已冻结：修复 tmpfs 真实可写性，增加
socket-scoped、有容量/TTL 上限且可被合法新流覆盖的 metadata 终态幂等和脱敏诊断，并以同一字节
`v0.5.5-rc1` 执行公司真实 Windows 5 分钟、RDPDR、BOTH 与 12 字段门禁。公司 PASS 前 FE012-05
继续阻断。

FE012-04F 已完成实现与两轮审查闭环：Java default/POC 各 `87/87`、协议公共 seam `46/46`、
Gateway `107 passed / 4 skipped`、POC tools `51/51`，真实本机 guacd uid1000 两个 tmpfs
stat/create/remove、Compose/Shell/PowerShell 和 diff-check 均通过。首轮 Manifest 版本残留、终态
方向/失败 ACK、诊断脱敏和动态台账 finding 已全部关闭；最终 Spec/Standards 均 PASS。当前只推进到
`RC_BUILD_GATES_READY`，精确 RC 四联复核和公司真实 Windows 字段仍为 `PENDING`。

公司 rc1 随后回传 `POC_RESULT=FAIL`，协议实验确认未注册 clipboard/audio 等外来伴生流被误送
文件传输状态机；D-091/FE-012-04G 修复后，rc2 证明原 tunnel 终止缺陷关闭，但又暴露上传路径、
逐流 BUSY、紧急开关字段和审计故障注入缺口。D-092/FE-012-04H 已完成 rc3 修复、诊断、本机门禁
和双轴复审，并从 SOURCE `4af238c1beb8041d53353e45b585eb52ab1cffd8` 生成
`FE-012-04-POC-NON-DELIVERY-v0.5.5-rc3.zip`（SHA-256
`ef2238ffc68ac59159fdb92b87df243f94d7f14c2d8e931856bff539aa8b81b4`）。公司真实 Guacamole 1.6/
guacd/Windows RDP/RDPDR/Compose 复验取得 11 个业务分项及 `POC_RESULT=PASS`；fresh UPLOAD_ONLY
协议上传 25 字节落盘并形成 START/COMPLETE 审计，初版 DEF-POC-16 撤销为自动化注入测试伪影。
rc3 获得字节级认定，无 rc4；FE012-04H 关闭，FE012-05 正式化任务已冻结为
`READY_FOR_IMPLEMENTATION`。原生 Guacamole 文件选择器人工 UX、正式生产接线、累计公司验收和
rollback/redeploy 仍为后续硬门禁。

并行准备：FE-011 r1 公司验证已因登录页坍缩阻断；本轮按 R2 任务书修复所有无侧栏认证状态、认证标题和
用户名输入语义，修复根 Manifest UTF-8 LF 生成与 validator 负门禁，并把尚未公司验证的 FE-009C r3 矩阵纳入
唯一累计公司说明。实际三个页面仍独立渲染，1920×1080 不是固定 CSS 宽高；浏览器渲染与 Linux JAR shell
门禁已固化并通过，4df3569 是被本轮收口提交替代的中间候选，最终冻结 SHA/镜像/Manifest/ZIP 已重新绑定；
公司累计验证、回滚和知识库/飞书同步仍待完成。

## FE-012 本机实现与发布交接（2026-09-02）

- FE012-05B/FIX-01～04 与 FE012-07 发布链已按原子提交合入本地 `main`；本次提交将包相关输入冻结。
  后续生产 JAR、linux/amd64 镜像与唯一 ZIP 只允许从该冻结 SHA 构建，不再提交影响包内容的源码或文档。
  全局/租约取消作用域、单调版本、代际证明、CONNECTED TTL、同 socket 新旧传输隔离、生产 JAR 元数据和
  回滚输入摘要均已完成本机回归。
- 主代理第七轮 Spec/Standards 双轴复审：`P0=0 / P1=0 / P2=0`，无新增 smell。旧 FE-009 validator
  真实源码树误报已修复，白名单仅放行非引号 `setting(*_PROPERTY|*_ENV)` 解析器引用；完整
  `test-fe009-validator.ps1`（含硬编码开放括号负向）为 `RESULT: PASS`。
- FE012 公司执行唯一入口已新增 `docs/development/FE-012-公司累计试用执行手册.md`。FE012-07 专用
  builder/validator/合同测试已通过；生产 JAR、离线镜像、唯一 ZIP 与外层 SHA 将在本次冻结 SHA 上重建，
  交付状态在制品生成前保持 `PACKAGE_PENDING`，公司浏览器、真实 RDP 文件选择器、审计/清理和
  rollback/redeploy 保持 `COMPANY_PENDING`。

## FE-012-08 申请前刷新前端门禁缺陷（2026-09-02）

- 公司/本机复盘确认：过期 Proxmox 快照返回 `requestable=false + VM_EXTERNAL_STATUS_UNSAFE` 时，
  `HospitalDetail.vue` 将其统一映射为“暂不可用”并禁用申请按钮，后端按需刷新因此无法触发。
- 修复范围已冻结为单一前端门禁任务 `docs/tasks/FE-012-08-申请前刷新前端门禁修复.md`：仅允许该
  可重试外部状态打开现有申请弹窗，其他配置错误、离线、占用和未知状态继续 fail-closed；不修改后端
  刷新语义，不安排其他优化。
- FE012-08 已由本地 `main` 提交 `b4ae5f4` 完成：仅在 `ENABLED + VM_EXTERNAL_STATUS_UNSAFE` 时将医院详情页
  申请按钮置为可点击并提示“申请时自动刷新状态”；配置错误、离线、占用、停用和未知状态继续禁用，后端
  409/fail-closed 语义未变。定向/全量前端测试、类型检查、Lint 和目标文件格式检查通过；全仓格式检查仍有
  4 个既有未触碰文件的基线问题。
- `FE-012-remote-ops-v0.9.0-r1.zip` 在重新冻结前仍为 `PACKAGE_SUPERSEDED`；本轮不生成 ZIP/JAR/镜像，
  不安排其他修复，公司补验保持 `PENDING`。

## FE-012-09 v0.9.0-r1 公司阻断修复（2026-09-02）

- 公司 `v0.9.0-r1` 干净基线累计验证判定为 `COMPANY_FAIL`：部署/浏览器/资源/到期/复用矩阵通过，
  但 transfer-status HTTP 模型错配使文件传输整体 BLOCKED；terminal disconnect 在 revoked predecessor
  缺失或 MySQL event lock 冲突时被永久拒绝，造成 `RELEASING`/`IN_USE`/`CLEANUP_REQUIRED` 残留。
- 本机已最小复现 Pydantic 基类→子类 ValidationError、revoked terminal disconnect 的
  `409 REVOKED_EVENT_ORDER`，并确认 `NEW_SESSION_AFTER_DISCONNECT` 被 Gateway schema 拒绝。现有 service
  层测试仍通过，说明缺少 HTTP/SQL/Java 真实 seam 回归。
- `docs/tasks/FE-012-09-v0.9.0-r1公司阻断修复与终态事件可靠性收口.md` 已冻结：统一修复 transfer-status
  route、terminal event durable intake/lock retry 和 revoke reason；FE-012-08 只作携带回归。不得宽泛放开
  revoked/cross-lease 门禁，不得伪造 disconnect witness。
- FE012-09 已于 2026-09-03 完成本机实现、五轮收敛复审和主线集成，代码 HEAD `462cbd7`。HTTP route、
  terminal disconnect 精确身份/终态围栏、MySQL lock retry、Java 有界重试与 reason 合同均已闭环；最终
  Spec/Standards 为 `P0=0 / P1=0 / P2=0`。
- 本机 Gateway `144 passed, 5 skipped`、backend `369 passed, 14 skipped`、前端 `155 passed`，Java 两个
  profile 与 MySQL 8.4 真实门禁 PASS。全仓静态检查仅保留固定点已有历史债，受影响文件无新增问题。
- 截至 FE012-09 本机关闭时尚未生成 `v0.9.0-r2`；r1 继续 `COMPANY_FAIL/PACKAGE_SUPERSEDED`，当时新实现为
  `PACKAGE_PENDING / COMPANY_PENDING`。后续 r2 实际状态以下一节为准。

## FE-012 v0.9.0-r2 公司验证与 FE012-10（2026-09-03）

- 唯一 r2 已从冻结提交 `543232f6502fe15d15a639b05a90378e654c3d04` 生成，外层 SHA-256 为
  `fa71942daa73e6465cd52f98c305c2aabe61810425ace14574bf8dff0f394462`，Manifest 321/321；公司
  preflight/load/deploy/status/validate 和 11 容器健康通过。
- 公司已现场确认 FE012-09 的 transfer-status、terminal disconnect/release、revoke reason，以及 FE012-08
  申请时自动刷新修复成立；租约释放后测试实例均回到 `AVAILABLE/READY`。
- 文件传输继续 `BLOCKED`：公司最小差异补验已证明 RDPDR 1.13 协商、`\\tsclient` 根、drive-path、
  guacd 挂载和目录权限正常，并观察到硬编码中文共享名损坏/截断及 filesystem open 失败；结论为
  `EVIDENCE_SUFFICIENT_FOR_DEVELOPMENT`。中文盘名兼容性是首要、可证伪假设，尚未写成已确认根因。
- 已在源码与真实 Gateway service seam 确认扩展把可复用 Guacamole `stream=0` 当作业务 `transfer_id`，
  同租约第二次传输先在 Gateway 触发 `EVENT_PAYLOAD_CONFLICT`，后端还会触发全局
  `TRANSFER_ID_REUSED`。`FOREIGN_OR_LATE_STREAM_DROPPED` 暂作为 audit start 失败的下游症状，不立第二根因。
- `docs/tasks/FE-012-10-v0.9.0-r2文件传输身份冲突与协议回归收口.md` 已冻结为单一开发任务：每个新传输
  生成全局唯一业务 ID 并贯穿生命周期，Guacamole stream 只作 socket-local 路由；保留所有唯一约束和
  fail-closed 门禁。FE012-10 已在 `c18ea99c…` 完成主线集成；现有 r2 包不修改、不再用于后续验证，
  下一包必须重新冻结并且不把本机诊断写成公司 PASS。
- r1 未曾获得公司批准，不能作为“上一批准包”；当前 `ROLLBACK_TARGET=BLOCKED`，除非公司提供另一精确
  已批准且数据库兼容的目标包。
- FE012-10 的旧基线 RED fixture、F10-08 三层 terminal/audit 配对和 F10-03 HTTP retry 证据已版本化；
  主线实现仍等待公司真实运行栈验证。
- `docs/tasks/FE-012-11-v0.9.0-r3-RDPDR共享名兼容性修复.md` 已冻结：仅把生产协议盘名跨后端、Gateway、
  Java 统一为 `RemoteOps-Files`，保持路径、权限、方向、审计和拓扑不变；本地只证明合同，最终根因由
  公司 `\\tsclient` open/read/write 单变量对照判定。若 ASCII 名完整但仍不可读写，立即停止并转 RDPDR
  设备级诊断，不继续猜改。
- FE012-11 已在 `eba1b75`、`358bd5c`、`6d2902f` 完成生产协议盘名 ASCII 化、跨层 HTTP fail-closed
  合同和回归测试，Spec/Standards 均 PASS，已快进合并本地 `main`（集成 SHA `6d2902ff…`）。真实
  Windows `\\tsclient` open/read/write、方向拒绝、审计、清理和 rollback 仍待新候选包公司验证。
- FE012-12 已冻结 r3 发布合同：builder/validator 仅接受 `0.9.0-r3`，只能写入独立
  `artifacts/fe012-r3/`；唯一公司手册逐行强制八个 FE012-10/11 现场字段并固定
  `ROLLBACK_TARGET=BLOCKED`。公司真实 RDPDR、传输、审计、清理和 rollback 结果仍为 `COMPANY_PENDING`。

## 已完成

- 明确产品定位、MVP边界和10家医院试点范围。
- 形成 V0.2 产品、架构、调度、集成、安全和验收文档。
- V1业务数据库已按D-020/ADR-0025确定为MySQL 8.4 LTS；Guacamole POC独立MySQL 8.0暂时保留。
- 当前主会话确定为项目经理/产品负责人会话。
- 按D-031启动INT-004：首版先提供本地账号密码登录和后台用户管理；飞书OAuth真实登录、域账号登录延期，不改变飞书医院主数据同步。
- 建立路线图、待办、决策和风险管理机制。
- 已初始化 Git `main` 分支、项目级 Codex 协作约束和首次基线提交。
- 已生成基础设施与网络 POC 任务书及信息收集模板。
- 公司机房物理机已安装Proxmox。
- Proxmox上已创建1台Ubuntu 24.04 VM和10台Windows 10 VM。
- 基础网络可用。
- 已确认环境分工：个人电脑本地开发，公司工作机受控执行，Proxmox承载POC环境。
- 已确认个人电脑到公司工作机采用受控文件传输，交付物使用版本化ZIP和SHA-256校验。
- 个人电脑已安装并验证Docker Desktop 4.84.0、Docker Engine 29.7.2、Buildx 0.35.0、WSL2/Linux containers和`linux/amd64`构建能力；仅用于脱敏代码的镜像构建与本地验证。
- 已确认Ubuntu 24.04管理VM最小组件清单；Guacamole、guacd和MySQL均采用离线容器镜像。
- 已形成Phase 0至V1全量组件、离线准备和黄金镜像规划。
- Ubuntu 24.04上的Guacamole、guacd和MySQL离线部署已通过。
- 两台Windows浏览器RDP、管理员/普通用户隔离、剪贴板、分辨率、键盘、中文输入、断线重连和会话保持已通过。
- D-015文件传输四种策略、每连接随机目录隔离及测试材料清理已通过。
- 已按ADR-0023完成PVE可信上游及Ubuntu/Windows持续时间同步。
- 时间同步持续源、24小时、重启、暂停恢复和完整预检均已通过，R-015关闭。
- 至少一家代表性医院VPN→Web堡垒机链路已通过。
- Phase 0最终报告已形成，D-024批准以`PASS WITH FOLLOW-UP`退出。
- 已建立个人飞书“远程管理平台”知识库和`docs/knowledge-base/` Git镜像，按D-022执行里程碑同步。
- FE-008 Phase 3 试点准备模板已建立：十家站点准入清单、T1/T2/T3 固定任务脚本、培训提纲、指标/聚合采集与问题回传模板、版本边界和回滚记录模板；公司已按固定手册完成 10 家固定模式站点试用。
- FE-008 的 FE008-03A 管理员看板筛选切片已完成本机实现：医院名称、用户、日期范围筛选、清空、分页/URL 恢复、受控选项校验、popstate/日期防注入和日期校验；Frontend 14 files / 101 tests、typecheck、lint、format、build 通过，公司管理员浏览器矩阵已 PASS。
- FE-008-01/02 已完成本机收口：九类页面/三类角色 UX 审计与 P0/P1 清单、方案 A/B 原型对照已归档；公司浏览器基线 8 项和 10 家固定模式试用已取得脱敏 PASS。
- FE-008 v0.6.0-r1 公司验收凭证：Package SHA `50c1c07b…a96b80`、Source Commit `6aeec4fc5302579444ebe057f471d6b1253714ee`、五联门禁、浏览器 8 项、PILOT（10 家、100% 成功、满意度 5/5、无协助）均 PASS。`ROLLBACK_REDEPLOY` 本轮因无失败未触发，保持 `PENDING`；用户管理权限专项不属于本轮阻塞，后续如需继续单列任务。

## Phase 1已完成（本地基础能力）

- DEV-001前后端基础工程已通过项目经理代码审查并合入`main`：Vue 3、FastAPI、MySQL 8.4配置、Alembic迁移及测试基线已建立；精确新总包已在公司Ubuntu完成默认命令验收。
- 已发现并纠正r3交付包未覆盖Ubuntu 24.04执行端的问题；r4已加入Ubuntu执行手册、前置检查和MySQL 8.4运行时验收脚本。
- DEV-001-IMG已登记：公司Ubuntu不下载镜像，需从独立Docker构建环境离线交付`linux/amd64`镜像包后再执行DEV-001-DB。
- DEV-001-IMG个人Docker构建、`linux/amd64`镜像导出、Manifest/SHA/revision校验已完成；公司Ubuntu导入和运行验收已完成。
- DEV-001-PKG已生成修复后的单一总交付ZIP，包内直接包含代码、根级`deploy/`、离线镜像TAR、Manifest/SHA、源码绑定和公司交付说明；公司工作机不再接收多个最终压缩包。
- DEV-001-DEPLOY统一入口已完成并纳入总包：`ubuntu-deploy.sh`在Compose检查时显式展开`validation` profile，但启动目标仍只有MySQL；`validate`才执行迁移、回滚和备份恢复。精确新包已在公司Ubuntu按默认命令复验通过。
- DEV-002数据库领域模型开发已完成并合入`main`（`50642d3`）：Alembic revision `20260731_0002`，包含9张核心表、UUID `BINARY(16)`、固定/池化归属约束、租约占用槽位约束和审计模型；本地 Docker MySQL 8.4 已通过表属性、外键、索引、UTC、双连接并发、迁移往返和备份恢复检查。
- DEV-002最终单一交付包为 `DEV-002-MySQL84-runtime-v0.2.0-r4.zip`；源码、镜像和Manifest绑定主线 `de0cc7b`，外层SHA为 `7ff68636ef9ae0d167d2fabde2101f731be45be2d638c2abe2577e72f0b7a7d9`。
- 用户确认 r4 已在公司 Ubuntu 完成真实 MySQL 8.4 迁移、回滚、并发约束和备份恢复验收；DEV-002 技术验收通过，R-019 已关闭。原始运行数据不回传个人仓库，仅保留脱敏结论。
- 2026-07-31已完成公司Ubuntu Docker Hub网络检查：DNS可解析，但Registry HTTPS被重置、Auth HTTPS超时；在线拉取方案确认不可用，记录见`docs/development/DEV-001-IMG-network-check-20260731.md`。
- DEV-001已最终验收；旧包曾使用一次性`COMPOSE_PROFILES=validation` workaround，修复后的精确新包已无需该变量并通过默认`deploy`和`validate`。
- DEV-002关闭后已完成 P1 基础能力批次：INT-002已完成公司 Ubuntu 真实 Base 同步，INT-001真实OAuth按D-031延期，FE-001与INT-003本地实现完成，QA-001本地质量基线转为P2门禁；本批不进入 Proxmox/Guacamole 工作空间闭环。
- INT-001 已完成本地实现并合入 `main`（`770d07f`）：OAuth provider、state 校验、用户幂等映射、禁用用户拒绝、服务端会话、登出、审计和脱敏测试已完成；本地门禁为 25 passed、6 skipped。按D-031，真实OAuth登录延期，首版先使用本地账号，个人电脑可继续使用Fake provider验证OAuth架构。
- INT-002 已完成本地实现并合入 `main`（`b7ea038`、`7707f4b`、`7a8bdf1`），并于2026-08-01完成公司 Ubuntu 受控联调：飞书 Base 全量读取4373条，首次新增4373条，重复同步更新4373条，失败均为0，状态均为 `SUCCEEDED`；主线门禁为36 passed、6 skipped，Ruff和mypy通过。按D-030，首版保留真实Base同步，sync-worker启动即执行并每小时执行，不提供需要登录的手动同步入口。
- INT-003 已完成本地实现并合入 `main`（`f0d0b44`、`ce84493`）：远程环境详情、列表、管理员创建/修改、同步缓存边界、状态过滤、审计、敏感字段不回显和并发写入校验已完成；主线门禁为44 passed、6 skipped，Ruff、format和mypy通过。
- FE-001 已完成本地实现并合入 `main`（`cbbc6a0`、`89c3f9b`、`bdad8b5`、`17ff6ad`）：医院目录、详情、管理员扩展配置、分页错误恢复、401会话处理及PATCH契约回验已完成；主线门禁为17 tests passed，typecheck、lint和build通过。真实飞书配置、公司环境联调仍待验证。
- QA-001 已完成本地质量基线并合入 `main`（`5d906b5`）：状态枚举、租约时间/占用槽位保护、现有认证/同步/远程环境门禁矩阵和运行手册已建立；主线门禁为48 passed、6 skipped，Ruff、format和mypy通过；个人电脑 Docker MySQL 8.4 运行时探针追加验证为6 passed。公司Ubuntu双连接竞争和Phase 2租约 API转为P2门禁，QA-001保留FOLLOW_UP。
- 最新 QA-001 历史验证包发现严重交付缺陷：Windows 打包后的 Ubuntu Shell 脚本为 CRLF，导致入口报 `set: pipefail`；随后旧 r6/旧 r7 的 Compose YAML 同样为 CRLF，导致隔离校验误判；这些历史包均作废。提交`8fd0fb6`已扩展打包器和最终包门禁覆盖全部部署文本；r8已在公司Ubuntu完成部署、验证和状态检查。由于之后新增了项目台账提交，按发布门禁重新生成最终r9包，R-022关闭。
- 准备10家试点医院兼容矩阵和正式上架网络复验资料。
- 跟踪正式上架换IP后的网络准入、热点医院验证及全量Windows授权。

## Phase 1当前接口状态

- INT-003 与 FE-001 的本地前后端契约已完成回验：详情返回脱敏 `remote_environments`，普通用户仅见已启用环境，管理员可维护扩展配置，PATCH 不携带 `hospital_id`。

## 下一步

1. 保留 FE-008 v0.6.0-r1 作为固定基线，不因本次验收凭证提交重打包；后续代码或包内执行内容变化才重新冻结/组包。
2. 将 10 家固定模式试点的聚合指标和问题清单作为 Phase 3 评估输入，形成是否扩展到 100 家的独立决策；不把 dedicated-instance 结果外推为 POOL 模式已验收。
3. FE-009A 范围和 ADR-0058/0060/0061 已冻结：资源/API→多连接 catalog→POOL 复用→管理员页面、到期扫描/RELEASING 安全收口和重连撤销代际均已完成本机实现；`v0.7.0-r2` 独立受控试点 builder/validator/PS5.1 合同已纳入冻结范围，包级有效性以冻结 SHA 和包内证据判定。
4. FE-010 范围和 ADR-0059 保留为后续设计，但因 Guacamole 同连接 join/控制交接 POC 架构阻断延期为 `deferred / POC_BLOCKED`；不进入 FE-009 包、不修改 FE-009 运行代码。FE-010 重新启动必须另行解除 POC 阻断并复核发布边界。
5. `ROLLBACK_REDEPLOY` 因本轮无失败保持 `PENDING`；如要关闭该证据，另安排一次受控演练并使用独立回传，不伪造本轮结果。
6. 用户管理权限另行立项，不作为本轮 FE-008 的阻塞条件；正式网络准入、P2-002、证书例外和其他独立 FOLLOW_UP 仍按各自台账跟踪。
7. FE-011 r1 已因公司登录页坍缩和根 Manifest CRLF 失败；R2 已完成全量本机门禁、持久浏览器渲染门禁、
   Linux JAR shell 门禁、双轴复审、发布冻结和组包。4df3569 中间候选已被本轮收口提交及最终 r2 三件套
   替代；公司累计验证仍待执行。不得把 FE-010 或新的运行时语义混入 FE-011；FE-009C 仅作为既有冻结能力
   的累计现场验证入口。
8. FE012-04D v0.5.3 已因 DEF-POC-11 在公司 runtime validate 阶段阻断；FE012-04E 源码、
   本机门禁、发布链实证与双轴审查已完成。v0.5.4 制品有效性只由四联复核判定；
   不得复用 v0.5.3 目录、network、volume、catalog 或现场绕行。

本轮验证安排已固化到 `docs/development/P2-CONTROLLED-VALIDATION-PLAN.md`，执行顺序为：交付包/数据库 → Proxmox只读状态 → Guacamole会话闭环。当前默认 Guacamole provider 未接入受控 gateway 时必须保持 fail-closed，不能把无配置或 Fake 结果写成真实连接通过。

## 当前阻塞

Phase 3 固定模式试点无立即阻塞；以下正式联调和独立 FOLLOW_UP 仍需按各自台账处理：


- FE-011 r1 公司回传确认登录页在多个桌面视口坍缩为不可用表单，且根 Manifest 为 CRLF；r2 已完成代码/合同修复、
  全量本机门禁、持久浏览器渲染门禁、Linux JAR shell 门禁、双轴审查和冻结组包。4df3569 是被本轮收口提交替代的
  中间候选；公司累计 FE-009C/FE-011 浏览器、运行时、代表用户和回滚验证仍待完成。r3 是未验收候选，不是批准回滚包。
- FE-009A 本机实现与发布合同已完成，状态为 `LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING`；公司现场证据保持 PENDING，FE-008-DEF-01 与重连释放固定序列需用 `v0.7.0-r2` 独立包复验。包级有效性以冻结 SHA、包内 SOURCE-COMMIT、MANIFEST-SHA256、JAR/image SHA 和 validator 结果判定。
- FE-010 因 Guacamole 同连接 join、服务端只读、五秒独占控制交接 POC 架构阻断保持 `deferred / POC_BLOCKED`；不进入 FE-009 包、不修改 FE-009 运行代码。
- Ubuntu与Windows VM的管理地址、访问方式由执行人员安全获取，不写入Git。
- 正式上架换IP后的NTP、RDP、Guacamole和网络权限复验。
- 热点医院链路以及代表性医院30分钟/2小时/8小时稳定性验证。
- 全部目标Windows工作空间的版本生命周期和授权盘点。
- P2-001 公司 Ubuntu MySQL 8.4 运行时双连接竞争、迁移回归和状态检查已由用户回传 PASS；原始运行日志不回传个人仓库，保留脱敏结论和包绑定信息。
- P2-002 本地只读实现及容器 CA 注入修复已合入主线 `331aabd`、`eb07c5c`；公司 Ubuntu 尚未取得容器内 CA/TLS、Proxmox Token、真实单 VM 刷新和快照写入的 Phase 2 现场证据，任务保持 `FOLLOW_UP`。
- 历史记录：当时主线 `mypy backend/app` 曾有两个既有基线类型错误（`app/core/config.py` 的 `Settings` 构造、`app/api/sync.py` 的响应类型）；FE-005 当前冻结基线的 `mypy app` 已通过。
- 历史 P2-003 r5～r9 已按各自源码变化作废；r10已完成并继续作为历史验收证据，不得与 FE-004 r4 混用。
- 首版认证边界已按D-031更新：本地账号密码登录为首版可用入口；飞书OAuth真实登录和域账号登录延期；真实Base同步仍为首版受控验收范围。

## Phase 2历史推进记录

- 2026-08-11 FE-002/P2-004/FE-003 本机实现和审查完成，当前基线为 `1d863f0`：前端 47 tests、typecheck/lint/format/build 全部 PASS；后端 200 passed/11 skipped，Ruff、format、mypy 全部 PASS。三项均为 `LOCAL_DONE / COMPANY_PENDING`，交付状态为 `PACKAGE_PENDING`。
- 2026-08-11 FE-004A/B 本机实现、合并和双轴审查完成，当前代码基线为 `86711dd`：后端 216 passed/11 skipped、Gateway 52 passed/1 skipped、前端 60 passed，Java Maven、Ruff、mypy、typecheck、lint、format、build 均 PASS。DEF-1～DEF-4、UX-1～UX-10及普通/强制释放的Gateway→Guacamole断开闭环已纳入；状态为 `LOCAL_DONE / COMPANY_PENDING`，本记录提交后只生成一个绑定最终 SHA 的 r2。
- 2026-08-11 FE-004 本机实现和交付边界已完成：ADR-0047/D-057冻结专用`remote-ops/frontend`不可变镜像、`frontend-ingress`单网络和Nginx同源`/`代理；Compose、preflight、validate、镜像/Manifest/SHA组包链、旧六镜像兼容路径、PowerShell 5.1/Bash/LF/静态负向门禁和公司执行手册均通过。包版本为 `FE-004-remote-ops-v0.4.0-r1.zip`；本记录提交即新的冻结基线，唯一包必须以该基线生成，并由包内 `SOURCE-COMMIT.txt`、八镜像 Manifest、JAR 和外层 `.zip.sha256` 共同绑定。公司 Ubuntu、Nginx、浏览器和回滚证据仍为 `COMPANY_PENDING`，旧候选包不得使用。
- 2026-08-11 FE-004 r1 公司报告已审查：包/SHA/源码绑定、部署门禁、同源路由及正式 Vue→API→Gateway→Guacamole→RDP 核心闭环 PASS；但 API 时间缺少 UTC 标识导致多个页面显示偏差，rollback/redeploy 为 NOT_EXECUTED，且完整管理/权限/SPA/EXPLAIN 验收没有逐项证据。按 D-058 状态校准为 `CORE_FLOW_PASS / FOLLOW_UP_REQUIRED`，新增 FE-004A 和 R-052/R-053；原始报告仅保留在 `evidence/local-only`，飞书待同步。
- 2026-08-11 r1预补测更新报告已审查：PV-01～04、06～09、MySQL EXPLAIN、rollback/redeploy通过；PV-05/PV-08发现force-release后RELEASING未闭环且RDP仍可操作，PV-10确认UTC时间缺失，另发现Feishu区域option ID显示。UX-1～UX-10全部纳入D-059/FE-004B；r2状态保持 `PACKAGE_PENDING`，原始报告仅保留在`evidence/local-only`。

- 2026-08-11前端范围复盘确认：当前Vue前端只实现本地登录/首次改密、医院目录/详情、远程环境管理和同步状态；P2-003E受控页不是正式产品前端，r10 Compose/Nginx也未部署Vue根页。已新建FE-002、P2-004、FE-003、FE-004任务书，只在四项范围冻结后生成新的唯一交付包。
- P2-001 工作空间调度与租约闭环已实现并合入主线，合并提交为 `c76b985`；范围包括工作空间状态机、固定/池化候选选择、租约获取/续用/主动释放/管理员强制释放、断线宽限、脱敏审计、持久化幂等和 AVAILABLE 实例孤立活跃会话保护。
- P2-001 本地门禁已通过：定向测试 19 passed；全量后端测试 65 passed、7 skipped；Ruff 和格式检查通过。2026-08-01用户回传 DEV-002 修复包 v0.3.0-r2 在公司 Ubuntu 上 `validate` 与 `status` 均为 PASS，覆盖 MySQL 8.4 迁移回归、运行时并发/约束和状态检查；P2-001 关闭为 DONE。
- P2-001 已完成公司 Ubuntu MySQL 8.4 运行时门禁；Proxmox 和 Guacamole 真实适配器属于后续 P2-002/P2-003，不在本任务中静默混入。
- P2-002 保留 FOLLOW_UP：仅最近 RUNNING 快照允许新分配；公司 Proxmox 只读 Token、TLS/网络和真实单 VM 刷新尚未验证。
- P2-003按D-034拆分后，Gateway、生产扩展和运行时门禁的既有本机实现继续复用。P2-003F已补齐真实Feishu同步、guacd→Windows RDP、浏览器HTTPS ingress、空库Fixture、精确readiness gate及cookie-only handoff合同；D-041/D-042和ADR-0041已接受，P2-003E前置阻塞解除并转为`IN_PROGRESS`。公司现场证据前，P2-003整体仍不得关闭。
- P2-003A～D本机范围曾冻结并生成唯一交付候选，但公司 Ubuntu 运行揭示 API/Gateway 实际宿主端口未监听、gateway-migrate Secret 不完整、guac-schema 初始化权限不足和验证器解析/实际端口门禁不足；候选包及现场临时修改均不再作为正式证据。修复范围已登记为 ADR-0038/D-038。2026-08-07在个人 Docker Desktop 使用全新 Compose project、全新五个命名卷和按最新 entrypoint 重建的 API/Gateway 镜像完成真实容器回归：两套迁移与 `guac-schema` 成功、三入口网络 options/单成员、回环 HostPort、宿主及容器内 TLS 健康检查均通过；随后在公司 Ubuntu 发现 r3 校验脚本对扩展网络成员的空行误报，已由 `a8ae04c` 修复并加入静态回归门禁。上述证据仅证明本机运行时修复，不等同公司 Ubuntu validate 或 IT 无外联证据；需按最新提交重建唯一正式包，P2-003E仍保持阻断。
- 2026-08-07 P2-003E现场准备发现当前 P2-003的独立`app-mysql`中没有医院、远程环境或工作空间实例，且原Compose无法满足真实飞书同步与guacd→Windows RDP，浏览器直接打开Guacamole也不证明受控Gateway路径。D-040/R-032保留；新增D-041/R-033和P2-003F。P2-003F完成前，P2-003E不得标记现场通过或生成正式包。
- 2026-08-08 P2-003F 本机累计修复已通过项目经理复审：readiness gate 精确绑定
  catalog/Fixture 状态摘要，catalog ID 限制为安全字符集且原子替换后强制 Guacamole-only
  reload，`validate` 使用独立 tmpfs MySQL 8.4 从空库迁移并由生产 CLI 证明 fail closed。
  最终累计规格与规范双轴审查均PASS；本机静态/负向门禁、后端165 passed/11 skipped、
  Gateway 29 passed/1 skipped、当前源码Java `clean test package`、Backend与Gateway真实临时
  MySQL 8.4门禁均通过。P2-003F五项公司验证缺陷已完成本机统一集成；公司验证、唯一最终包、
  公司Ubuntu、IT证据和真实Guacamole闭环仍为PENDING，由P2-003E继续执行。
- 2026-08-10 P2-003F 缺陷 #4：公司脱敏证据确认 Ubuntu 主机到 Proxmox TCP 可达，
  但 API 容器无 Proxmox 出口网络而 refresh 超时。本机已增加仅 API 成员的独立
  `proxmox-egress`（非 internal bridge、masquerade=true、ICC=false），并补齐
  Compose/preflight/静态/负向/runtime 元数据门禁和独立 Proxmox egress 证据变量。
  当前记录为“本机修复完成、公司 Ubuntu/IT 验证待定”；不改变 P2-003E 的待验证状态，
  不把 Docker 成员检查写成主机防火墙 allowlist 通过。
- 2026-08-08 P2-003G解决冻结后Docker Hub无法取得Python基础镜像的发布阻断：默认在线
  Dockerfile保持不变；显式离线继承路径已用可追溯历史API/Gateway基线完成真实断网重建，
  当前依赖specifier、`pip check`、tracked源码/迁移/入口集合与哈希、import来源、
  linux/amd64、镜像labels、六个TAR和Manifest/SHA均通过本机门禁。D-043/ADR-0042已接受，
  R-035降为MITIGATED；正式包状态保持 `PACKAGE_PENDING`，仍必须绑定最终冻结提交唯一生成。
- P2-003G现为本机开发`DONE`。历史r7/r8镜像物料已失效；r9曾完成公司功能验证但存在包外修改和标签漂移，不能作为洁净交付。下一有效候选必须绑定P2-003K完成后的最新冻结提交并生成唯一r10。
- 2026-08-10 P2-003F缺陷#2完成本机修复：`.env.example` 使用保留占位符，Compose、preflight、Backend/Gateway controlled config 和静态/负向测试均要求三项浏览器 origin 为同一个单一、无路径 HTTPS origin；空值、HTTP、路径、占位符和漂移均 fail closed。公司批准 origin、证书 SAN、Nginx 和真实 browser handoff 仍由P2-003E待验证，R-037保持OPEN。
- 2026-08-10 P2-003F五项缺陷统一集成完成：保留 admin-cli TTY/bootstrap-admin 防误用、Origin 三变量 HTTPS 一致性门禁、sync-now runtime-env helper、OPERATOR `name` 字段和 API 独立 Proxmox egress；相关 PowerShell 5.1、Bash、Backend/Gateway、Origin、负向和静态门禁在本机通过。首次 Docker daemon 检查不可用；随后仅执行只读 Compose config，未执行真实 Compose/runtime 网络回归；公司现场验证仍为 PENDING。
- 2026-08-10 r6 公司 Ubuntu 回传报告已核对：包 SHA 与源码 SHA 均匹配，preflight/load-images/deploy/status/validate 及 §2～§6、§8 通过；§7 Guacamole 自动 SSO 为 `PARTIAL`，并列出 9 个新问题。已创建 P2-003H 统一修复任务；其中 helper/Nginx 缺失判断需先核对现场版本漂移，不能把临时修改直接当作源码缺陷。
- 2026-08-10 P2-003H 本机实现已完成：Backend 179 passed/11 skipped、Gateway 41 passed/1 skipped；PVE URL HTTPS `/api2/json`、API 独立 egress/默认路由、容器内 PVE 只读 GET、Guacamole Secret 降权包装器、Gateway revoke reason 和 ticket TTL 已纳入静态/负向/Compose/Bash/PowerShell 门禁。该结果仅为个人电脑本机证据；P2-003E公司 Ubuntu/PVE/Guacamole 仍为 `PENDING_COMPANY_REVALIDATION`。
- 2026-08-10 生成 P2-003 包前发现 Windows PowerShell 将离线重建容器脚本按 CRLF 传递，导致 `cd /\r` 解析失败；已在打包器加入 LF 归一化和静态回归门禁，并已在最终 r7 重建中复核。公司现场仍为 PENDING。
- 2026-08-10 组包时发现本机受控脱敏 `evidence/` 被错误视为待提交变更；已将其加入“本地保留、不得进入 ZIP”的打包白名单，并补充 PowerShell 5.1 回归门禁。
- 2026-08-10 公司 r7 回传确认核心链路通过（launch/redeem/handoff/Guacamole SSO/guacd连接尝试/lease状态机），但列出三个交付包缺陷：preflight `gw_priority` 渲染解析、Guacamole `MYSQL_PASSWORD` 子进程环境和 Gateway extension events 409；Windows VM 自签名证书为公司配置跟进。已创建 P2-003I；由于产生新源码提交，r7 镜像/Manifest/JAR/ZIP全部失效，完成修复、复审和台账冻结后才生成唯一 r8 包。
- 2026-08-10 r8 公司复验补充发现：`api_gateway_priority` 已识别 Compose 渲染的 `{}`，但 `has_service_network` 仍拒绝 `app-db: {}`，`preflight` 需要现场临时修改正则才能通过。该问题属于 P2-003I 同一网络解析合同的遗漏，已补红绿回归并修复；r8 镜像/Manifest/JAR/ZIP全部失效，完成台账冻结后必须生成唯一 r9 包。不得把临时现场修改作为源码证据。
- 2026-08-10 r8 公司完整报告结论为 `PARTIAL PASS`：部署、同步、PVE、readiness、browser redeem/handoff 和 Guacamole 数据库认证通过，extension redeem 返回409且RDP未到达。本机 SQL/HTTP 回归证明一致 catalog 摘要返回200，变更后返回 `GUACAMOLE_CATALOG_BINDING_MISMATCH` 409；结合现场在 gate 后加入证书参数，按 D-053/ADR-0045 保留 fail-closed，并新增运行 Guacamole catalog 与主机 catalog 一致性门禁。P2-003E仍待 r9 公司复验。
- 2026-08-10 r9 公司回传确认从API launch、Gateway redeem/handoff、Guacamole SSO、extension events到RDP连接、租约释放的核心链路已通过；但现场使用了包外allowlist/脚本挂载、手工镜像tag和`ignore-cert=true`，因此结论为`PASS WITH EXCEPTION`，不得写成洁净包验收完成。
- 2026-08-10 接受D-054/ADR-0046：短期仅对公司内网指定脱敏Windows测试VM、TEST/DEDICATED环境和最小权限账号允许`ignore-cert=true`，必须保持`security=nla`；医院、预生产和生产仍禁止。该例外须由P2-003K正式固化并在r10洁净复验，不允许继续现场修改源码或挂载补丁。
- 2026-08-11 公司回传 r10 脱敏报告及补验报告已审查：包 SHA/冻结提交匹配，preflight/load-images/deploy/status/validate、同步、PVE、readiness、API/Gateway/Guacamole/RDP、事件、release/force-release、错误请求拒绝、Gateway 超时/TLS/重启、rollback/redeploy 全部 PASS；无包外修改。P2-003E/P2-003K 验收完成。Windows 测试 VM 的 `ignore-cert=true` 仍按 D-054 保留为受控例外，R-045/R-048 不关闭。
- 2026-08-11 FE-004 r2 公司补验结论为 `FAIL`：部署/源码绑定和核心链路通过，但 revoke-worker 无可见消费证据、RDP 主动断开未闭环、区域仍显示 option ID，extension events 被报告为全部409。已创建 FE-004C；本机修复和 UX-11 完成前不得生成或传输 r3。409 必须以固定错误码和新鲜 ticket 顺序诊断，不得放宽 fail-closed 校验。

## FE-004D 历史状态（2026-08-11，已被 FE-007D 接续）

r3 公司补验已通过部署门禁和首次连接，但 DEF-2/3/5/6、Lookup 区域显示和 UX-12 仍失败；r3 仅保留为失败历史证据。FE-004D 已修复 Gateway 事务中的 browser session 失效、真实 Listener 首次轮询注册、释放后新 lease/新 session 连接、Lookup 元数据映射和成功申请弹窗关闭。

本机门禁：Backend 231 passed/11 skipped；Gateway 56 passed/2 skipped；Frontend 64 passed；Ruff、format、mypy、typecheck、lint、build、Java Maven、MySQL 8.4 生命周期探针和部署静态/负向门禁均 PASS。当前状态为 `LOCAL_DONE / COMPANY_PENDING`。

该状态仅是 FE-004D 的历史本机结论。FE-005/FE-007/FE-007A/FE-007B/FE-007C 后续源码提交使 r4～r9 物料全部失效，不得继续部署；当前唯一入口是与冻结 SHA、镜像 Manifest、JAR 和外层 SHA 绑定的 FE-005/r10，待 FE-007D 门禁完成后生成。

## FE-005 当前权威状态（2026-08-11）

FE-005 已完成范围确认、红测、实现和本机门禁：医院同步不再读取或解析区域，历史 `hospitals.region` 保留但不覆盖；API 和正式前端仅按医院名称包含搜索，唯一标识仅作只读消歧；目录、详情和同步管理页不再展示区域。旧 `.env` 的 `region` 映射键兼容加载但忽略，新模板不包含该键。

后端 212 passed/11 skipped，前端 67 passed，Ruff、format、mypy、typecheck、lint、build、PowerShell 5.1 静态合同和 diff-check 均通过；该记录是 FE-005 历史本机结论，当前补验由 FE-007E 接续。r4～r10 物料均因后续源码变化或公司阶段推进作历史证据；公司补验必须使用 FE-007E 唯一冻结包，确认同步、API 响应、浏览器名称搜索、同名医院、运行兜底和回滚结果；不得以旧包或现场临时修改替代证据。

### FE-005A 当前状态（2026-08-12）

FE-005A 当前为 `LOCAL_DIAGNOSTIC_READY / COMPANY_PENDING`。本机新增 Gateway extension event 的白名单拒绝原因和 12 位 tunnel SHA-256 前缀日志，保持 HTTP 409、Cookie/ticket/session-digest、跨租约和缺少 disconnect witness 的 fail-closed 合同；Gateway SQL Store 合法双租约顺序回归通过。公司 Lease-B 的 409 尚未在本机复现，行为根因未确认，DEF-7/DEF-3/DEF-8 不得关闭。公司补验需按 [FE-005A 公司诊断补验手册](../development/FE-005A-公司诊断补验手册.md) 关联 Lease-B 的时间窗口、reason、hash 和事件计数；只有取得现场证据后才能创建下一行为修复切片。

### FE-006 当前状态（2026-08-12）

FE-006 当前为 `COMPANY_BROWSER_PASS / ACCEPTANCE_CLOSED`。医院详情申请弹窗在成功 handoff 后由父页面实际卸载；连接失败保留已取得租约并提供重试、前往“我的会话”和释放；目录/审计查询状态支持 URL/history 恢复；我的会话成功操作重新拉取；管理员提交/解锁、审计查询、看板分页和同步轮询均有 loading、防重和脱敏反馈。前端 84 tests、typecheck、lint、format、build 均通过；公司 r11 已完成真实 `window.open`、RDP 新标签、键盘焦点、断开自动关标签和管理页面矩阵。

## 本周建议结果

- 完成 P2-001 本地实现、审查、自动化验证及公司 MySQL 8.4 现场门禁。
- P2-003 已完成 r10 公司洁净验收，保持 r10 证据和运行目录可追溯；R-045/R-048 跟踪受信任证书部署后移除 `ignore-cert`。FE-004D r4 已因 FE-005 源码变化作废，当前由 FE-005/FE-005A/FE-006 统一冻结唯一交付包。
- FE-005A 保留独立诊断边界；FE-006 浏览器矩阵已随 FE-007E/r11 关闭。FE-007D/r10 保留为历史核心证据，r11 已完成到期收口、旧键负测、worker-only 同步、浏览器矩阵和回滚重部署，不再需要新的 FE-007E 补验包。
- 持续维护 D-024 FOLLOW-UP、P2-002/P2-003 外部适配器门禁和正式上架网络复验清单。

FE-004C 的 R-057～R-060 为历史风险记录，已由 FE-004D 的 R-061～R-064 接续管理；它们并非因本机测试而关闭。FE-004D r4、FE-005 r5、FE-007 r6、FE-007A r7、FE-007B r8、FE-007C r9 物料因后续源码变化或公司失败作废；FE-005 的同步、名称搜索、无区域页面和 FE-007/FE-007A/FE-007B/FE-007C 会话闭环均须以最新 r10 脱敏现场证据关闭。

## FE-004C 历史状态（已被 FE-004D 取代）

- r2 公司补验结果为 `FAIL`，但 PACKAGE/SOURCE/PREFLIGHT/DEPLOY/VALIDATE 及核心部署链路均通过；失败集中在 DEF-2/3/4/5。
- FE-004C 已在个人电脑完成 worker 可观测性与事务快照、Feishu option 显示文本映射、extension 409 固定码诊断和 UX-11 新标签页控制；后端 222 passed/11 skipped、Gateway 52 passed/1 skipped、前端 63 passed，当前 `LOCAL_DONE / COMPANY_PENDING`。
- r2 因本次源码变化失效；r3 也因本次 FE-004D 源码变化失效，相关报告仅保留为历史证据。

## FE-007 基础实现历史状态（已由 FE-007A 接续）

FE-007 已完成受控断开、旧 HttpOnly ticket 路径轮换、同浏览器 DISCONNECTED 新
launch/redeem、IN_USE 释放保护、连接失败恢复和前端交互防重。本机 Backend 215
passed/11 skipped、Gateway 63 passed/2 skipped、Frontend 89 tests，Ruff、mypy、
typecheck、lint、format 和 build 已通过；新增 Gateway cookie-jar 回归实际请求
`/guacamole/` 并保持旧 ticket 409。Docker Engine 29.7.2 已恢复，生产 JAR Maven
构建及离线 linux/amd64 镜像/Manifest 导出通过；上述 r6 候选已因 FE-007A 新源码变化失效，
本节只保留基础实现证据。

FE-007 的基础行为由 FE-007A 统一补验；公司不得继续执行 r6，应使用 FE-007A 的新冻结包和手册，
验证同浏览器 Lease-A→Lease-B、旧 ticket 409、真实 tunnel close/disconnect witness、
刷新后的断开按钮、IN_USE 释放保护、连接失败恢复以及 UX-1/UX-4/UX-5/UX-14；不得用
无痕窗口、手工 Cookie、包外脚本或放宽 409 代替证据。

## FE-007A 历史状态（2026-08-12，已被 FE-007B 接续）

FE-007A 针对 r6 的三项现场缺陷补充修复：handoff 窗口名每次唯一，避免同名 Guacamole
SPA 上下文复用；readiness probe 从当前 Alembic migration graph 解析 heads；Gateway
worker 只回收超过 grace 且没有 connect 事实的过期 browser session；断开请求超时后的
无会话收口仅在 revoke 成功、无活动 RemoteSession、无 CONNECTED intent 时发生，并使用
独立审计动作，绝不伪造 disconnect witness。旧 ticket、cross-lease、revoked event 的
409 fail-closed 规则保持不变。

当前状态为 `HISTORICAL / COMPANY_FAIL / SUPERSEDED_BY_FE-007B`。r7 公司回传确认部署门禁通过，
但同标签页 Lease-B 首连 4/4 失败、fresh reconnect 仍 409；后续修复见 FE-007B。权威
本机摘要：Backend 223 passed/11 skipped；Gateway 67 passed/2 skipped；Frontend 89 passed。
任务、ADR、报告和执行入口仅作为历史证据保留；当前入口见 FE-007B。

## FE-007B 历史状态（2026-08-12，已被 FE-007C 接续）

FE-005 r7 公司报告已把剩余问题收敛为两条可复现缺陷：断开后新 launch/redeem 仍沿用旧
CONNECTED intent，导致 `INITIAL_REDEEM` 与 `DISCONNECTED` 状态冲突；Guacamole SPA 的
`localStorage.GUAC_AUTH_TOKEN` 跨窗口/租约保留，导致旧 revoked ticket 上下文被复用。FE-007B
已补红测并完成最小修复：断开后旧 claims/intents 先失效并排队 revoke，再创建新 pending intent；
新 intent 的 initial redeem 受控允许 `DISCONNECTED`；handoff 前只清理该 SPA token，不接触
`document.cookie`，旧票据/跨租约/撤销事件 409 保持不变。

当前状态为 `HISTORICAL / COMPANY_CORE_PASS / SUPERSEDED_BY_FE-007C`；r8 核心二次申请
修复已由公司回传确认，但 DEF-15/DEF-16 仍待 FE-007C 收口。r8 物料不得继续作为当前入口。
任务、ADR、报告和执行入口分别见
[FE-007B 任务书](../tasks/FE-007B-断开后新会话与Guacamole认证上下文修复.md)、
[ADR-0054](../adr/ADR-0054-FE-007B断开后新会话与SPA认证上下文.md)、
[验收矩阵](../reports/FE-007B-验收矩阵.md)和
[公司补验手册](../development/FE-007B-r8公司补验执行手册.md)。

## FE-007C 历史状态（2026-08-12，已被 FE-007D 接续）

FE-007C 针对 r8 公司回传的 DEF-15/DEF-16：生产 Listener 在 connect 后立即执行一次
`session-status` 并继续周期轮询；服务端撤销不依赖前端窗口引用即可驱动实际 tunnel close。
前端 handoff 窗口注册表提升到模块级，医院详情切到“我的会话”后仍可断开；RDP 已在新标签页
打开时不再显示无效的“返回工作空间”按钮，平台页给出标签切换提示；会话页对活动租约自动
刷新并更新断开/释放最终提示。

当前状态为 `HISTORICAL / COMPANY_FAIL / SUPERSEDED_BY_FE-007D`。r9 公司回传确认
`SESSION_STATUS_REQUESTS=FAIL`、`SERVER_TUNNEL_CLOSE=FAIL`；手工关闭 RDP 后才取得
disconnect witness。r9 物料不得继续执行；失败证据保留，新的监听器可达性与交付包兼容性由
FE-007D 接续。详情页窗口提示、自动刷新和断开见证的已通过结果仍作为历史 UX 证据保留。

任务、ADR、报告和公司入口分别见
[FE-007C 任务书](../tasks/FE-007C-服务端隧道关闭与会话状态刷新.md)、
[ADR-0055](../adr/ADR-0055-FE-007C服务端隧道关闭与会话状态刷新.md)、
[验收矩阵](../reports/FE-007C-验收矩阵.md)和
[公司补验手册](../development/FE-007C-r9公司补验执行手册.md)。

## FE-007D 历史状态（2026-08-12，已被 FE-007E 接续）

FE-007D 针对 r9 公司回传的监听器可达性与跨平台交付缺陷：补充生产扩展注册、事件接收、
认证用户凭据回退和首轮 `session-status` 的固定脱敏日志；不放宽 409、跨租约或无 witness
的 fail-closed 规则。交付发布器改用显式 `/` ZIP 条目，避免 Windows 生成的反斜杠路径被
Ubuntu/Info-ZIP 跳过。

当前状态为 `HISTORICAL / COMPANY_CORE_PASS / SUPERSEDED_BY_FE-007E`。本机已取得 Java
Listener seam、Manifest 可加载性和便携 ZIP 红绿证据；公司必须用新 r10 包回传
`LISTENER_REGISTERED`、`LISTENER_RUNTIME_READY`、`CONNECT_EVENT_RECEIVED/ACCEPTED`、
`STATUS_POLL_STARTED`、`SESSION_STATUS_REQUESTS`、`SERVER_TUNNEL_CLOSE` 和 ZIP 条目
提取结果；r10 公司核心回传已保留为历史证据。后续运行兜底、旧事实负测和浏览器矩阵见 FE-007E。

任务、ADR、报告和公司入口分别见
[FE-007D 任务书](../tasks/FE-007D-Guacamole监听器可达性与跨平台交付修复.md)、
[ADR-0056](../adr/ADR-0056-FE-007D-Guacamole监听器可达性与跨平台交付.md)、
[验收矩阵](../reports/FE-007D-验收矩阵.md)和
[公司补验手册](../development/FE-007D-r10公司补验执行手册.md)。

## FE-007E 验收关闭状态（2026-08-13）

FE-007E 接续 r10 明确的四项运行/产品缺口：把 `expire_due_leases` 接入现有
revoke-worker 周期；在 revoke 消费后固定旧 Ticket/旧幂等键的新事件 409 且保留精确重复幂等；
将飞书同步入口收敛为 worker-only 并移除前端即时触发；将无 connect 事实的纯失败租约显示为
“释放中（自动清理）”，与真实 `IN_USE + disconnect_requested_at` 的“断开中”分开。新标签页
和“我的会话”断开按钮设计保持不变，服务端不承诺强制关闭浏览器标签页。

本机代码门禁为 Backend 228 passed/11 skipped、Gateway 69 passed/2 skipped、Frontend 92 passed；
Ruff、mypy、typecheck、lint、Prettier、build 和 FE-005 PowerShell 5.1 合同通过。公司于 2026-08-13
使用唯一 r11 包完成真实到期窗口与活动会话阻断、旧幂等键 409/新键 200、`sync-now`、
Chrome/Guacamole/焦点/管理页面矩阵以及 r11→r10→r11 rollback/redeploy 全链验收。

当前状态为 `COMPANY_PASS / ACCEPTANCE_CLOSED`。验收包为
`FE-005-remote-ops-v0.5.0-r11.zip`，绑定
`SOURCE-COMMIT=a862b9e5692be27aa714d7d4cecba0a5261f447f`，外层 SHA-256 为
`fbb20c85a06ba2eac143705ad884be30b17ed0389055c204b17bd0e82fa50d26`。旧 Ticket 明文没有产品重放
入口，因此现场字段记 `OTHER`；已同时证明旧票据未创建新会话、旧幂等键固定 409、新键 200，
并保留 Gateway 本机撤销后新事件 409 回归，按冻结合同不构成阻断。

本次状态收口是验收凭证提交，只更新台账、矩阵和知识库镜像，不改变已执行包及其冻结 SHA，
不触发重打包。原始公司回传继续保留在 `evidence/local-only`，不提交 Git。换服务器、网络、
Secret/CA/catalog、浏览器策略或包版本后必须重新执行对应门禁。

任务、ADR、报告和公司入口分别见
[FE-007E 任务书](../tasks/FE-007E-工作空间运行兜底与浏览器补验.md)、
[ADR-0057](../adr/ADR-0057-FE-007E运行兜底与同步入口.md)、
[验收矩阵](../reports/FE-007E-验收矩阵.md)和
[公司补验手册](../development/FE-007E-r11公司补验执行手册.md)。

## FE-008 十家试点验收状态（2026-08-14）

FE-008 v0.6.0-r1 已在公司受控环境完成十家固定模式试点验收：五联门禁、Manifest 293/293、§5.1
改密与 fixture、浏览器基线 8 项和 SITE-01～SITE-10 的 T1/T2/T3 均 PASS。
十家试点聚合结果为 100% 成功、无失败、无协助、满意度 5/5；本结论关闭固定模式试点，
不把 dedicated-instance 结果外推为 POOL/多连接目录或实例管理界面已完成。

验收包为 `FE-008-remote-ops-v0.6.0-r1.zip`，绑定
`SOURCE-COMMIT=6aeec4fc5302579444ebe057f471d6b1253714ee`，外层 SHA-256 为
`50c1c07b632dea15e6a1a8427a3c152233e17d9c78943a84f39bf53f71a96b80`。本次提交依据 D-072
只更新验收凭证、任务/矩阵、项目台账和本地知识库镜像，不改变已执行包或触发重打包；
`ROLLBACK_REDEPLOY` 因无失败未触发，保持 `PENDING`。
用户管理权限专项不属于本轮阻塞；若后续需要，另立任务并重新评估范围。

原始公司回传继续保留在 `evidence/local-only/company-returned/fe-008-r1`，不提交 Git。换服务器、
网络、Secret/CA/catalog、浏览器策略或包版本后必须重新执行对应门禁。10 家试点已按同一 r1
基线完成并回传脱敏聚合结果；回传中的站点级原始映射仍只允许留在公司受控侧。

公司报告列出的 FIND-01/FIND-02/FIND-03 作为后续任务登记；其中 FIND-03 的 POOL 模式尚未纳入
本次 dedicated-instance 试点验收。用户管理权限专项仍不在本轮范围内。

## FE-009 当前实现状态（2026-08-19）

FE-009 继续按资源/API→多连接 catalog→POOL 复用→管理员页面串行实现，并接续
FE-008-DEF-01 的到期租约收口。源码复核确认原 `expire_due_leases` 漏掉 `RELEASING`
worklist，且没有固定扫描计数日志；FE-009-04A 已增加告警窗口、成功 revoke、无活动/外部事实
的有界安全收口、worker/API 配置一致性和 `LEASE_EXPIRY_SCAN` 计数。活动会话、CONNECTED/已提交
handoff 事实或未成功 revoke 时仍保持 `RELEASING`，不人工改库。

本机后端 `245 passed / 11 skipped`，MySQL 8.4 迁移/约束探针 9 passed，Gateway `69 passed /
2 skipped`、Gateway MySQL 生命周期 2 passed，生产 Java Docker Maven、前端 15 files/106 tests、
typecheck/lint/format/build 均通过；管理员当前占用入口复用既有看板和
`/api/v1/admin/workspace-leases?current_only=true`，行为测试已补齐。独立 builder/validator/PS5.1
合同已完成；包级有效性以冻结 SHA、包内 SOURCE-COMMIT、MANIFEST-SHA256、JAR/image SHA 和 validator 结果判定；Compose/完整运行时、公司 worker/POOL/catalog/回滚和公司浏览器仍为 `PENDING`。
`FE-009 v0.7.0-r1` 仅保留为历史失败证据；当前 FE-009A 唯一候选为 `v0.7.0-r2`，不包含 FE-010。公司补验必须从 FE-009A 四份当前入口文档开始。

## FE-009A 当前状态（2026-08-20）

台账状态：`LOCAL_GATES_PASS / PACKAGE_BUILDER_READY / COMPANY_PENDING`（本机实现与回归已完成，真实 MySQL/Java/Compose、公司现场和发布回滚证据未取得）。

公司 r1 回传的固定重连释放序列稳定产生历史 `NEW_SESSION_AFTER_DISCONNECT` revoke
`DEAD_LETTER`；当前释放即使已送达，仍因“所有历史 revoke 均须成功”的判定永久停留
`RELEASING`，管理员 force-release 也不能恢复。现场通过直接修改数据库恢复只作为缺陷证据，
FE-009 r1 状态校准为 `COMPANY_FAIL / SUPERSEDED_BY_FE-009A`。

FE-009A 已冻结为 P1 发布阻断任务：引入当前 release revoke fence/代际、精确幂等撤销和受控管理员
恢复，并同批关闭实例状态、脱敏编辑与 POOL 选择器缺口。候选版本为 `v0.7.0-r2`；实现、双轴审查、
公司固定序列与回滚全部通过前不得组包或标记公司 PASS。FE-010 继续延期。

FE-009A 审查修复已完成受控本机切片：0017/0018 downgrade 保留 release fence、outbox 和 retry
审计数据，0019 持久化每个管理员 retry 幂等键；迁移只为可证明的 `LEASE_RELEASED`、`FORCE_RELEASED`、
`LEASE_EXPIRED` 行建立当前 required set，历史 reconnect dead letter 留作 housekeeping，无法证明时
保持 fail-closed。管理员响应/审计摘要不返回内部 release generation；Gateway revoke malformed 固定
409，其他接口仍严格 422；运行态实例 PATCH 固定冲突，前端禁用对应状态选择。固定序列已由本机 worker
seam 参数化循环 20 次，并补当前 fence 不完整负向与 retry 并发回归。本机 Backend `271 passed / 11 skipped / 5 warnings`、
Gateway `74 passed / 2 skipped`、Frontend `15 files / 113 passed`，相关 ruff check、mypy、typecheck、lint、format check、
build 均通过；本任务涉及文件的 ruff format 已通过，全量仅剩无关历史迁移 `0014/0015` 的格式漂移，未重排无关文件。本机 Docker/Compose CLI 可见但 Docker Linux
daemon 未运行，Java/Maven 不可用；真实 MySQL 8.4、Java/Compose 运行时、公司浏览器/Guacamole/RDP 和 rollback
证据仍待最终门禁。不得生成正式 ZIP 或标记公司 PASS。

## FE-009A r2 公司回传与 FE-009B 启动（2026-08-21）

公司使用 r2 完成 DEDICATED/POOL 各三次固定重连释放，9 个租约全部进入 `RELEASED`；历史
`NEW_SESSION_AFTER_DISCONNECT` dead letter 保留但不再阻塞当前 release。current fence、worker
delivery、A→B→A、管理员脱敏、Gateway 409、MySQL 8.4、Java/Compose 和 rollback 均取得现场
PASS。`CONCURRENT_RETRY` 因没有安全、稳定的公司故障注入 seam 保持 PENDING；本机已有并发唯一
副作用回归，不增加生产故障注入接口。

现场同时确认实例 PATCH 显式 null 会清空 `guacamole_connection_id` 并造成连接中断，且 r1/r2
共用宿主扩展 JAR 路径会污染回滚物料。FE-009B 以 r2 冻结源码为固定点，范围仅包括配置三态、
包内版本化 JAR、版本隔离回滚、POOL 计数文案和并发回归。候选版本为 `v0.7.0-r3`；实现、双轴
审查和发布门禁通过前不得组包。公司原始回传保留在 `evidence/local-only`，不修改、不提交。

## FE-009B 本机实现与门禁（2026-08-21）

FE-009B 已完成 PATCH 三态/必填 null `422`、当前包 JAR realpath/SHA/sidecar/Manifest
绑定、显式上一包 rollback 合同、POOL 术语和 retry 同键并发回归；protected-null 纯 no-op
不新增 `WORKSPACE_INSTANCE_UPDATED` 审计。Backend 全量为 `291 passed / 11 skipped /
5 warnings`，Gateway 为 `74 passed / 2 skipped / 1 warning`；Ruff check、mypy、涉及文件
format、Shell 语法、部署安全合同、临时目录 legacy-r2（无 binder）rollback 编排、r3→r2→r3
JAR 回归和 delivery validator 均通过。Backend 全量 format 仅剩既有无关迁移 `0014/0015`
漂移，未重排无关文件。

Frontend `15 files / 114 passed`，typecheck/lint/format:check/build 均通过。生产 JAR 的 Docker Maven
`clean test package` 与 Manifest 绑定均 PASS（本机）；冻结时仍必须证明 JAR `SOURCE_COMMIT`
等于冻结 HEAD，不在台账硬编码会随提交失效的中间 SHA。这不代表公司 Java/Compose/Guacamole/RDP 运行时通过。真实 MySQL 8.4、公司
Java/Compose/运行时、公司浏览器/Guacamole/RDP、现场 rollback 和正式包冻结同样保持 `PENDING`。
任务状态保持 `PACKAGE_BUILDER_READY / COMPANY_PENDING`。

## 发布流程优化（2026-08-21）

D-086/ADR-0063 已建立 `RC-PATCH / RC-RELEASE / RC-CRITICAL` 变更分级、强制升级条件、测试失效矩阵和组件级制品身份。REL-001B 已完成 Manifest v2、Git blob 输入摘要、validator、生成器和 shadow mode 本机门禁；正式 builder 复用仍关闭，因此当前 JAR/镜像继续执行整仓冻结 HEAD 绑定，不允许人工复用。本流程提交与 FE-009B/FE-009C 候选分支隔离，不改变其代码、JAR 或公司 PENDING 状态。

## REL-001B 组件输入摘要与 Manifest v2（2026-08-21）

REL-001B 在独立分支完成四类制品输入 descriptor、冻结提交下的 Git blob 摘要、Manifest v2 fail-closed 校验、Manifest 生成器和 shadow comparison。输入路径的反斜杠、穿越、重复、缺失和空 selector 固定拒绝；篡改制品、撤销记录、来源包/Manifest/工具链漂移固定拒绝；旧 Manifest 继续走旧整仓绑定。REL-001B 本机状态为 `LOCAL_GATES_PASS / REUSE_DISABLED / COMPANY_NOT_REQUIRED`，未生成或修改镜像/JAR/ZIP，不改变当前 FE-009C 公司验证包。正式复用启用仍需另建决策和定向验证。

## FE-009C 受控试用范围冻结（2026-08-21）

项目进入`Phase 3B — 受控试用发布准备`。D-087/ADR-0064冻结r3：继承FE-009B，增加申请前按需刷新Proxmox过期/缺失快照、前端确认状态和试用物料；保留900秒fail-closed与只读PVE权限。周期worker、PVE启停、FE-010、完整视觉重构和组件复用工具不进入本包。当前为`LOCAL_GATES_PASS / PACKAGE_PENDING / COMPANY_PENDING`，公司 smoke 和受控试用仍待公司证据。

FE-009C 本机实现提交为 `db867f8aa56481a2ec1d363da731f57810d3df00`（继承 `d48202a9720070232e6f4dfb6d99ae5e04169fe2` 的测试标准修正）。Backend 全量
`307 passed / 12 skipped / 5 warnings`，Gateway `74 passed / 2 skipped / 1 warning`，
Frontend `15 files / 115 passed`；Ruff check、mypy、受影响文件 format、typecheck/lint/
format:check/build、33 个部署 Shell 的 `bash -n`、PowerShell 5.1/validator 合同及 FE-009B JAR/rollback 回归通过。Backend
全量 format 仅报告既有无关迁移 `0014/0015` 漂移，未重排无关文件。公司 Java/Compose、真实
MySQL/PVE、浏览器/Guacamole/RDP、公司 rollback、包级 smoke 和 3–5 人受控试用保持
`PENDING`。

## FE-012 v0.9.0-r3 公司回传与 FE-012-13 范围冻结（2026-09-04）

r3 包身份、331/331 Manifest 和生产 JAR 一致；FE-012-10 的全局唯一业务传输 ID、审计配对及
FE-012-11 的 `RemoteOps-Files`、Windows open/list/read 已取得公司 PASS。正式文件传输仍因两个 P1
阻断：UPLOAD_ONLY 在特定 disconnect/短窗口多 connect 后持续把合法上传判为
`FOREIGN_OR_LATE_STREAM_DROPPED`，BOTH 的 Shared Drive 菜单双击和特殊 `Download` 目录两条下载入口均
不可用。因此 r3 当前为 `COMPANY_FAIL / PACKAGE_SUPERSEDED`，不能以其他未执行字段的 PENDING 覆盖已知 FAIL。

`FE-012-13` 已冻结为独立修复任务：每个缺陷必须先取得捕获原始症状的确定性 RED，再按单变量证据最小修复；
禁止猜改 terminal TTL、全局清表、吞异常或以协议级 POC 代签正式 UI/RDPDR。任务只产出实现与复审记录，
不组 JAR/镜像/ZIP、不 merge/push。公司现场使用的 Docker 29 手工 tag 和 Frontend 网络受控重建另列发布链
阻断，必须在未来 r4 发布冻结前单独关闭。

补证前的 FE-012-13 切片验证在生产 `LeaseTransferConnection.connect()` 生命周期下无法稳定重放公司报告的
`FOREIGN_OR_LATE_STREAM_DROPPED`：每次连接都会由 `ProtocolFactory` 创建新的 `LeaseTransferProtocol`，
而现有回传没有提供可复核的 session/decorator generation、关闭来源及后续 `file/blob/end/ack` 序列。
当时执行器停止猜测性修改，历史状态为 `IMPLEMENTATION_BLOCKED_COMPANY_FIXTURE`。

现已收到 DEF09 重连误杀补证：新 socket 初始化阶段出现拒绝、稍后重试成功、共享盘入口消失，以及
BOTH 下载推送但浏览器无文件/零审计。FE012-13 已修订为 `COMPANY_SUPPLEMENT_RECEIVED / LOCAL_REPRO_BLOCKED_PRODUCTION_SEAM`；
以 r3 SOURCE `72b60b4` 建立 RED，不以未获审查通过的 `dc72dbb` 尝试作为原始症状基线。
优先验证双向同编号流、元数据与文件流分类及初始化时序；禁止整体豁免 stream=0。补证假说不等于根因，
短时恢复不代签历史持久失败已解决。第二轮按 r3 SOURCE 的正确生产 seam 仍未复现，570b6b1 双轴审查拒绝；
13B 已确认现有日志缺少 terminal 生命周期字段，FE012-13C 先实现默认关闭的受控诊断切片；本轮不要求公司重复全量补验；生产修复、双轴审查及
公司复验仍待完成，r4 须另行发布冻结。知识库本地镜像已更新，飞书待同步。

## FE-012-13C 诊断切片完成与候选物料准备（2026-09-04）

FE-012-13C 已在分支 `codex/fe012-13` 原子提交 `a496eda` 完成：生产
`LeaseTransferConnection.connect()`、`LeaseTransferProtocol`、decorated Reader/Writer seam 增加默认关闭、
异步有界、脱敏诊断和回归测试；不改变传输策略、TTL、terminal、审计或浏览器终态。Spec/Standards 双轴
复核均为 `PASS`，固定 Maven `clean test` 与 Gateway `159 passed / 5 skipped` 通过，`git diff --check`
通过；Backend 未改动，其既有 C: 盘本地阈值失败保持环境基线。

当时只允许生成 `DIAGNOSTIC_ONLY / NOT_RELEASE` 候选物料，供公司在隔离栈用同一测试租约执行 13C 手册
一次并回传脱敏事件关联。候选物料已生成于 `evidence/local-only/diagnostic-candidates/fe012-13c/`，绑定
`SOURCE-COMMIT=10f8dc804cecd58e3cd4622e9598f3bfe4ba3334`、JAR SHA-256
`53dcde855bfe9b3b82717aceea6c18f71862fbde9b93b9168b612b2f60cf02b0`，JAR validator 为 `PASS`（165/0）。
这段记录保留为历史切片，不再代表当前阻塞条件。随后 FE012-14/15 已完成本机实现和双轴审查，转入
累计 r4 发布准备。

## FE-012 v0.9.0-r4 累计候选发布准备（2026-09-05）

FE012-14 与 FE012-15 已在当前发布分支 `codex/fe012-13` 合入并完成本机测试、Spec/Standards 双轴复审。
FE012-14 覆盖 transfer-status 暂时失败恢复、旧 monitor 代次/取消隔离、decorated socket 恢复和固定
拒绝归因；FE012-15 覆盖到期 revoke-worker 的真实入口、Settings/只读 Provider/TLS stub、刷新预算/新鲜度
和 DEDICATED/POOL 负向门禁，ADR-0067 记录 API 与 worker 的只读 Proxmox 出口。

发布链已提升为唯一 `v0.9.0-r4`：builder、validator、契约 fixture 和公司手册均使用 `artifacts/fe012-r4/`、
`ADR-0066 + ADR-0067` 和新增 FE012-14/15 现场字段；r1/r2/r3 制品继续标记 `PACKAGE_SUPERSEDED`，不得
覆盖或复用。下一步须先把本分支快进合入本地 `main`，在冻结 SHA 上重建生产 JAR 与八项 linux/amd64 镜像，
再生成并验证唯一 r4 ZIP。公司真实 PVE/Windows/RDPDR、文件传输、审计、清理、到期复用和 rollback/redeploy
仍为 `COMPANY_PENDING / ROLLBACK_TARGET_BLOCKED`，未取得脱敏现场证据前不得标记正式试用 PASS。

## FE-012-17 16A/16D 公司定向诊断候选（2026-09-07）

FE-012-17 已完成定向诊断候选实现：16A 绑定 guacd 实际 UID/GID、唯一可写 transfer volume、租约与
`Download` realpath/数值权限和精确清理探针；16D 增加默认关闭、状态转换有界、脱敏的 Java
`STATUS_POLL` 事件，并提供 2 秒、60～600 秒、同租约、Gateway→API/Java/Guacamole 分层时间线观察器。
候选构建器固定 clean HEAD、JAR Manifest source commit、LF/BOM、Manifest/SHA 和 ZIP 解包回读校验，
输出仅放在 ignored `evidence/local-only/diagnostic-candidates/fe012-16ad/`。

本机 Java `175/0/0/0`、PowerShell 合同与 AST、Git Bash 语法、Docker `bash:5.2` 负向运行矩阵和
`git diff --check` 均 PASS；Spec/Standards 双轴复审均为 P0/P1/P2/P3=0。此状态只表示诊断物料可交给
公司执行，不代表 16A/16D 缺陷已修复或公司 PASS。下一步按 FE-012-17 手册先取得同一租约的 16A/16D
最小脱敏证据，再分别建立 RED 和单变量修复；最终源码冻结后才获取 16C Docker 29.1.3 native-load
sidecar，随后另建正式发布冻结任务。

## FE-012-18 16A/16D 公司证据修复闭环（2026-09-07）

公司回传已证明 FE012-17 的诊断入口、同租约关联和运行时权限证据足以进入有界修复，但没有证明缺陷已关闭。
因此已新增任务书 [FE-012-18](../tasks/FE-012-18-16A-16D公司证据修复闭环.md)，固定三条互不混淆的修复线：

1. 18A：Shared Drive 元数据流/文件流身份冲突，必须重放真实 `body→ack→blob/end→file` stream 0 序列，禁止全局放开 stream 0；
2. 18B：Windows `Download` 子目录 RDPDR 路径失败，必须在根目录成功/子目录失败的 RED 上定位并保持 realpath、租约和清理门禁；
3. 18D：API 容器替换后的 Gateway/DNS/health 收敛，必须有界恢复并保留 fail-closed；旧 6.5 分钟长尾仍为 PENDING。

该段记录 2026-09-07 当时状态 `COMPANY_EVIDENCE_SUFFICIENT / IMPLEMENTATION_PENDING / NO_PACKAGE / RELEASE_BLOCKING`；当前状态以本文顶部和 2026-09-09 更新为准。正式公司工作机 Codex
交接说明已写入 `docs/development/FE-012-18-公司工作机Codex开发交接说明.md`；诊断输入来自
`codex/fe012-17-diagnostic`，后续整理执行改用独立 `codex/fe012-18-ordered-company` 分支；本轮不合入 `main`、不组正式 ZIP。公司需按分片回传
commit SHA、RED/GREEN、真实 Docker/RDP 证据、审计/清理和回滚结果；三片本机双轴与公司证据均通过后，另建发布冻结任务。

## FE-012-18A 收口并转入 18B 剩余门禁（2026-09-09）

公司执行确认 Shared Drive 菜单下载的最终阻断不是原先假设的 stream 0 身份冲突，而是 Guacamole Java 进程经 `runuser` 启动后丢失 transfer 受控补充组。入口脚本修复后，Java 保持非 root 的 `1001:1001`，仅增加补充组 `1000`；Guacamole `/transfer` 继续只读。真实浏览器下载 42 字节与源文件 SHA 一致，decorator `DOWNLOAD/COMPLETED/42`、outbox、审计、源项清理和 RDP 存活均通过；测试租约及合成文件已清理，候选回滚与重新应用已验证。

历史 18A socket/租约/连接代次提交已按原顺序整理到独立分支。Java 定向测试通过；默认全量相对基线仅新增 6 项通过测试，既有 `11 failures / 2 errors` 集合不变，记为 `BASELINE_FAILURES_ONLY`；Spec/Standards 均为 `P0/P1/P2/P3=0`。当前运行组合仍混有不同源码身份，不能作为 18B 最终 GREEN；下一步执行 [FE-012-18B 剩余门禁任务书](../tasks/FE-012-18B-Download投递口剩余门禁收口.md)，先构建同一提交临时候选，再关闭负向、清理、回滚和重部署。18D 保持未开始，未生成正式包；知识库本地镜像已更新，飞书待同步。

## FE-012-18B 同源候选公司门禁收口（2026-09-09）

同一源码提交 `e1d8761b44d015d511543c9eb5665e9fdcdb6e30` 的临时 API/Gateway 镜像、Guacamole JAR、Compose 和入口脚本已在公司 VM 对齐。fresh BOTH 租约中的 Windows 共享区 CRUD、`Download` 浏览器事件、32 字节/SHA 一致、decorator/outbox/审计和 RDP 存活全部通过，原 18B 业务 RED 被证伪，未放宽 basename、realpath、租约或 socket 门禁。

backend 定向 `22 passed`，Java transfer 六组 `53 tests / 0 failures / 0 errors`，Guacamole `/transfer` 运行态只读。补充现场完成根目录显式永久删除；fresh `UPLOAD_ONLY` 租约的真实 RDPDR 下载拒绝没有浏览器事件、服务端源项保留且 RDP 在线。重部署后 fresh `BOTH` 同窗复验的 27 字节文件两端 SHA 一致，decorator、outbox、审计、Gateway 和 guacd 时间线闭合。两条租约按“断开→释放”进入 `RELEASED`，审计均记录 `DIRECTORY_CLEANED`，受控目录和合成副本无残留。候选前组件精确回滚健康后，同一候选重部署成功；API/Gateway/JAR 身份一致，相关容器 restart count 为 0。全量回归为 `BASELINE_FAILURES_ONLY`。详见 [18B 任务书](../tasks/FE-012-18B-Download投递口剩余门禁收口.md)。双轴审查登记前不启动 18D；本轮仍为非交付候选，未组包、未合并或推送 `main`。

## FE-012-18D API 容器替换收敛公司门禁（2026-09-09）

在 fresh BOTH 活动 RDP 下，真实 API force-recreate、8 秒停止和 51 秒停止均取得 API 容器/health、Gateway 内 DNS 摘要、Gateway/API route 及 Java `STATUS_POLL` 的 2 秒分层时间线。force-recreate 的 API healthy 后连续 3 次稳定约 7.27 秒，首次故障到稳定约 14.64 秒；8 秒与 51 秒对照的 post-health 稳定时间约 7.40 秒和 7.30 秒。三轮故障期间均 fail-closed 为 503，恢复后回到 200；Gateway 未重启，RDP 和租约存活，没有旧目标滞留。

任务书 RED 被证伪，未修改生产代码、未构建修复镜像。临时 JVM 诊断开关已在无活动租约时启用并在重放后撤销，Guacamole 已恢复基础 Compose。测试租约均 `RELEASED`、受控目录不存在、复用状态 `READY`；临时脚本和合成内容已清理。Gateway 全量回归在一次性 Python 3.12 环境中为 `166 passed / 5 skipped`，本轮 compileall、shell 语法、Compose config 和 diff check 通过。Spec/Standards 双轴复审均为 `P0:0/P1:0/P2:0/P3:0`；旧 6.5 分钟长尾继续 `PENDING`。

## FE-012-19D r6 手动 RDP 补证（2026-09-10）

r6 的两次 fresh 启动 RED 仍保留：Guacamole 诊断记录了 `DOWNLOAD/body/stream=0/METADATA/STARTED` 后同流
`ack` 被拒绝为 `FILE_TRANSFER_STREAM_NOT_STARTED`。随后用户在同一 Codex 内置浏览器入口手动进入新的
`rdp-01` 工作空间并看到 Windows 桌面，RDPDR 1.13 和用户登录均有现场日志；该租约第一次连接约 58 秒后
出现 `FILE_TRANSFER_SOCKET_NOT_REGISTERED`，重连后保持在线。

当前结论收窄为“基础 RDP 可用，但文件流/连接生命周期存在路径或时序差异”；原始根因标记为
`UNCONFIRMED`，不是普遍 RDP 不可达。文件传输、审计和累计矩阵尚未补验，19D 继续
`BLOCKED_PENDING_CONTROLLED_DIFFERENTIAL`；不修改生产代码、不重建制品、不生成新包。补证见
`docs/reports/FE-012-19D-r6业务验收手动补证与差异诊断.md`。

随后在该活动租约的同一内置浏览器中完成一次正向上传：页面显示 `5.9 KB`，数据库记录为
`UPLOAD / COMPLETED / 5917 bytes`，START/COMPLETED outbox 均为 `DELIVERED`，审计中有对应成功记录，
上传后 RDP 仍在线。当前文件传输结论更新为 `UPLOAD_ONLY_RETESTED`；下载、清理、负向和累计矩阵仍未完成，
19D 仍保持阻塞。

## FE-012-19D r6 RDPDR 读写补证（2026-09-10）

在同一 `BOTH` 活动租约中，Guacamole Shared Drive 下载 5917 字节合成文件并形成
`DOWNLOAD / COMPLETED / TRANSFER_COMPLETED` 记录；Windows 资源管理器显示并打开精确盘名
`Guacamole RDP 上的 RemoteOps-Files`，可进入 `Download`。但从 Windows 通过 `\\tsclient\\RemoteOps-Files\\Download`
写入非零合成内容时，现场返回 `UnauthorizedAccessException`，服务端 `/transfer` 未生成该文件；零字节占位文件可删除。

因此当前现场字段为 `TSCLIENT_DRIVE_NAME=PASS`、`RDPDR_FILESYSTEM_OPEN=PASS`、`TSCLIENT_WRITE=FAIL`、
`BOTH_RDPDR=FAIL`，`TSCLIENT_READ=PENDING`。按累计手册“盘名完整但受支持入口失败仍判定文件传输 FAIL”，
`CUMULATIVE_MATRIX=FAIL`、`OVERALL_RESULT=BLOCKED`；19D 后续四策略、到期复用、历史长尾、19E 和 19F 停止。
本轮未修改生产代码、未重建 r6、未生成新包；租约随后按“断开→释放”流程进入 `RELEASED`，本租约受控传输目录已清理。
补证详见 [FE-012-19D r6 手动 RDP 补证与差异诊断](../reports/FE-012-19D-r6业务验收手动补证与差异诊断.md)。

## 2026-09-10 项目经理证据更正（优先于上述写入失败结论）

复核本会话原始截图发现，PowerShell 拒绝访问的目标显示为 `C:\`，且远程自动输入存在缺字、错序；未证明命令准确作用于预期共享盘文件。因此撤销以该命令为依据的 `TSCLIENT_WRITE=FAIL`、`BOTH_RDPDR=FAIL` 和 `BLOCKED_BY_TSCLIENT_WRITE` 判断，改为 `TSCLIENT_WRITE=PENDING`、`BOTH_RDPDR=PENDING`、`19D_STATUS=BLOCKED_PENDING_VALID_RETEST`。历史首次连接 RED 独立保留，19D 整体仍未通过。下载业务终态不能替代浏览器落地文件的字节数及 SHA-256 核对。下一步由独立验证会话使用已核对的输入和合成文件补验；开发会话先只读复核，不依据无效命令扩大权限或修改生产代码。本更正仅修订证据结论，不更改验收标准或 r6 制品。

## FE-012-19D r6 剩余验证只读核对（2026-09-10）

有效输入独立补验的非零 `TSCLIENT` 写入/读回、RDPDR 盘名/打开和服务端 SHA-256 一致证据保留；浏览器落地补验的
Shared Drive 与 Windows `Download` 两种入口字节/SHA-256、transfer outbox 和 START/COMPLETED 审计配对也保留。
这两组正向证据不重复执行。历史 fresh 启动 RED 独立保留，不能据此直接归因 Java 逐流实现。

本轮只读核对显示 r6 业务容器 revision 与 freeze 一致，运行服务健康，当前无活动租约或活动 RDP；受控传输根目录
文件数为 0。`UPLOAD_ONLY` 逐流拒绝/拒绝审计、FE012-14 状态故障恢复与旧 monitor 隔离、FE012-15 DEDICATED/POOL
到期正向门禁已通过；PVE 错误门禁、UPLOAD_ONLY 逐流拒绝/审计、FE012-14 和旧 monitor 隔离仍为 `PENDING`，分别需要项目经理安排新租约或受控故障窗口。历史长尾 3×600 秒已由归档 observer 回放登记为 `NOT_REPRODUCED_ON_R6_3X600S`，不再重复安排服务停止/重建窗口。
19D 累计继续 `BLOCKED`，19E/19F 不进入。无会话普通释放的长等待现象按最新决定暂缓，先确认是否违反批准的安全合同；人工数据库干预后的终态不算自然释放通过。
详见 [FE-012-19D r6 剩余验证与只读状态核对](../reports/FE-012-19D-r6剩余验证与只读状态核对.md)。

## FE-012-14 受控故障恢复方案（2026-09-10）

已完成 [FE-012-14 r6 受控故障恢复验证方案](../reports/FE-012-14-r6受控故障恢复验证方案.md)，当前为 PLAN_ONLY / NOT_EXECUTED。只读源码核对确认生产 Guacamole monitor 经共享 Gateway/API transfer-status 路径运行，RuntimeSettings、Compose 没有按 lease 的故障注入开关；现有 StatusSource/Clock/scheduler 只属于本机测试 seam，16D observer 只读。

因此 FE012-14 的公司状态继续 PENDING，不能用共享 API/Gateway 故障、全局 kill switch、服务停止或 JVM/容器重启替代隔离注入。待项目经理批准只命中专用租约的隔离代理或同版本 disposable 栈，并明确租约 TTL、窗口、30 秒故障上限、60 秒恢复观察上限和停止/恢复责任人后，才执行“故障中上传拒绝且 RDP 存活→同版本新鲜 GLOBAL 恢复→新上传成功→正常 UI 释放”。UPLOAD_ONLY 原生下载拒绝/拒绝审计及旧 monitor 迟到回调保持原有 PENDING；19D 累计仍 BLOCKED。

## FE-012-19D r6 正常重连受控复验（2026-09-10）

用户在已登录的 Codex 内置浏览器中，用唯一合成原因申请最短 TTL `BOTH` 工作空间，完成了页面实际连接、正常断开、同一租约重连、再次断开和正常释放。重连打开了替代 RDP 标签页并重新回到活动状态；只读数据库证据显示同一租约有两条顺序 `remote_sessions`，第一条在断开后关闭，第二条由重连创建并在最终断开后关闭，连接前后各有一轮 launch/claim/intent 关联。

本次窗口没有自然产生可用于判定旧 monitor 迟到隔离的回调，未注入伪造事件，因此 `OLD_MONITOR_ISOLATION=PENDING`。最终页面显示 `RELEASED`，只读复核确认两条会话均已断开、活动/释放中租约为 0、受控传输根目录文件数为 0。该复验不覆盖无会话普通释放未关闭问题；19D 累计、19E 和 19F 继续阻断。

## FE-012-15/19D 到期复用与 PVE 只读验收方案（2026-09-10）

已完成 [FE-012-15/19D r6 到期复用与 PVE 只读验收方案](../reports/FE-012-15-r6到期复用与PVE只读验收方案.md)。下一现场窗口限定为同一 r6 制品下一个 DEDICATED 和一个 POOL 的串行正向场景：正常 UI 使用 30 分钟最短选项，进入 RDP 后正常断开留下 witness，等待自然到期，核对 worker、revoke outbox、目录清理、只读 PVE refresh、READY/AVAILABLE，再各复用一次。接口 1 分钟最小值只有在项目经理单独批准后使用。

本机只读预检仍仅说明本地项目视图；`.env`、PVE Secret、runtime marker 和 Docker CLI 在本机缺失。随后同轮通过现有受控 SSH 别名完成真实公司 VM 的 BatchMode、短连接超时和远程只读预检，得到 `FE012-15_PREFLIGHT=PASS`：r6 源码绑定、11 个容器运行状态、业务镜像身份、revoke-worker、PVE Secret/CA 存在性、固定 runtime marker、API 与 worker 专用出口、默认路由及容器内只读 PVE GET 均通过；数据库只读快照为活动/释放中租约 0、活动远程会话 0、非终态/死信 revoke outbox 0，8 个实例为 `AVAILABLE/READY/RUNNING`，启用 POOL 有 3 个可用成员。未打印地址、账号、密钥、URL、Token、CA、VM、租约或实例标识。
该结果只关闭 FE-012-15/19D 的运行时接线和预检证据，没有执行租约、RDP、自然到期、撤销、目录清理、再次申请或 PVE 错误场景；错误 CA/401/timeout/不可达/非 RUNNING/malformed、池坏成员隔离需另立受控负向窗口，生命周期仍为 `COMPANY_PENDING / RELEASE_BLOCKING`。无会话普通释放长等待按 `UNRESOLVED_PENDING_CONTRACT_CONFIRMATION` 处理；用户/项目经理确认的人工数据库恢复仍不计自然释放证据。
开发诊断提交 `100fcce` 将有限时长收口断言标为未批准的 liveness 预期；等待现象可能符合 ADR 安全合同，当前不作产品缺陷或修复可行性结论，也不重启调查/修复。

## FE-012-15 正向到期复用窗口完成（2026-09-10）

同一 r6 运行组合下，已按 DEDICATED→POOL 串行完成真实 UI 30 分钟 TTL 正向窗口：两种策略均实际进入 Windows RDP、正常断开留下 `DISCONNECTED` witness、自然到期由 worker 记录 `candidates=1 transitioned=1 finalized=1 blocked=0 expired=1`，随后回读 `EXPIRED`、`AVAILABLE / RUNNING / READY`、revoke `SUCCEEDED`、transfer 目录不存在，并各自再次申请、连接、正常断开和正常释放。窗口起始阶段同一合成测试账号另有一条较早 DEDICATED 租约短暂并行，已在自然样本进入到期等待前通过正常“断开连接→释放”收口；自然到期及复用观察在单租约下完成。最终只读核对为活动租约 0、活动 RDP 0；POOL 的可用/READY/RUNNING 成员数为 3。

本窗口没有数据库写入、force-release、重启、故障注入、配置切换或手工删除。共享池首次读取时按 `VM_EXTERNAL_STATUS_UNSAFE` fail-closed，正常申请入口触发服务端刷新后恢复可申请；没有绕过该门禁。FE-012-15 正向生命周期字段更新为 `PASS`，但 PVE 错误 fail-closed、池坏成员隔离、FE012-14、UPLOAD_ONLY 逐流拒绝/审计、旧 monitor 隔离和无会话普通释放仍为 `PENDING/DEFERRED_BLOCKED`；历史长尾随后已由归档回放校正为 `NOT_REPRODUCED_ON_R6_3X600S`。19D 累计保持 `BLOCKED`，19E/19F 不进入。

FE012-14 readiness 只读核对同日完成：既有 Gateway CA secret 映射和 PEM bundle 可读，Gateway 镜像 RepoDigest 与 Python 3.12 运行时均通过；但没有 facility proxy、没有 HTTPS 发布入口、没有匹配 `f14-status-proxy` SAN 的证书，诊断开关未确认启用，STATUS_POLL generation 关联为 0/未观察，唯一当前 monitor ownership 不可证明，整体 `NOT_READY`。工具提交 `888ff9a` 未部署；在 PKI owner attestation、generation/fence 证据和独立维护窗口获得前，不创建租约、不启动注入、不重建 Guacamole。

## FE-012-19D r6 历史长尾 3×600 窗口完成（2026-09-10）

项目经理批准的 r6 控制路径窗口已完成。通过正常 UI 使用一条 `BOTH` 工作空间和同一 RDP 连接，依次执行 API force-recreate、API 停止 8 秒、API 停止 51 秒；每轮均由重叠 observer 覆盖首次恢复后的至少 600 秒。本窗口未执行 FE012-14 专用代理注入，执行的是经批准的 API 中断/重建及临时 Guacamole 诊断 override。三轮均观察到预期的 API/DNS 暂时不可用与 fail-closed，随后恢复 healthy；两段 observer 均返回 `RESULT: PASS`，Gateway、Guacamole、guacd、数据库和 RDP 未被误重启，RDP 全程保持在线。

观察层证据：`HISTORICAL_TAIL_OBSERVATION=NOT_REPRODUCED_ON_R6_3X600S`、`API_GATEWAY_RECOVERY=PASS`、`RDP_SURVIVED=PASS`、`OLD_TARGET_REUSED=NO`。复核发现六次 observer 的归档 `CommandExecution.stdout` 完整保留，终端展示层截断不影响字段；三轮 A 段均有 Java `STATUS_POLL` 失败→成功恢复，故合同层校正为 `HISTORICAL_TAIL=NOT_REPRODUCED_ON_R6_3X600S`、`FORCE_RECREATE_600S=PASS`、`STOP_8S_600S=PASS`、`STOP_51S_600S=PASS`、`RECOVERY_PATH=PASS`。Round 1 的 Gateway/API 为 301（295×200、6×503）/294×200，第二段各 298×200；Round 2 为 306（291×200、15×503）/290×200，第二段各 297×200；Round 3 为 345（272×200、73×503）/272×200，第二段各 297×200。三轮首次 healthy 后保守覆盖约 631.56 秒、618.76 秒、649.22 秒；六次均无 `CAP_REACHED`。详细逐项表见 [r6 剩余验证与状态核对](../reports/FE-012-19D-r6剩余验证与只读状态核对.md)。

无会话普通释放的长 `RELEASING` 症状已复现；公司 AI 通过数据库干预恢复，用户决定暂缓。现有证据不足以确认产品缺陷归因或修复可行性，未解决、未豁免。19D 累计仍为 `BLOCKED`，19E/19F 不进入；UPLOAD_ONLY 逐流拒绝/审计、FE012-14、旧 monitor 隔离和 PVE 错误负向门禁保持 `PENDING`。RDP 本地合成文件只记录为受控本地证据：`C:\Users\<受控测试用户>\Downloads\fe012-19d-r6-tail-local-0910.txt`，所有权为同一受控测试用户；本轮不读内容、不删除，不把它当作服务端清理失败。

## 2026-09-10：FE-012-19D 证据级最终复核与剩余条目

本轮只读复核没有新租约、重复窗口、配置变更或重启。可用已有证据闭合的子项为：r6 运行身份/健康与 Guacamole 配置恢复、正常 connect/disconnect/reconnect/release、API 中断期间 RDP 存活、Gateway route/API health 尾部观测、三轮历史长尾的 Java 失败→成功与 600 秒以上覆盖、FE-012-15 DEDICATED/POOL 正向到期复用、VM 本地合成文件读回和服务端 transfer root/outbox 清理。仍需现场能力或安全证据的子项为：FE012-14 专用 status-only HTTPS facility（单租约 timeout/503、CA/SAN、认证、generation/fence、上传拒绝与恢复上传审计）、旧 monitor 延迟/取消回调及 generation fence、UPLOAD_ONLY 真实文件流逐流拒绝与审计、PVE 坏 CA/401/timeout/不可达/非 `RUNNING`/malformed 及池坏成员隔离。无会话普通释放症状列为用户搁置项；不再创建计划循环。完整证据、重叠时间、代次关联和窗口交还记录见上述报告。

## 2026-09-10：19D 证据回放校正（优先于本页此前长尾缺失描述）

六次 observer 原始输出均可在 Codex 会话归档中回放，三轮历史长尾字段已按同一 r6 窗口校正为 `NOT_REPRODUCED_ON_R6_3X600S` 与三项 `PASS`；这只关闭历史长尾观察字段，不关闭 FE012-14 按租约故障、UPLOAD_ONLY 逐流拒绝/审计、PVE 负向或旧 monitor 交错。独立 Guacamole 原始 stdout/stderr 未在三轮时间窗作为单独流保留，旧容器已重建，未命中过滤器的原始堆栈不可恢复；observer 所需状态事件可回放，不再重复搜索。唯一 19D 缺口矩阵和责任/停止/恢复边界以 [FE-012-19D r6 剩余验证与只读状态核对](../reports/FE-012-19D-r6剩余验证与只读状态核对.md) 为准；`CUMULATIVE_MATRIX=BLOCKED`、19E/19F 不进入。

## 2026-09-10：低风险只读补证

本轮仅回读现有 r6 revoke-worker 的有效配置和已登录内置浏览器页面，未创建或结束租约、未点击进入工作空间、未刷新服务状态、未改配置、未重启、未注入故障或改库。worker 只读值为 `APP_PROXMOX_TIMEOUT_SECONDS=10`、`APP_PROXMOX_REFRESH_BUDGET_SECONDS=20`、`APP_PROXMOX_SNAPSHOT_MAX_AGE_SECONDS=900`、重试 15 秒、最多 10 次；运行态为 r6 业务镜像且 `running`。配置字段已恢复，但没有独立 PVE 调用耗时或预算耗尽边界证据，`EXPIRY_REFRESH_BUDGET` 仍为 `PENDING`。

内置浏览器保持登录并停留在“我的会话”页：CSS 视口 `769×920`、DPR 1，第 1/2 页可见 20/36 条记录，其中 18 条 `RELEASED`、2 条 `EXPIRED`，未见 `ACTIVE`、`RUNNING`、`连接中` 或 `RELEASING` 标记；目录页只读显示 1 个 `ENABLED / 已接入` 项且不展示占用人。既有 r6 归档中，UPLOAD_ONLY 同租约策略为 upload=true/download=false，但没有同租约真实上传 `START→terminal`、transfer、outbox 或审计配对，故不从 BOTH 继承，相关字段继续 `PENDING`。详细脱敏字段见 19D 报告；`CUMULATIVE_MATRIX=BLOCKED` 保持不变。

## 2026-09-10：FE-012-19D 四策略最小窗口按停止条件收口

在已登录 Codex 内置浏览器和 r6 `fe012-v0.9.0-r6` 运行态下，窗口前只读预检确认活动/`RELEASING` 租约、活动 RDP 会话和未完成 revoke outbox 均为 0。冻结目录实际只有 1 条 `BOTH` 与 9 条 `UPLOAD_ONLY`，没有 `NO_FILE` 或 `DOWNLOAD_ONLY` 卡片；DOWNLOAD_ONLY 合成源无法从当前冻结 UI 通过受控正常文件操作准备，因此两项保留 `PENDING`，没有创建替代策略。

本窗口以 30 分钟 TTL 正常申请一条 `BOTH` 租约。第一条 RDP 连接的 Shared Drive 正常上传 21 字节文件，数据库回读为 `UPLOAD / COMPLETED / TRANSFER_COMPLETED`，START/COMPLETED outbox 均 `DELIVERED`，两条审计均成功。正常断开后同一租约重连为第二条 RDP 会话；第二条桌面与 RDPDR 可见，但 Guacamole 菜单在重复正常打开后仍无 `Shared Drive` 设备，未形成第二次上传。该租约随后按页面正常断开并释放为 `RELEASED`，两条会话均已断开，活动/释放中租约、活动会话和未完成传输 outbox 均为 0，受控 transfer 根目录文件数为 0。

第二条 BOTH 连接未满足“各一次真实传输”，按停止条件未启动 UPLOAD_ONLY。`BOTH_SECOND_CONNECTION_UPLOAD`、跨连接 `transfer_id` 唯一性和四策略全量配对继续 `PENDING`；已有 UPLOAD_ONLY 无下载观察不从本窗口继承。全程无数据库写入、force-release、配置变更、重启、故障注入、部署或组包，19D `CUMULATIVE_MATRIX=BLOCKED`，19E/19F 不进入。详细脱敏字段见 [FE-012-19D r6 剩余验证与只读状态核对](../reports/FE-012-19D-r6剩余验证与只读状态核对.md)。

## 2026-09-11：FE-012-19D 正常重连复测

在已登录的 Codex 内置浏览器中，以唯一合成原因申请最短 TTL `BOTH` 工作空间，按页面完成首次连接→正常断开→同租约重连→再次断开→释放。重连打开第二个 RDP 标签页并恢复 `IN_USE`；本次不执行文件菜单或传输动作。只读数据库回读确认租约为 `RELEASED`，包含两条顺序 `remote_sessions`，两条均已断开，`TRANSFER_RECORDS=0`、活动/释放中租约 0、活动远程会话 0、未完成 outbox 0。浏览器最后保持登录在“我的会话”页且无活动 RDP 标签页。

本复测再次确认正向生命周期，不改变四策略 `PARTIAL`、第二条 BOTH 连接 Shared Drive 缺失、无会话普通释放长 `RELEASING`、`OLD_MONITOR_ISOLATION=PENDING` 或其他未执行门禁。19D 累计仍为 `BLOCKED`，19E/19F 不进入；本窗口没有数据库写入、配置变更、重启、故障注入、部署或组包。详细脱敏字段见 [FE-012-19D r6 剩余验证与只读状态核对](../reports/FE-012-19D-r6剩余验证与只读状态核对.md)。
