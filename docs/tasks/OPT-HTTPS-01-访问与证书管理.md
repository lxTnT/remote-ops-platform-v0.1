# v0.54.0 访问与证书管理

2026-12-24 用户批准，基线 `b6891512`、分支 `codex/https-settings-054`、DEV-FAST-20261012。开发及独立验证通过后授权部署，保留原 IP、443、HTTP 跳转、证书、信任、业务配置及电源偏好。本次不切域名、不导入公司私钥、不改 DNS。现场无临时栈或故障注入。未获得独立主机验证的入口变更须在主机侧隔离，不能从页面绕过。原入口优先，未配置域名不阻断升级、应用启动及登录。

管理员「系统设置 → 访问与证书」。OPT-HTTPS-01 当前入口和实际 TLS 证书元数据；02 上传 PEM 证书链（.pem/.crt/.cer）及可选的未加密 PEM 私钥；03 目标 IP 或 ASCII DNS 主机名、固定 HTTPS 443、DNS 与当前入口目标一致性检测、草稿与显式切换；04 仪表盘到期提醒（≤30、14、7 天，已过期、未知）；05 同地址证书独立轮换与重载核验；06 版本记录、将历史版本恢复为待校验草稿、应用失败恢复、主机应急恢复；07 管理变更审计；10 当前密钥复用与服务器预置密钥别名。不做 PFX/JKS、CSR、自动签发或客户端信任变更。

接口 `/api/v1/admin/settings/https` GET；同路径 POST `/draft`、`/check`、`/discard`、`/restore`、`/apply`。沿用 ADMIN、写操作 CSRF、no-store。JSON：变更提交 `revision`（64 位小写十六进制）；draft 再含 `host`、`certificate_pem`（省略则复用当前证书）、`key_mode`（CURRENT/UPLOAD/PRESET）、`private_key_pem` 或 `preset` 按需；restore 加 `version`（32 位小写十六进制），apply 加 `confirm_host`（必须匹配草稿）。check 有草稿时重验草稿，总是核对当前。所有成功返回视图：

```text
{revision, current:Entry, draft:Entry|null, history:Entry[], presets:string[], can_apply:boolean, block_reason:string|null, operation:string|null}
Entry={version:string,host:string,observed_at:string|null,expires_at:string|null,issuer:string|null,subject:string|null,fingerprint:string|null,domains:string[],dns:string,checks:string[],created_at:string|null}
```

时间 UTC ISO。dns=MATCH/UNKNOWN/MISMATCH/IP；checks 是阻断代码数组（空为通过），DNS_PENDING/DNS_MISMATCH/NAME_MISMATCH/EXPIRED/NOT_YET_VALID/CHAIN_INVALID/KEY_MISMATCH/INVALID_USAGE/UNAVAILABLE/DRIFT。block_reason=VALIDATION_REQUIRED/DOMAIN_PENDING/MAINTENANCE_REQUIRED/BUSY/RECOVERY_REQUIRED/NO_DRAFT/CHECK_FAILED 或 null。operation 为操作编号或 null。错误固定 HTTPS_INVALID_INPUT/HTTPS_CONFLICT/HTTPS_UNAVAILABLE/HTTPS_APPLY_BLOCKED/HTTPS_APPLY_FAILED。严禁回显、记录原始表单、PEM、密钥、路径。页面显示实际状态、差异、保存、检测和二次确认，操作失败可重读。

API 使用现有 onboarding 私有目录下独立 `https.sock`，4 字节大端长度＋UTF-8 JSON（最多 256 KiB，单请求）。请求 `{action,actor_id,payload}`，action 小写 get/draft/check/discard/restore/apply，actor_id 为服务端认证的管理员 UUID；响应 `{ok:true,view:...}` 或 `{ok:false,code:...}`。独立 root 服务校验 API 容器对端、限制输入并串行执行，私有版本与运行时分离。公开元数据按白名单投影。密钥只写宿主受控目录，预置别名不能是路径。草稿必须绑定基准、防旧版本覆盖；保存/检测均不发布。域名切换需主机侧另行开放、排空活动，使用统一配置流程同步三处来源、Nginx 和 HTTP 跳转，明确维护与恢复。保留上一有效版本；结果未知时禁止自动重放。

本机合成证书和 API 覆盖当前 IP、域名未就绪、错误材料、过期、旧版本、撤销、保密、权限、提醒、回退。真实修改入口、跨服务切换和故障恢复另在独立环境验证；上线前校验回退材料及实时空闲，部署后回读 HTTPS、跳转、证书指纹、服务、配置与数据。不把功能部署记为实际域名切换。

## 本版安装、限制和恢复

1. 在当前版本正式启用、登记主机配置已指向当前版本后运行 `scripts/remoteops https prepare`。该命令使用现行 IP 和原 CA 固定信任基线，不发布草稿。将受校验的 `systemd/remote-ops-https.service` 的 `@RUNTIME_ROOT@` 替换为实际版本目录，安装并启用，验证 `scripts/remoteops https verify`、服务状态和私有套接字。后续升级只更新服务指向，保留私有目录及信任基线。回退至不含本功能的旧版时先停止并禁用该服务。
2. 原 IP 兼容部署不创建发布授权、服务写入入口的权限或环境覆盖。预置别名仅来自主机私有目录 `managed/presets` 下 root 私有 `.key` 文件。API 只获得别名，不读取预置文件。草稿只由当前管理员权限操作，检测不改变 DNS 和入口。
3. 后续独立 Linux 验收后另行批准真实切换。需主机受控单元覆盖及与运行源码、草稿 revision、是否改地址精确对应的 root 私有批准。入口维护前后检查 HTTPS、跳转、浏览器来源、登录与 RDP。切换有独立操作编号，应用受理和最终成功分开；操作目录保留原入口、候选、意图与结果回执。
4. 结果未知不得再次发布。按原操作编号核对命令日志、应用配置指针、服务及生效证书；若仍在维护中，先按原配置操作完成恢复、确认服务和入口。停止证书管理服务后运行 `scripts/remoteops https recover <操作编号>`，只在原状或目标状态有完整证据时登记结果，随后启动服务并执行 verify。禁止从任意备份覆盖未知配置。
