# P0-002：Guacamole与Windows工作空间验证

状态：待执行  
执行方式：建议由独立Phase 0 Codex会话负责  
验收方：当前项目经理会话

## 已有环境

- 公司机房物理机 1 台。
- Proxmox 已安装并可用。
- Ubuntu 20.04 VM 1 台，拟作为POC管理节点。
- Windows 10 VM 10 台，拟作为远程工作空间。
- 基础网络可用。

真实IP、账号、Token和密码不得写入Git或任务报告。

## 任务范围

1. 只读盘点Proxmox、Ubuntu和Windows VM基础信息。
2. 确认Ubuntu VM的Docker/Compose部署条件；若需修改系统，先记录变更方案。
3. 在Ubuntu VM部署最小Guacamole POC。
4. 接入1台Windows 10 VM，完成浏览器RDP验证。
5. 验证分辨率、键盘、中文输入、剪贴板、断线重连和会话持续性。
6. 按D-015验证受控文件上传/下载能力，但不向医院资产传输文件。
7. 接入第二台Windows VM，确认连接配置不会串用。
8. 输出部署步骤、配置模板、测试证据、风险和回滚方式。

## 不在本任务范围

- 不开发Vue/FastAPI业务平台。
- 不配置飞书登录或医院主数据同步。
- 不自动登录VPN，不处理验证码或MFA。
- 不绕过医院堡垒机。
- 不把真实环境配置提交到仓库。

## 验收标准

- 至少2台Windows 10 VM可分别通过浏览器进入。
- 普通用户不能进入Guacamole管理后台。
- 断开后能够按预期重新连接，不产生错误的并发会话。
- 文件传输能力可单独关闭，启用时具备路径隔离和清理说明。
- 形成可复现部署文档和测试报告。

## 交付位置

- 部署材料：`deploy/guacamole-poc/`
- POC报告：`docs/reports/guacamole-windows-poc.md`
- 新技术决策：`docs/adr/`
- 项目风险变化：提交给项目经理更新 `docs/project/RISKS.md`

