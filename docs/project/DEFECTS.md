# 本批缺陷台账

更新：2026-09-28。范围仅FE-012-20/21组合候选相关条目；未列出的其他缺陷不代表不存在或已关闭。本机、隔离接受、main集成及部署/发布状态分别记录。

| 编号 | 问题 | 当前状态与依据 |
| --- | --- | --- |
| DEF-006 | 资源容量摘要文字与旧状态颜色可能矛盾 | OPEN / 原本机非阻断观察，未在本批修复；保留准确文字及申请门禁，见[映射](../reports/FE-012-20-21-组合候选源码与证据映射-20260928.md) |
| DEF-007 | worker静态validator未严格拒绝额外网络 | OPEN / 原本机非阻断测试防线缺口；当前Compose字节继承，组合候选仍须实际核精确网络/secret，不用静态PASS代签，见[映射](../reports/FE-012-20-21-组合候选源码与证据映射-20260928.md) |
| DEF-008 | 旧head退base测试与审计保留合同冲突 | CLOSED_FOR_ISOLATED_BASELINE；71c26af的分段迁移/审计保留/真实Alembic连接FK见证已接收，见[核心收口](../reports/FE-012-20-core隔离门禁收口-20260920.md)；不代表组合合法回退或部署通过 |
| DEF-009 / W20-S01 | 旧writer工具窗口中间快照未导出 | HISTORICAL_EVIDENCE_GAP；旧Standards缺证不倒签PASS，原20例功能/清理记录保留。D112/D113后不作为原七节点默认重跑前置；七节点接收不补造旧缺失字段，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md) |
| DEF-010 / D113-SEED | M1/M2M3测试重复插入迁移singleton | CLOSED_FOR_ISOLATED_BASELINE；S11/S12修复及相关真实节点接收，产品迁移未改；本候选包含修复，未合main/push，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md) |
| DEF-011 / D113-M3B-LOCK | M3b提前释放blocker导致注入竞态 | CLOSED_FOR_ISOLATED_BASELINE；S13持锁同步及真实1205/原业务断言已接受，产品2秒timeout未改；本候选未合main/push，见[七节点收口](../reports/FE-012-20-D113-ProfileB七节点累计收口-20260928.md) |

原L4B/L5十五项为未闭合覆盖，状态 `PENDING_MAPPING`，不归为已修产品缺陷、不自动新增测试项目。其逐保证映射及H/SERVICE/镜像/回退剩余门禁由下一轮PM冻结，见[当前状态](STATUS.md)。
