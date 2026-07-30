# ADR-0025：V1业务数据库采用MySQL 8.4 LTS

状态：ACCEPTED
日期：2026-07-30

## 背景

项目早期基线采用MySQL 8.0，主要原因是团队熟悉且POC可快速落地。进入Phase 1时，V1业务数据库尚未创建、没有需要迁移的业务数据。MySQL官方发布记录表明8.0已于2026年4月达到EOL；8.4属于长期支持（LTS）系列，更适合作为新建内部平台的长期基线。

Guacamole Phase 0 POC使用的独立MySQL 8.0容器只承载POC认证和连接配置，不是V1业务数据库。

## 决策

1. V1新建业务数据库直接采用MySQL 8.4 LTS，不再先以8.0建设后续再升级。
2. 使用InnoDB、utf8mb4和UTC会话时区，所有结构变更通过Alembic管理。
3. DEV-001验证SQLAlchemy、MySQL驱动、Alembic及基础备份恢复能力。
4. Guacamole POC的MySQL 8.0暂不在DEV-001中升级；正式生产化前单独验证Guacamole 1.6与MySQL 8.4、升级/恢复和回滚流程。
5. 不将POC的8.0数据目录直接挂载给8.4容器；升级必须使用受支持的检查、备份和迁移流程。

## 影响

- D-008中MySQL 8.0部分被本ADR和D-020替代；Vue 3与FastAPI选择继续有效。
- D-020转为`ACCEPTED`。
- Guacamole POC离线镜像包继续保留，作为历史可复现交付物，不代表正式版本。

## 依据

- MySQL官方将8.4定义为LTS系列，面向稳定功能集和更长支持周期。
- MySQL 8.0官方Release Notes记录其于2026年4月达到EOL。
- 当前V1业务库尚无数据，直接选择8.4的迁移成本最低。

