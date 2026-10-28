# OPS-HTTPS-001：HTTPS与PVE恢复分层接收

2026-10-26首次分层接收，2026-10-28人工功能与正常收尾接收；Asia/Shanghai，PM，DEV-FAST-20261012。状态 **HUMAN_FUNCTIONAL_ACCEPTED / NORMAL_CLOSEOUT_COMPLETE**。本次可信HTTPS访问、真实RDP双向文本与重连已由人类实测确认；自动浏览器仪表项未直接观测，不宣称全项自动化通过、试用广泛开放或正式发布。唯一[任务书](../tasks/OPS-HTTPS-001-浏览器HTTPS入口与文本剪贴板恢复-20261026.md)保留原批准和证据边界；真实入口以APPROVED_HTTPS_ORIGIN表示，IP、配置、凭据、证书内容和原始现场材料不进入Git。

## 2026-10-28 人工功能与正常收尾

人类在PM会话直接确认：VM112无证书警告，两个方向的中文与换行正常；在真实远端将A改B后回粘首行是`RemoteOps-B-20261028`，断开重连成功，工作空间已释放。此为人类真实操作结果，不是自动GUI、剪贴板字节采集或本机自写自读。PM接受所述功能结果，不重复要求同一测试。

准备使用原可信测试归属、已批准VM112/CID和正常严格HTTPS ADMIN API：1个TEST/DEDICATED环境及1个实例经既有维护登记/正常provider刷新/AVAILABLE和ENABLED门禁，形成实际RUNNING快照；没有新CID、直改DB、源码/配置/构建、浏览器控制或后台启动RDP。准备后由人类自行申请并连接，自己的准备API认证session已退出，人类原登录未触碰。准备阶段8件按原字节留存。

收尾先独立核本轮精确lease/资源归属：1 lease为RELEASED且有released_at；2 RDP session均断开，2 COMMITTED CONNECT、2 COMMITTED DISCONNECT、2 revoke SUCCEEDED，18条审计保留。8项活动计数均0，因此没有追加释放调用；随后仅正常停用本轮环境、将实例置MAINTENANCE，再独立读回状态/归属/活动0。保1个DISABLED测试环境和1个MAINTENANCE实例及历史，不删除对象或清库。收尾自己的新API session正常logout200、/me401，人类原会话保持。

最终严格CA/hostname API HTTPS健康通过，PVE enabled/admission ON，Nginx/onboarding active；原178f/2dc、运行.env/current/catalog和Business06b/v14保持。自动window.isSecureContext、navigator.clipboard/permissions、实际浏览器Cookie运行值与WebSocket101直接日志仍**NOT_OBSERVED**：现有服务器事件可证明本轮真实连接/重连/断开/释放，不能造出未取得的浏览器或具体transport证据。保留原矩阵边界和正式发布门禁，不将工具阻塞写成人类未完成操作，也不再为补仪表值重建或重做功能。

| 28日最终凭证 | 字节 | SHA-256 |
| --- | --- | --- |
| REPORT | 4793 | `c93c858363b6c68b003e2e34db53bae607b199c220a288ce5a8702bc5cefdc85` |
| SAFE | 3025 | `535d8088ad9dde7a8f79a33116f3ba3be84e29788a63ff496348909e7e2bef7d` |
| SEALED | 1747 | `e7e9467085e8973795beddf751f327a915aae3bd86ea2b01bfe9b6a959a71590` |

PM已核上述8个最终引用，收尾及12份公司原件索引保持root-private；26日和准备阶段原件均未覆盖。以下为26日分层事实及后续更新说明。

## 已完成和待完成

| 层次 | 当前结论 | 证据及限制 |
| --- | --- | --- |
| HTTPS入口 | 已激活 | 固定PKI/Nginx语法及reload通过；服务器严格批准CA与hostname验证，/api/health及SPA200；HTTP **308**精确跳转同一HTTPS Origin |
| 原配置操作 | COMMITTED | `178f7b85-99aa-4b6c-9558-a7fe85ecce65`；两个效果完成标志true，正常更新5个应用角色；不是删除UNKNOWN后重跑 |
| C2登记来源 | 一致 | 26日B0/D10/catalog10；28日经正常登记新增1测试绑定，D10/catalog字节及精确VM/CID保持，无旧业务绑定回灌 |
| PVE原ON恢复 | PASS / COMPLETE | `2dc4832e-3f96-4daf-91b8-8dc50fba1437`、ENABLE_CONFIRMED；env/DB/admission ON、worker RUNNING/healthy、正常owner完成 |
| PVE实际运行报告 | 按时点分列 | 26日空目标WAITING不签VM刷新；28日正常测试登记后实际VM112 RUNNING/provider快照已核，收尾后测试对象保维护 |
| 正常ADMIN/OP API | 通过 | 严格HTTPS、精确Origin CORS、正常身份/权限、Secure/HttpOnly/SameSiteStrict Cookie、缺Origin拒绝、正常退出后401；两次验证session均已撤销 |
| 当前Windows根信任 | 已核同 | 仅当前机器当前用户Root的准确CA、公钥证书、有效期/指纹一致；未扩大到LocalMachine或其他终端，未重复导入 |
| 实际浏览器与RDP | 人工功能接收 | 28日人类确认无证书警告、双向中文换行及重连通过，后台独立证实释放；自动JS/Cookie/WS101诊断未直接观测 |

26日环境/实例为0；28日正常准备1环境/1实例供人类测试，最终保DISABLED/MAINTENANCE、活动0。26日正常API使用原受控ADMIN/OP凭据，各仅1次正常登录；管理员端点ADMIN200/OP403，缺Origin退出403/CSRF_ORIGIN_REQUIRED，随后同Origin正常退出。28日准备/收尾分别只退出自身API会话，没有改账号、重置密码、读取用户原剪贴板或触碰人类浏览器会话。

26日Windows默认Schannel为exit35/`0x80092012`，未关闭撤销/TLS校验；该工具结果未重签PASS。28日人类已实际解锁、置前并登录，自动工具仍因无法可靠识别当前URL而策略停止。最终由人类完成真实浏览器/RDP功能，确认无证书警告；不能把这份人工结果冒作自动JS或curl检查。

## 源码、制品与独立审查

实际业务材料保持 **v0.14.0-rc.1 / BusinessSource `06b35a505c28a49b1d997049203a87f15d7fcce7`**，版本根、八镜像/JAR、schema及旧服务unit未变；没有新产品rc或全量构建。独立配置Controller最终为 **`7d31e6fde753edafceecfba56de13710cb00968a`**，不能把文档HEAD或ControllerSHA反标为业务SOURCE。

| 增量 | 作用 | 固定源码与审查 |
| --- | --- | --- |
| 模式与目标契约 | 正常同版HTTP/HTTPS模板选择、最终浏览器目标与角色投影 | 66d5164经一次P2修正到`6a081a8ebf9cd5b6f4e91e49c3276f46d9e37305`；增量Spec/Standards PASS |
| 配置无效果原ID接续 | 原UNKNOWN/计划先封存、准确批准/基线、同ID正常新计划和真实完成链 | `250a1b539aa0a7194b8ffa6ae780f872bd0cf190`；Spec/Standards PASS，mustfix0 |
| PVE前检拒绝原ID接续 | 完整native/SDK无效果证明、同ID一次尝试、未知不重发、正常owner尾部 | `7d31e6fde753edafceecfba56de13710cb00968a`，tree`f23c90b860a2f2299a23f7ffd316fbd837d5500e`，parent250a；Spec/Standards PASS，mustfix0 |

最终完整Controller1175个原始Git blob/mode/tree已核，manifest269288字节/SHA-256 `e8457be44218c186be7c28ce366192261f917ecaf3b9ee43cce99e333b1a365d`；原目录保持。main及company owner正常ff到7d，owner同步保440个ignored文件、Git配置、归属和运行投影；纯文档凭证提交不改实际Controller身份。旧06b SDK另起进程读取真实PVE PASS/COMPLETE，6个实际加载模块匹配原Manifest，零控制动作、journal未变；不外推为重验全部旧模块。

新配置接续10项Linux/root通过、15真实子进程；新PVE接续12项通过、17真实子进程。受影响application13通过、browser10通过/1缺pydantic Cookie依赖跳过，Windows实际Cookie通过。普通operations保持25通过/5失败：与未改6a的全部失败名、trace及断言精确相同，不能记全绿，也不是本批新回归；未为凑绿修改旧Store夹具。未变化81进程矩阵继承，不重复全量。

## 阻断原因与已修正的执行链

第一处是原配置工具把stage前来源拒绝记成UNKNOWN。源集合实际不一致：初始化删除原B10绑定、保留catalog10，却只保留D2声明，留下8条孤儿连接。三份相同历史映射加当前provider核对后，正常声明扩为D10，保catalog10和凭据、不恢复旧业务行。配置原178f在准确无效果批准下封存原UNKNOWN并同ID正常接续至COMMITTED。该问题是初始化收尾依赖遗漏，不能把当时16表数据事务失败或本次证书故障作为解释。

第二处是PM错误安排先恢复PVE、再激活Nginx。原生host前检要求活动Nginx与已选MODE一致，原2dc因此在任何admin PREFLIGHT/enable/env/worker效果前拒绝。顺序已改为Nginx HTTPS先、正常host前检通过后恢复ON。普通SDK缺少这种明确NOT_ATTEMPTED的正式接续，7d只补准确原ID/完整捕获证明下的一次正常尝试；没有放宽前检、删除失败journal、伪终态或借用config/schema/legacy合同。

原2dc FAIL原件20350字节/SHA-256 `0200495961204905362f511cc0a1d7987e349fc514a9a6fe7405d93ad5eb4d3e`及原29件捕获最终逐字保持；原FAIL和新批准/lineage/attempt/PASS证据在公司受控留存。新SDK capture `8f7865c5-ed35-4b20-ac86-a28af2e2af17`、native `50fa6e6a-153c-4476-9336-cf1982a89861`，17个子命令/69个native文件。只有一次新enable，未重178f或发新PVE父operation。

早期摘要“HTTP301”是文字误记；原固定Nginx候选始终return308，最终严格检查为308，未因错误断言改变Nginx。输入包装的ID/path错误、health路径误写和301断言均保首件，分别在批准前或任何登录前停止；修正验证表达后继续，没有重复PVE作用或认证。

## 凭证与后续

PM已核公司回传脱敏REPORT/SAFE及FINAL-EVIDENCE的8个引用、前序6个运行引用。原始配置、keys、批准、完整捕获和API认证材料仅留公司root-private；Git不复制原始JSON、DOM、PNG或现场日志。

| 凭证 | 字节 | SHA-256 |
| --- | --- | --- |
| 开发汇总REPORT | 8248 | `0b2814d9528220e3c36e44c7b95de743d60c994beefff12395885a6248783c34` |
| SAFE | 7800 | `2cba2e48ed86ea31eb9830c2c533165254afcd0b416b973b637788f0701fe2d4` |
| FINAL-EVIDENCE | 1791 | `abc6a1c03abd0e38ba88f2d602e79e2e7d69a8b2e693a1168c9bb388e13fc7cd` |
| 7d独立审查报告 | 9862 | `f4ac8790167393ad12e20f8548984d9b0bd35f007fbfb18410898c1395993dcf` |
| 7d独立审查seal | 876 | `599ade4dbe9860d83d9a140a8367ea4900675a1c7e2cd2af5d58208ccca25740` |

28日人类功能与正常收尾已经接收，当前无需重复连接/复制或重新登录。保HTTPS/PVE正常运行及1环境DISABLED/1实例MAINTENANCE；后续试用按实际人员/资源范围准备。自动浏览器诊断未观测项仍单列，工具恢复或正式发布需要时按原标准补观察，不能反标本次自动全项通过；不重清库或恢复旧测试数据。

已完成原ID仍依赖其不可变批准、来源、修订及捕获；不能作为普通旧版本残留随意清理。原HTTP修订的D2已不满足当前目录集合，不能把“旧文件保留”称为可直接回退；若需变更入口，应从当前可信D10来源正常生成一致配置。本轮未执行HTTP回退，也未验证换服务器、其他终端根信任或正式发布；这些环境需重新核配置/PKI/来源/Secret/实际消费者。既有19D暂停不豁免、19E/19F、R-045等边界保持。
