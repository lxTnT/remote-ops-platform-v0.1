# ADR-0045：P2-003 运行 catalog 与 readiness 绑定门禁

- 状态：ACCEPTED（本机实现；公司待复验）
- 日期：2026-08-10
- 适用范围：P2-003E/J 公司受控 Guacamole 验收

## 背景

r8 在 readiness 与 browser handoff 通过后，扩展 redeem 返回 409。公司报告同时记录
catalog 为处理 RDP 自签名证书增加了参数。Gateway 将 launch 绑定到 readiness 时的
catalog SHA-256；Guacamole 扩展提交其运行时实际读取文件的 SHA-256。两者不同必须拒绝。

## 决策

1. 保留 Gateway 的 `GUACAMOLE_CATALOG_BINDING_MISMATCH` 409，不放宽为成功。
2. precheck 和 record-readiness 必须先验证主机 catalog 与运行中 Guacamole 文件完全一致。
3. catalog 任意变化都要求 Guacamole-only reload、fresh precheck、fresh gate 和新 launch/ticket。
4. 校验过程不输出 catalog 路径、内容或摘要。
5. 原始基线不接受 `ignore-cert`；短期 P2 受控测试例外由后续 ADR-0046/D-054 明确限定，
   不改变本 ADR 的摘要绑定和变更后重建顺序。

## 后果

旧 gate/ticket 在 catalog 变化后不可继续使用；现场会更早得到明确的 reload 指令，避免到
Guacamole SSO 最后一步才发现不一致。该本机实现不等于公司闭环通过。
