# 本批缺陷台账

更新：2026-10-02。范围仅FE-012-20/21组合候选相关条目；未列出的其他缺陷不代表不存在或已关闭。本机、隔离接受、main集成及部署/发布状态分别记录。

| 编号 | 问题 | 当前状态与依据 |
| --- | --- | --- |
| DEF-012 | 导入身份假设及非必要选择器空stdout误拒绝 | CLOSED_FOR_CURRENT_BUILDER；e164恢复原builder字节，实际9f工具/真实JAR182及八镜像构建接受；误判和原失败保留，见[检查点](../reports/FE-012-20-21-验证检查点与统一候选准备-20261002.md) |
| DEF-013 | 严格umask被COPY带入公开Frontend资源导致403 | CLOSED_FOR_ISOLATED_RUNTIME；b848构建期目录0755/文件0644，默认worker101与静态HTTP实证通过，fb04c709独立/PM接受；旧dfc失败保留，不代部署，见[检查点](../reports/FE-012-20-21-验证检查点与统一候选准备-20261002.md) |
| DEF-006 | 资源容量摘要文字与旧状态颜色可能矛盾 | OPEN / 原本机非阻断观察，未在本批修复；保留准确文字及申请门禁，见[映射](../reports/FE-012-20-21-组合候选源码与证据映射-20260928.md) |
| DEF-007 | worker静态validator未严格拒绝额外网络 | OPEN / 原本机非阻断测试防线缺口；当前Compose字节继承，组合候选仍须实际核精确网络/secret，不用静态PASS代签，见[映射](../reports/FE-012-20-21-组合候选源码与证据映射-20260928.md) |
| DEF-008 | 旧head退base测试与审计保留合同冲突 | CLOSED_FOR_ISOLATED_BASELINE；71c26af的分段迁移/审计保留/真实Alembic连接FK见证已接收，见[核心收口](../reports/FE-012-20-core隔离门禁收口-20260920.md)；不代表组合合法回退或部署通过 |
| DEF-009 / W20-S01 | 旧writer工具窗口中间快照未导出 | HISTORICAL_EVIDENCE_GAP；旧Standards缺证不倒签PASS，原20例功能/清理记录保留。D112/D113后不作为原七节点默认重跑前置；七节点接收不补造旧缺失字段，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md) |
| DEF-010 / D113-SEED | M1/M2M3测试重复插入迁移singleton | CLOSED_FOR_ISOLATED_BASELINE；S11/S12修复及相关真实节点接收，产品迁移未改；相关修复已随7f55技术主线合并推送，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md) |
| DEF-011 / D113-M3B-LOCK | M3b提前释放blocker导致注入竞态 | CLOSED_FOR_ISOLATED_BASELINE；S13持锁同步及真实1205/原业务断言已接受，产品2秒timeout未改；相关修复已随7f55技术主线合并推送，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md) |

原十五项累计15/15、H/旧SERVICE拒绝恢复/空identity回退、完整构建及新API/GW正向已按原范围接受；Frontend权限单项已关闭。统一候选来源、部署/业务恢复及其他未关闭风险仍待，见[当前状态](STATUS.md)与[验证检查点](../reports/FE-012-20-21-验证检查点与统一候选准备-20261002.md)。
