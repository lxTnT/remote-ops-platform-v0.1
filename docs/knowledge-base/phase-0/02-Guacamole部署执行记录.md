> 最后同步：2026-07-30

## 执行路径

个人电脑生成 Guacamole POC 脚本包和独立离线镜像包，均附带清单与 SHA-256。公司工作机校验后传入 Ubuntu 24.04 管理 VM，由操作员执行预检、准备、部署、验证和脱敏取证。

## 部署组成

- Apache Guacamole 1.6.0
- guacd 1.6.0
- MySQL 8.0（只用于 Guacamole POC）
- Docker Compose

Guacamole 仅发布到 Ubuntu 回环地址；MySQL 和 guacd 不发布主机端口。后端网络设置为 internal，Guacamole 使用独立入口网络，guacd 使用独立 RDP 出口网络。数据库密码通过文件型 Secret 注入。

## 执行门禁

1. 校验 ZIP 与镜像包 SHA-256。
2. 完成只读预检并确认目标 Windows VM。
3. 在公司环境生成真实配置和随机 Secret。
4. 导入离线镜像并生成 Guacamole 数据库初始化脚本。
5. 启动三项服务并验证健康状态和端口暴露。
6. 通过 SSH 隧道从公司工作机访问 Guacamole。
7. 完成 RDP、权限、会话和文件传输测试。
8. 导出脱敏证据并清理测试材料。

## 权威来源

- `deploy/guacamole-poc/COMPANY-RUNBOOK.md`
- `deploy/guacamole-poc/README.md`
- `deploy/guacamole-poc/PACKAGE-TRANSFER.md`
- `deploy/guacamole-poc/OFFLINE-IMAGES.md`
