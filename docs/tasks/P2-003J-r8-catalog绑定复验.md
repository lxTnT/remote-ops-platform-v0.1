# P2-003J：r8 catalog 绑定复验

## 状态

`LOCAL DONE / COMPANY PENDING（r9 required）`

## 现场事实

r8 公司回传确认部署、同步、PVE、readiness、浏览器 redeem/handoff 和 Guacamole
数据库认证均通过；`POST /v1/extension/redeem` 返回 409，阶段结果为 `PARTIAL PASS`。
回传材料同时说明 readiness 已通过后又为 RDP 自签名证书加入 `ignore-cert=true`。

本机公开 HTTP 回归证明：运行 catalog 与 launch 绑定摘要一致时扩展 redeem 返回 200；
摘要变化时稳定返回 409 `GUACAMOLE_CATALOG_BINDING_MISMATCH`。该拒绝属于预期的
fail-closed 安全行为，不能改成成功。

## 范围

1. `p2-003e-precheck` 和 `p2-003e-record-readiness` 在应用检查前，必须比较公司主机
   catalog 与运行中 Guacamole 实际读取文件的 SHA-256；不输出路径、摘要或内容。
2. catalog 发生任意字节变化后，必须确认无活动会话，执行
   `reload-guacamole-catalog`，重新运行 precheck、记录 fresh gate，并创建全新的
   launch/ticket；旧 gate、launch 和 ticket 均不得重试。
3. r9 公司复验不得在 readiness 后追加 catalog 参数。当前允许键不含
   `ignore-cert`；Windows 测试 VM 证书按 R-045 由公司侧建立信任。若要接受
   `ignore-cert=true`，必须另行安全决策、修改 catalog allowlist 并重新冻结，不得现场绕过。
4. 保留 P2-003I 对 Compose `{}` 网络成员的修复，并以同一冻结 SHA 重建唯一 r9。

## 不在范围

- 不放宽 Gateway catalog digest、ticket、Cookie、TTL 或撤销门禁。
- 不回传 catalog、票据、Cookie、目标地址、凭据或摘要。
- 不把公司现场临时修改作为源码或正式验收证据。

## 本机验收

- SQL 持久化路径的完整 browser redeem/handoff/extension redeem：一致摘要 200。
- 同一路径摘要变化：409 `GUACAMOLE_CATALOG_BINDING_MISMATCH`。
- 运行 catalog 绑定脚本的匹配/不匹配 fixture 均通过，失败输出不泄露摘要。
- Gateway、Backend、Bash、PowerShell 5.1、P2-003 静态/负向和离线包门禁通过。

## 公司 Ubuntu 验收

1. 新目录解压 r9，核对 ZIP SHA、`SOURCE-COMMIT.txt`、Manifest 和镜像 revision。
2. 不修改包内脚本执行 preflight/deploy/status/validate。
3. 使用受信任 RDP 证书的受控 catalog，执行 reload → precheck → record-readiness。
4. 从验收页创建全新 launch，完成 extension redeem、RDP、事件、释放和清理。
5. 只回传稳定检查名、HTTP 状态、允许公开的错误码和 PASS/FAIL。

## 回滚

失败时停止新会话、释放精确租约并保留数据库卷；旧 r8/r9 候选不得回滚为正式包。
