# ADR-0046：P2 受控测试临时允许忽略 RDP 证书

2026-10-19补充：人类批准FE013-C2-TEST-RDP-EXCEPTION-20261019，仅既有C2私有选择的唯一测试连接使用原管理员RDP账号，替代本目标最小权限条件，保持NLA及范围/撤销条件。见[决策](../project/DECISIONS.md)与[实际接收](../reports/FE-013-C2-rc4公司部分验收接收-20261017.md)。其余连接仍遵循下方通用条件；管理员不冒最小权限，本条不修改冻结程序/材料。

- 状态：ACCEPTED（短期例外；本机实现完成，洁净复验待完成）
- 日期：2026-08-10
- 责任人：项目经理
- 适用范围：公司内网 P2 验收、指定脱敏 Windows 测试 VM

## 背景

Windows 测试 VM 当前使用自签名 RDP 证书，短期内无法完成受信任证书部署。r9 公司现场
通过临时修改 catalog allowlist 和脚本挂载加入 `ignore-cert=true` 后，完整 SSO、RDP、
事件和租约链路通过；但该现场修改不满足冻结包不可变门禁。

## 决策

1. 短期内允许受控 catalog 使用 `ignore-cert=true`。
2. 仅限公司内网、指定 `TEST` 环境、`DEDICATED` 实例和最小权限测试账号；保持
   `security=nla`，不得同时降级认证或关闭 NLA。
3. 不适用于医院网络、预生产、生产或普通运维连接；不得扩展为全局默认值。
4. 必须在个人电脑源码 allowlist、正负测试、手册和交付包中正式实现；公司现场不得继续
   修改 Python、Shell、容器挂载或数据库绕行。
5. catalog 任意变更后仍执行 reload → fresh precheck → fresh gate → 新 launch/ticket，
   ADR-0045 的摘要绑定门禁保持不变。
6. 后续 Windows VM 具备受信任证书时移除该参数并重新验证；R-045 在此之前保持 OPEN。

## 范围证明方式

不在含认证材料的 Catalog 中复制业务分类，也不根据医院名称或 connection ID 推断。
readiness 必须由 Fixture 的远程环境 UUID 查询平台数据库，并同时证明环境为 `TEST`、策略为
`DEDICATED`、状态为 `ENABLED`；任一证明缺失即拒绝 `ignore-cert`。Catalog 中该键仅接受
大小写精确的 `true`，且不能替代 `security=nla`。

## 失效条件

- 进入医院网络、预生产或生产；
- 测试对象不再是批准的脱敏专用 VM；
- 安全责任人撤销例外；
- Windows VM 已部署受信任证书。

## 后果

该例外接受测试环境中的中间人证书风险，但不接受凭据扩散、NLA 降级或包外修改风险。
r9 的功能证据可记为 `PASS WITH EXCEPTION`，正式交付仍需 r10 洁净复验。
