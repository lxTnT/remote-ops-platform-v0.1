# GOV-V2-04A 首次迁移入口设计

2026-10-10，PM。R1 / DESIGN_REVIEW；当前仅授权设计增量复核。承接GOV-V2-01 R1首次迁移边界，补齐GOV-V2-04准备发现的两个接口，不改变已接受日常运维合同。原f85a28ad设计已封存；本次补齐G4A-01真实执行闭包范围，已成立原则继承。

## 1 目标与依据

固定主线 `b7c841fc004fe1fa6e5a002bce0ed4193eb1d270`，生产代码已接受于8a86d712。准备证据：GOV-V2-04-INTERFACE-GAPS.md，8500 bytes/hash `a2b6b979cabde9f0f421e88e843ae502bfd77c214515e2ef3603b76d5b36ec22`；原开发ignored集成证据目录。PM核代码确认：空registry无合法旧环境登记入口；现deploy一次up不能表达DB就绪后再开writer。

目标为旧1ff环境一次接管及12角色创建来源统一。新入口保留旧物理数据卷、网络、角色Secret与实际业务数据；历史退出job、两个合成测试DB及其资源不参与。公司执行在另一张固定候选/窗口卡授权，本设计和后续本机实现不操作业务。

产品批次定为v0.11.0，首个候选号预留v0.11.0-rc.1；根据2026-10-10 21:13版本核对，仓库有历史v0.10.0-rc.1，远端可见tags/releases为空。此处是编号分配，不是制品冻结，不创建tag；若使用前有新占用则重新分配。0.x目录/运维路径变化必须在版本说明明确。首次迁移适配及文档集成接受后才从一个最终源码构建候选。

## 2 最小接口

- `legacy register --input <root-only绑定文件> --operation-id <UUID>`：登记已运行旧环境，只有本机registry元数据写入，没有服务控制、env写入或DB修改。
- `deploy plan --profile legacy-migrate ...`：生成固定首次迁移计划；普通deploy默认路径保持。只消费受信登记/目标配置和冻结角色分组，不执行服务动作。
- 复用`deploy apply`与`deploy resume --operation-id`：按可信journal kind/profile路由，覆盖登记只元数据接续和首次迁移有限阶段；状态明确区分REGISTERING、REGISTERED与迁移各阶段。

实现集中在一个首次迁移模块，入口和已有engine/store只作必要连接。调用者不用手写owned/current/active，也不用在apply之外提前disable。无任意动作列表、通用工作流、DB管理功能或任意布尔setter。

register及最早登记失败后的resume须在常规RuntimeApplication构造/根选择之前，依据受信registry/journal类型进入有限bootstrap路由；不能要求尚未发布的legacy接受、owned、active或current先存在。测试至少覆盖只创建登记journal即中断后的新进程接续。

## 3 旧环境登记

输入是公司root-only普通文件，绑定任务/独占窗口、登记UUID、环境/项目、明确旧source与根、原静态清单摘要、实际角色/配置快照及观测来源。旧source仅接受本阶段PM确认的1ff539a5d7bf2404860ec3a9ddf094932f763e8a，不由任意调用者自报ACCEPTED代替批准。

复用旧依赖校验和原只读status/DB观测，实际核root及静态bytes、project/CID/source、完整角色配置、env能力、DB/admission、worker/inflight。允许已证实ON及合法OFF（包含env=true但DB/admission=false）；未知/矛盾、原gate未解决或不匹配拒绝。凭据在公司受控输入中使用，回传仅字段与等价布尔；不把Secret值/URL写入日志。登记窗口排他覆盖旧入口不遵循新high锁的风险。

登记持high，必要旧只读观察遵循high→原low。独占认领UUID，检测全部pending及已有registry；已注册环境仅允许同UUID/同输入的只读确认或收尾，冲突不覆盖。登记原始事实及快照可用作来源证明，迁移开始仍重新观察实际ON/OFF，不把登记时意图当永久事实。

登记journal先保存全部目标bytes/身份及输入摘要，原子发布不可变旧revision、legacy接受记录、initial_import owned快照和active历史选择，最后发布current并将登记标COMMITTED。相关读取必须识别登记pending：status可显示部分完成，变更入口拒绝消费未提交状态。fresh resume只验证原目标文件/观测后补未完成元数据；同UUID相同bytes可确认，第三值/外部漂移拒绝，不能重新采样后冒充原目标。读取这些记录作为整体来源只在COMMITTED后成立。旧env和控制历史保持原bytes。

## 4 固定首次迁移阶段

同一迁移UUID和high锁贯穿原意图捕获、服务变化和发布；旧控制调用只沿批准legacy窗口取得原low，新目标用已接受父FD协议。使用现有plan/source/目标绑定、UUID认领、effect receipts、active/current CAS和异常保全。

| 阶段 | 允许动作及进入下一阶段条件 |
| --- | --- |
| ADMITTED | 核唯一候选、登记完成、配置/源/Secret权限、既有网卷与库身份、维护窗口/活动静止和无pending；观察并持久保存本操作原admission、env/DB/worker与目标。原ON/OFF此时确定，先于disable。 |
| OLD_DRAINED | 旧1ff原disable及其排空/精确worker停止确认；原inflight、保护、备份不可清除求绿。 |
| WRITERS_STOPPED | 精确停止frontend、api、sync-worker、revoke-worker、gateway、gateway-worker、guacamole；proxmox-refresh-worker由原控制停止。核绑定CID/标签和实际退出，记录正常退出或DEF-014允许的条件停止事实，不能把exit137称为优雅停止。超时/不明结果停在本阶段。 |
| DATA_READY | 仅app-mysql、gateway-db、guac-db、guacd按目标完整Compose与固定project重建，no-deps/no-build/pull-never；数据卷与网络物理身份不变。启动前确认原数据存在/库身份，缺失拒绝；不运行migrate、guac-schema/init，不改库/用户/权限。数据库逐项健康且guacd就绪、创建配置来源和mount一致。 |
| CONFIG_RESOLVED | 按新DB的明确service/CID/network身份重采host连接定位，使用第5节受控派生修订完成最终.env/Compose；writer仍停止。 |
| DATABASE_GATES_PASS | 最终目标配置下backend/gateway原H均实际PASS；Guac使用原客户端只读认证，并比对登记时已记录的schema结构指纹（表/列/索引及版本）一致。结构与认证分列，不读出业务数据。再次核writer均停、DB身份未变，才签阶段回执。 |
| SERVICES_SWITCHED | 仅上述七个停止角色从目标最终配置启动，proxmox-refresh-worker仍由控制协议管理；不以services排列或Compose wait替代前一阶段门禁。绑定新目标观察adapter到engine/facade/owner/回调。 |
| TARGET_VERIFIED | 复用实际source/镜像/对象/health与依赖验证，核12角色应有运行状态、创建来源、物理卷网和Secret引用。PVE worker原OFF可停止，原ON尚待原enable；不将此时的受控停止误判普通服务故障。 |
| ACTIVE_SELECTED及后续 | 保R1已接受顺序：选active、原ON沿原enable恢复或原OFF保持、目标事实/效果验证、current配置修订发布与COMPLETE。新保护出现则保留并停止，不强开；所有回调/fresh resume从原journal目标读取。 |

普通deploy仍走原路径；legacy-migrate只对完整12角色分组工作，不能任意指定新增服务或跳过DATA_READY/DATABASE_GATES_PASS。维护状态、实际CID与Secret等由公司卡绑定，不在Git填真实值。

## 5 DB地址变化与配置不可变性

准备修订是已批准的配置意图，迁移plan不可改写。重建DB后仅允许派生两个HOST_BACKEND/GATEWAY_DATABASE_URL的连接定位部分：由指定新CID/network观察证明，凭据、DB名、scheme及其他连接参数从原受控输入保留；不接受操作者任意URL覆盖。

如果定位未变，复用准备修订。发生变化则在同journal登记新的不可变派生revision，绑定原plan摘要/准备revision、新DB身份及两字段批准差异。其他配置字段、运行角色投影、能力与static材料必须等价；全量render回读不放宽。派生revision和.env/Compose双文件使用现有staging/receipt/身份/原子发布与中断保全原语，旧current仍指原运行revision。

后续H、控制、目标验证与最终current必须统一消费派生后的有效目标；有效目标由原plan加已验证派生回执计算，不能任意改plan或从磁盘猜新值。准备记录与派生记录分列并保留，部分双文件发布有同UUID接续；外部漂移拒绝。该能力只在legacy-migrate的CONFIG_RESOLVED阶段允许，普通config/apply不获得绕pending修改配置的权限。

有效目标为同一受信只读视图，贯穿H、target factory/effect_adapter、owned/effects、active历史selection及current CAS；base保持原旧current，target为有效revision。原journal.plan及准备CONFIGURED保留历史，不用覆盖它们表达派生已完成；定位不变时同视图复用准备revision。

## 6 失败与接续

每个外部动作先持久保存意图/精确对象，再记录返回与独立效果回读；状态至少区分未发出、已确认完成、结果UNKNOWN。UNKNOWN先查证同对象，不重发可能已执行的stop/up/control；无法证明则保持维护及原journal，回PM裁定。已证实完成可推进原UUID尚未发出的下一阶段，不能通过新UUID绕pending。纯元数据失败只补原目标，不能再次启停。

DB/H/认证失败时writer保持停止；不自动恢复数据，不删历史目录/资源或重建缺失卷。部分目标已变时状态精确展示，默认PM选择正向修正；旧跨根回退仍需另行绑定兼容与受审入口。已接受核心的第三revision、bytes/inode漂移、目标source/锁身份条件继续有效。

## 7 范围与验证

设计通过后从b7c841f新独立worktree实施。允许新增tools/runtime_release/legacy.py（登记与有限profile），修改application.py、cli.py、operations.py、config.py的必要连接，增加/修改直接相关tools/tests/test_runtime_release*.py及统一工具说明。core.py/locks.py/owner.py原则上复用；确有接口变化先给最小依赖，旧1ff脚本、业务/schema/provider、既有native构建器保持。

固定b7c的装配与加载是显式十模块清单，legacy.py不会自动进入。明确允许tools/runtime_release/material.py、deploy/p2-003/scripts/remoteops、tools/validate-delivery-package.ps1三处必要适配：将新模块纳入源码consumed摘要、静态roles/materials/Manifest、执行前verified bytes映射及离线exact集合，仍拒绝未知模块，禁止用开放目录扫描代替准确集合。layout若无实际依赖保持。新增门禁覆盖实际装配版本的薄入口正常调用、新模块缺失/损坏、未登记依赖拒绝及缓存不执行；已有byte-loader与静态准确集合的证据按受影响范围复用。

必要证据：无registry真实公开登记ON/OFF与部分发布fresh resume；同输入重复/冲突；公开plan/apply串联两个不同根/source；停writer和DB/H/Guac回执先于writer启动；CID/IP变化派生及无变化复用；两文件失败、每个外部阶段UNKNOWN查证不重放；原ON恢复/原OFF保持；目标观察及只元数据接续。外部daemon/DB只在本轮明确注入，实际CLI、原消费者、FD/锁/文件/阶段/回调须真实执行。原10 CLOSED及未受影响日常功能继承，Linux仅补直接受影响POSIX/入口。

先由原独立验证会话审本设计的范围、来源登记发布协议、派生配置和执行顺序，集中反馈；PM冻结后派实施，不在设计反馈前开工。完成代码后固定增量双轴复审，通过才集成和冻结v0.11.0-rc.1完整候选。GOV03技能自动初始化独立待办，不成为本迁移前置。
