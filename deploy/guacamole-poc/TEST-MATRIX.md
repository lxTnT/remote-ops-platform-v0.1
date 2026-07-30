# Guacamole 与 Windows POC 验收矩阵

本矩阵由公司内网操作员执行。只记录 `PASS`、`FAIL`、时间和脱敏说明；不得记录真实 IP、账号、医院信息或屏幕内容。

## 执行前检查

| 检查 | VM-1 | VM-2 | 判定要求 |
|---|---|---|---|
| Windows Edition |  |  | 必须支持 RDP Host；不得只写“Windows 10” |
| Windows Build |  |  | 记录脱敏版本号并核对厂商支持状态 |
| Windows 授权合规 |  |  | 由 IT/采购确认；系统显示已激活不能替代授权证明 |
| RDP、NLA、防火墙 |  |  | 均确认后才能创建 Guacamole 连接 |

任一项未确认时状态保持 `PENDING`，不能进入“验收通过”结论。

## 连接配置

在 Guacamole 管理界面创建以下四个连接。Windows 凭据只在公司内网录入，使用临时低权限账号。

| 连接代号 | Windows | `enable-drive` | `disable-upload` | `disable-download` | 普通用户可见 |
|---|---|---:|---:|---:|---:|
| `WIN1-NO-FILE` | VM-1 | false | true | true | 是 |
| `WIN1-UPLOAD-ONLY` | VM-1 | true | false | true | 仅上传测试时授权 |
| `WIN1-DOWNLOAD-ONLY` | VM-1 | true | true | false | 仅下载测试时授权 |
| `WIN2-BOTH` | VM-2 | true | false | false | 是 |

启用虚拟磁盘的连接统一设置：

- `drive-name`: `POC-Transfer`
- `drive-path`: `/transfer/<本次测试的随机目录>`
- `create-drive-path`: `true`
- 每个连接使用不同且不可预测的目录名。
- 测试完成后先撤销普通用户权限，再清理对应目录。

Guacamole 普通用户只授予所需连接的 `READ` 权限，不授予系统管理、用户管理、连接管理或共享配置权限。

## 功能测试

| ID | 测试 | VM-1 | VM-2 | 证据要求 |
|---|---|---|---|---|
| RDP-01 | 浏览器进入独立 Windows 桌面 |  |  | 登录时间、结果 |
| RDP-02 | 分辨率随浏览器窗口调整 |  |  | 两个分辨率及结果，不截图敏感内容 |
| RDP-03 | 英文键盘、功能键、组合键 |  |  | 测试字符/按键结果 |
| RDP-04 | 中文输入法输入与切换 |  |  | 脱敏测试短句结果 |
| RDP-05 | 文本剪贴板双向复制 |  |  | 使用虚构文本，记录方向 |
| RDP-06 | 断开后在 15 分钟内重连 |  |  | 断开/重连时间、桌面状态 |
| RDP-07 | 浏览器关闭后 Windows 会话保持 |  |  | 重连后测试程序状态 |
| RDP-08 | 两连接目标不串用 |  |  | 使用本地 VM 标识，不记录 IP |
| AUTH-01 | 普通用户无法打开管理后台 |  |  | 拒绝结果 |
| AUTH-02 | 普通用户只能看到授权连接 |  |  | 可见连接代号列表 |

## 文件传输测试

仅使用新建的无敏感测试文件，例如 `poc-upload.txt` 和 `poc-download.txt`。不得连接医院 VPN，不得向医院资产传输。

| ID | 连接 | 预期结果 | 实际结果 |
|---|---|---|---|
| FILE-01 | `WIN1-NO-FILE` 上传 | 拒绝/无入口 |  |
| FILE-02 | `WIN1-NO-FILE` 下载 | 拒绝/无入口 |  |
| FILE-03 | `WIN1-UPLOAD-ONLY` 上传 | 成功 |  |
| FILE-04 | `WIN1-UPLOAD-ONLY` 下载 | 拒绝 |  |
| FILE-05 | `WIN1-DOWNLOAD-ONLY` 上传 | 拒绝 |  |
| FILE-06 | `WIN1-DOWNLOAD-ONLY` 下载 | 成功 |  |
| FILE-07 | `WIN2-BOTH` 上传和下载 | 均成功 |  |
| FILE-08 | 不同连接目录互相查看 | 不可见 |  |
| FILE-09 | 测试结束后目录清理 | 已清理且不复用 |  |

POC 只验证 Guacamole 原生方向开关和目录隔离。文件大小、类型、配额、病毒扫描、租约审计与自动清理需要 Phase 2 平台能力，不得将本 POC 结果表述为已经实现。
