# Guacamole POC 公司内网执行结果（脱敏模板）

> 在公司工作机复制本文件后填写。回传前必须人工确认不含真实 IP、主机名、账号、Token、密钥、医院标识或业务屏幕内容。

执行日期（UTC）：`YYYY-MM-DDTHH:MM:SSZ`
执行人角色：`公司内网操作员`
变更窗口：`已批准 / 未批准`

## Gate A：只读预检

- `preflight.sh`：`PASS / FAIL`
- Ubuntu 版本：`仅产品及版本号`
- Docker/Compose 可用：`是 / 否`
- 两台 Windows TCP/3389 可达：`2/2、1/2 或 0/2`
- 失败说明：`不得包含地址`

## Gate A2：Windows 执行前检查

- VM-1 Edition/Build：`已确认 / PENDING`
- VM-2 Edition/Build：`已确认 / PENDING`
- VM-1 RDP Host 能力：`已确认 / PENDING`
- VM-2 RDP Host 能力：`已确认 / PENDING`
- VM-1 授权合规：`IT已确认 / PENDING`
- VM-2 授权合规：`IT已确认 / PENDING`
- 厂商支持状态：`已核对 / PENDING`

## Gate B：部署

- `prepare.sh`：`PASS / FAIL`
- `deploy.sh`：`PASS / FAIL`
- `verify.sh`：`PASS / FAIL`
- Guacamole 仅回环监听：`PASS / FAIL`
- MySQL/guacd 无主机发布端口：`PASS / FAIL`
- 镜像版本：`Guacamole x.y.z / MySQL 8.0`
- 失败说明：`脱敏错误类别`

## Gate C：Windows 与权限

- Windows VM-1 浏览器 RDP：`PASS / FAIL`
- Windows VM-2 浏览器 RDP：`PASS / FAIL`
- 分辨率：`PASS / FAIL`
- 键盘与中文输入：`PASS / FAIL`
- 文本剪贴板：`PASS / FAIL`
- 断线重连：`PASS / FAIL`
- 会话持续性：`PASS / FAIL`
- 两目标不串用：`PASS / FAIL`
- 普通用户无法管理系统：`PASS / FAIL`

## Gate D：D-015 文件传输

- 全关闭：`PASS / FAIL`
- 仅上传：`PASS / FAIL`
- 仅下载：`PASS / FAIL`
- 上传和下载同时启用：`PASS / FAIL`
- 不同连接目录隔离：`PASS / FAIL`
- 测试目录清理：`PASS / FAIL`
- 确认测试期间未连接医院 VPN、未向医院资产传输：`是 / 否`

## 稳定性

- 30 分钟：`PASS / FAIL / NOT RUN`
- 2 小时：`PASS / FAIL / NOT RUN`
- 8 小时：`PASS / FAIL / NOT RUN`

## 回滚与遗留

- 回滚是否执行：`否 / --stop / --remove-data`
- 临时 Windows 账号是否撤销：`是 / 否`
- Guacamole 临时授权是否撤销：`是 / 否`
- 测试目录是否清理：`是 / 否`
- 遗留问题和风险变化：`脱敏描述`
