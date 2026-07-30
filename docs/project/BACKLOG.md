# 项目待办

更新时间：2026-07-30

状态：`TODO` / `IN_PROGRESS` / `BLOCKED` / `DONE`  
优先级：`P0` / `P1` / `P2`

## Phase 0

| ID | 优先级 | 任务 | 负责人 | 状态 | 依赖/说明 |
|---|---|---|---|---|---|
| PM-001 | P0 | 建立项目管理与文档基线 | 项目经理会话 | DONE | V0.2 文档已存在 |
| PM-002 | P0 | 初始化 Git 和项目协作约束 | 项目经理会话 | DONE | main分支及首次基线提交已完成 |
| PM-003 | P0 | 建立远程管理平台个人飞书知识库及Git镜像 | 项目经理会话 | DONE | 按D-022建立混合目录、P0总结、踩坑、日志和后续阶段占位页 |
| POC-001 | P0 | 填写10家试点医院兼容性清单 | 用户/运维团队 | TODO | 医院名称可脱敏，但唯一编号需保留 |
| POC-002 | P0 | 申请测试服务器及确认硬件配置 | 用户/IT | DONE | 物理机已交付并安装Proxmox |
| POC-003 | P0 | 明确公司机房测试网段、出口和放行流程 | 用户/IT | IN_PROGRESS | 基础网络可用；具体医院VPN可达性仍需逐家验证 |
| POC-004 | P0 | 安装Proxmox并完成基础网络配置 | 用户/IT | DONE | Proxmox已安装并可创建VM |
| POC-005 | P0 | 创建Windows测试VM并确认授权/兼容版本 | 基础设施开发任务 | IN_PROGRESS | 10台Windows 10 VM已创建；授权和VPN兼容性待确认 |
| POC-006A | P0 | 在个人电脑生成Guacamole POC执行包、配置模板和回滚手册 | Phase 0开发任务 | DONE | 版本化ZIP、离线镜像、清单和SHA-256已生成 |
| POC-006B | P0 | 在公司工作机执行Guacamole部署并验证浏览器RDP | 用户/公司执行会话 | DONE | 两台Windows RDP、权限、交互、会话和D-015均通过；时间同步豁免 |
| POC-007 | P0 | 验证代表性医院VPN和堡垒机链路 | 运维团队/公司执行会话 | BLOCKED | D-021不适用于医院网络；必须先完成TIME-001/P0-003 |
| POC-008 | P0 | 进行8小时稳定性和断线重连测试 | 运维团队 | BLOCKED | 依赖 POC-007 |
| POC-009 | P0 | 输出兼容矩阵、网络放行与POC结论 | 项目经理会话 | TODO | 汇总 POC-001～008 |
| INFRA-001 | P0 | 安装Ubuntu全量基础包并记录版本 | 用户/公司执行会话 | TODO | 依据全量组件规划，不安装业务服务 |
| INFRA-002 | P0 | 配置Docker日志轮转、磁盘和QEMU Agent | 用户/公司执行会话 | TODO | 依赖INFRA-001 |
| INFRA-003 | P0 | 完成Ubuntu和Windows黄金快照/模板 | 用户/IT | TODO | 不包含真实医院账号和Secret |
| INFRA-004 | P1 | 确认正式监控、日志和备份方案 | 项目经理/IT | TODO | 优先复用公司现有平台 |
| TIME-001 | P0 | 按ADR-0023同步PVE/Ubuntu/Windows并完成验收 | P0执行会话/IT | IN_PROGRESS | PVE上游及首次时间对齐已完成；剩余持续源确认、24小时/重启/恢复验证和完整预检 |
| ADR-001 | P0 | 确认Windows工作空间Edition、Build、生命周期和授权 | 用户/IT | TODO | 安装大量VPN客户端和制作模板前完成 |
| ADR-004 | P1 | 验证并确认MySQL 8.4 LTS | 后端/Phase 0任务 | TODO | 替代当前8.0正式基线前需验证 |
| ADR-002 | P1 | 确认MySQL UUID存储形式 | 后端开发任务 | TODO | Phase 1 前完成 |
| ADR-003 | P1 | 确认凭据加密/密钥管理方案 | 用户/安全/后端 | TODO | 上线前必须完成 |

## Phase 1候选任务

以下任务尚未启动，只有 Phase 0 评审通过后才进入执行：

- DEV-001：初始化 Vue 3、FastAPI、MySQL 项目骨架。
- DEV-002：数据库迁移与核心领域模型。
- INT-001：飞书 OAuth 登录。
- INT-002：飞书多维表格医院主数据同步。
- FE-001：医院目录和远程环境页面。
- QA-001：状态机、权限、幂等和并发测试基线。

## 待用户提供

- 10 家试点医院的唯一编号和连接特征。
- 物理机 CPU、内存、存储、网卡和 Proxmox 版本信息。
- Ubuntu/Windows VM 的 CPU、内存、磁盘、IP规划及Windows授权情况。
- 飞书医院主数据表的字段清单；无需立即提供真实密钥。
