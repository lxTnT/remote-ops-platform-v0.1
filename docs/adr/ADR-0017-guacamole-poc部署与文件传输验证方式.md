# ADR-0017：Guacamole POC 部署与文件传输验证方式

状态：ACCEPTED
日期：2026-07-30

## 背景

Guacamole POC 位于公司内网，当前 Codex 执行环境位于个人家庭网络，不能直接安全访问 Proxmox、Ubuntu 或 Windows VM。公司 Windows 工作机不能运行 Codex，但可以运行 PowerShell、SSH 和浏览器。

## 决策

1. 使用“个人电脑编写无秘密部署包、公司工作机人工执行”的双阶段方式。
2. POC 使用 Apache Guacamole 1.6.0 官方 `guacamole/guacamole` 与 `guacamole/guacd` 容器，以及独立 MySQL 8.0 容器；数据库密码通过容器 Secret 文件挂载。该 MySQL 8.0 只用于 Guacamole POC，V1 业务数据库将另行验证 MySQL 8.4 LTS。
3. Guacamole Web 端口只绑定 Ubuntu 回环地址；公司工作机通过 SSH 本地端口转发访问。MySQL 与 guacd 不发布主机端口。
4. 普通测试用户不具有管理权限，只授予指定连接的使用权限。
5. Phase 0 通过不同 Guacamole 连接配置验证 `enable-drive`、`disable-upload` 和 `disable-download` 的独立效果；每个测试连接使用不同临时目录。
6. 真实地址和凭据只在公司内网录入，不进入 Git、报告或个人电脑。

## 原因

- 不为 POC 暴露公司基础设施管理面。
- 官方容器部署可复现，且不需要在 Ubuntu 24.04 上编译 guacd。
- 分离的连接配置能在没有业务平台动态策略的 Phase 0 验证 Guacamole 原生方向开关。
- 回环绑定与 SSH 隧道满足最小网络暴露原则。

## 影响与限制

- 当前交付包不能代替公司内网实测，所有体验类结论必须由人工矩阵证明。
- Guacamole 连接级目录并不等同于 V1 的租约级自动目录生命周期。
- POC 尚不实现单文件大小、会话配额、扩展名、病毒扫描、传输审计和自动清理；这些仍属于 Phase 2 平台能力。
- RDP 凭据若录入 Guacamole 数据库，应使用临时 POC 账号，并在测试结束后撤销。
- POC 管理 VM 已确认为 Ubuntu 24.04；容器版本升级与正式环境 TLS 终止方案仍需后续评审。

## 验证条件

D-017 的执行模式已经生效，但 Guacamole 技术 POC 结论仍须等待公司内网完成两台 Windows RDP、普通用户权限、四种文件传输组合、目录隔离和清理测试。
