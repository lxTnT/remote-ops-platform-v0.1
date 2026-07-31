# 项目状态

更新时间：2026-07-31
总体状态：Phase 0 PASS WITH FOLLOW-UP（已退出）
当前阶段：Phase 1 — 平台基础
健康度：黄色（允许基础开发；正式医院联调仍有网络、稳定性和授权门禁）

## 已完成

- 明确产品定位、MVP边界和10家医院试点范围。
- 形成 V0.2 产品、架构、调度、集成、安全和验收文档。
- V1业务数据库已按D-020/ADR-0025确定为MySQL 8.4 LTS；Guacamole POC独立MySQL 8.0暂时保留。
- 当前主会话确定为项目经理/产品负责人会话。
- 建立路线图、待办、决策和风险管理机制。
- 已初始化 Git `main` 分支、项目级 Codex 协作约束和首次基线提交。
- 已生成基础设施与网络 POC 任务书及信息收集模板。
- 公司机房物理机已安装Proxmox。
- Proxmox上已创建1台Ubuntu 24.04 VM和10台Windows 10 VM。
- 基础网络可用。
- 已确认环境分工：个人电脑本地开发，公司工作机受控执行，Proxmox承载POC环境。
- 已确认个人电脑到公司工作机采用受控文件传输，交付物使用版本化ZIP和SHA-256校验。
- 个人电脑已安装并验证Docker Desktop 4.84.0、Docker Engine 29.6.2、Buildx 0.35.0、WSL2/Linux containers和`linux/amd64`构建能力；仅用于脱敏代码的镜像构建与本地验证。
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

## Phase 1正在进行

- DEV-001前后端基础工程已通过项目经理代码审查并合入`main`：Vue 3、FastAPI、MySQL 8.4配置、Alembic迁移及测试基线已建立；精确新总包已在公司Ubuntu完成默认命令验收。
- 已发现并纠正r3交付包未覆盖Ubuntu 24.04执行端的问题；r4已加入Ubuntu执行手册、前置检查和MySQL 8.4运行时验收脚本。
- DEV-001-IMG已登记：公司Ubuntu不下载镜像，需从独立Docker构建环境离线交付`linux/amd64`镜像包后再执行DEV-001-DB。
- DEV-001-IMG个人Docker构建、`linux/amd64`镜像导出、Manifest/SHA/revision校验已完成；公司Ubuntu导入和运行验收已完成。
- DEV-001-PKG已生成修复后的单一总交付ZIP，包内直接包含代码、根级`deploy/`、离线镜像TAR、Manifest/SHA、源码绑定和公司交付说明；公司工作机不再接收多个最终压缩包。
- DEV-001-DEPLOY统一入口已完成并纳入总包：`ubuntu-deploy.sh`在Compose检查时显式展开`validation` profile，但启动目标仍只有MySQL；`validate`才执行迁移、回滚和备份恢复。精确新包已在公司Ubuntu按默认命令复验通过。
- DEV-002数据库领域模型开发已完成并合入`main`（`50642d3`）：Alembic revision `20260731_0002`，包含9张核心表、UUID `BINARY(16)`、固定/池化归属约束、租约占用槽位约束和审计模型；本地 Docker MySQL 8.4 已通过表属性、外键、索引、UTC、双连接并发、迁移往返和备份恢复检查。
- DEV-002修复后单一交付包已生成：`DEV-002-MySQL84-runtime-v0.2.0-r2.zip`；源码、镜像和Manifest绑定主线 `50642d3`，外层SHA为 `01bdabcbd350ad7b2dc9bc97c1e30fd53af33b14ce3232df14af69c5a5303705`。
- DEV-002当前仍待公司 Ubuntu 的真实 MySQL 8.4 运行时验收；在 `upgrade → downgrade → upgrade`、并发约束和备份恢复取得脱敏证据前，不关闭任务或宣称运行时通过。
- 2026-07-31已完成公司Ubuntu Docker Hub网络检查：DNS可解析，但Registry HTTPS被重置、Auth HTTPS超时；在线拉取方案确认不可用，记录见`docs/development/DEV-001-IMG-network-check-20260731.md`。
- DEV-001已最终验收；旧包曾使用一次性`COMPOSE_PROFILES=validation` workaround，修复后的精确新包已无需该变量并通过默认`deploy`和`validate`。
- 准备10家试点医院兼容矩阵和正式上架网络复验资料。
- 跟踪正式上架换IP后的网络准入、热点医院验证及全量Windows授权。

## 下一步

1. 归档DEV-001公司脱敏验收证据并完成本地知识库/飞书状态同步。
2. 在公司 Ubuntu 对 DEV-002 执行真实 MySQL 8.4 迁移、回滚、并发约束和备份恢复验收。
3. 正式上架后按最终报告第9节执行换IP强制复验。
4. 医院联调前关闭D-024所列FOLLOW_UP门禁。

## 当前阻塞

Phase 1本地基础开发无立即阻塞。正式医院联调仍需：

- 至少3家代表性试点医院的连接资料可用于受控测试。
- Ubuntu与Windows VM的管理地址、访问方式由执行人员安全获取，不写入Git。
- 正式上架换IP后的NTP、RDP、Guacamole和网络权限复验。
- 热点医院链路以及代表性医院30分钟/2小时/8小时稳定性验证。
- 全部目标Windows工作空间的版本生命周期和授权盘点。

## 本周建议结果

- 在公司环境完成MySQL 8.4 LTS运行时迁移、回滚和备份恢复验证。
- DEV-002代码开发已完成；下一步为公司 MySQL 8.4 运行时验收，再决定是否启动 INT-001/INT-002、FE-001 和 QA-001 的并行实现。
- 建立D-024 FOLLOW-UP跟踪清单。
