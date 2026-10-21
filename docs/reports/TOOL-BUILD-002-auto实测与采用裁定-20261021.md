# TOOL-BUILD-002：auto实测与采用裁定

2026-10-21，PM。适用公司开发测试。状态：D_EVIDENCE_ACCEPTED / PERFORMANCE_GOAL_NOT_MET / AUTO_NOT_ADOPTED / KEEP_FULL / NO_COMPANY_DEPLOYMENT。本记录仅登记原冻结运行及采用决定，不改变源码、构建算法或原候选字节。

## 最终裁定

- A标准confirm源码和版本装配闭包已受审集成主线；原完整ControllerSource ABI保持，flat模块可加载不外推为可替完整controller成功confirm。
- T2实现、真实资格、auto复制和无Git材料读取已取得证据；**提速目标未达到，本批不采auto，日常继续full，不升级公司rc.4**。不把证据接收通过写成性能/部署通过。
- 本批停止追加工具修正、benchmark或rc。重复全量校验去重留为P2候选，重启前先评估收益、完整性合同和最小验收。项目回到[C3已有资源维护准备](../tasks/FE-013-C3-已有资源维护准备-20261021.md)。
- 已验收公司业务仍为5a9a86e2eec320afa0e67e0f0283a6a7086b9da4 / v0.13.0-rc.3；本批native、候选和文档提交未改变运行服务或其SOURCE。

## 固定来源与真实耗时

auto source 9316b233a7c91dbfbcac713c0a27712cd39b0533，tree 3f2f89bfb29362512a937d4f91f996d6d0e57229，parent为真实资格S1 6b75bf83ebf8f0a6aeb072060575a7caeeb85204。非docs字节和四组件输入保持。唯一显式reference为S1及其outer result SHA b9a6dd8328f2e14cdd99fbac0a92b2e2e3dd5ec857d9981eb72b80faa4504c45；旧S0资格BLOCKED保持，未回填。

run20ab4f2fe0454c6eaf8373fa891e7f9b，六阶段/cleanup COMPLETE。API/Gateway BUILT于S2，frontend/JAR REUSED于S1，release source为S2；旧image label/JAR头未改，JAR182测试是S1原真实测试，本轮未重新运行。

| 同口径native实测 | S1 shadow | S2 auto |
| --- | --- | --- |
| 总wall，monotonic | 113.475665685秒 | 192.536597487秒 |
| Maven / npm调用 | 1 / 2 | 0 / 0 |
| docker save | 8次，43.014497757秒 | 2次，6.682161808秒 |
| T2复制 | 0 | 7次，收据wall合计48.732106429秒 |

auto慢79.060931802秒，约69.67%。复制收据含目标hash及部分reference校验，不是裸copy时间；阶段和命令采用time.time，不能作为独立monotonic分解。材料准备46.091251761秒、独立验证/运行读取14.730816653秒、配置准备123.757866803秒单列；shadow没有对应完整装配配置对照，不能据此宣称完整交付收益。

固定调用图及收据显示，20个reference文件共1,257,735,252字节，被16次全量校验，派生320次hash及20,123,764,032逻辑读取字节。该值不是实测物理IO或独立hash秒数，也不能将慢79秒全部归因hash。此事实足够裁定本轮不采auto，不需要再做一次试验才能停止投入。

## 候选、配置和保护边界

v0.13.0-rc.4完整版本目录已生成，MATERIAL_READY；61项静态材料、8TAR/JAR/ARF/完整manifest和无Git来源consumer通过。其后新候选配置为CONFIGURED/STAGED，注册flag=false，资源向导及公司测试证书两功能意图true；21个Secret引用、HMAC、项目/卷网保持，无schema/DDL变化。

完整deployplan未发，PENDING_MAINTENANCE_BASE_STAGE，**未签READY或部署**。未来若另行采用，需正常处理运行base STAGED及门禁，再重绑候选CONFIGURED.base_revision并生成完整计划；原D配置不能跨新的base直接沿用。本次不执行这些步骤。

原17个容器完整投影及6个业务保护文件保持，load0，无业务up/down/recreate/restart、开关/owner/current/active/fence/租约/guest或浏览器RDP变化。10个owned容器与3个stage tag清理完成、process/mount0、锁已释放。候选、资格、发布tag、来源及原journal有意保留；不在不可变版本根内追加“不采用”标记或修改manifest/说明。旧24/26/9/149及S0原失败和S1资格证据保持。

## 接收凭证

PM与独立验证均核RESULT 10611 bytes / 3d10063ed9850c3fc2085919f70f6e19e5ae03f5f8ff0ac3396c3a1fc583b6bf，D-INDEX 7227 / c455654d331033686b7763601214444f5d11608b3a9cbd9995c671092e5981fd全部45文件及D-SEAL 495 / dcba9a893230dfd5b76c47f48bc7668a2ee5032a782d06edf54860fbba8ab63f。outer result 142209 / 810a6901a2c06af8d54003c6ac0abdd39d2d3cc6dfb7d4e34e4a808dce832982与private journal核同；公司464份原件按seal绑定接收，不外传原配置。

独立最小结果报告4566 bytes / eaa8a001fbb10b5ba02f4c62396c938bf8841d07ada38c1ab8ce22804f39f29b，D证据ACCEPTED、无未解决接收项，性能目标NOT_MET。源码919/a884bb23与C1/66fa488c审查继承；未增加源码审查、VM探针、测试或benchmark。

## PM执行结论

此前“少编译即可提速”的预期低估了完整证明、复制和重复校验成本。最终必须以真实总wall决定采用；本次得到反向结果后停止本批工具投入，保留可用full，把业务开发与可选工具优化分开排期。不能因已投入时间而继续把工具优化当C3前置。R-045、医院/正式发布、干净安装和旧FE-012暂停范围保持。

本次最终采用状态已先更新本地知识库镜像，再同步飞书首页/风险/运维/推进四页，各2段共8段精确回读通过，revision36/40/62/54，旧历史保留。原候选内部文件未因本文或同步而修改。
