# P2-003A：Gateway 浏览器入口与启动合同

状态：`IN_PROGRESS`
负责人：项目经理/架构评审

## 范围

- 冻结 API→Gateway 的启动请求/响应 schema。
- 冻结 `launch_reference` 的 TTL、幂等、重复兑换、过期和冲突行为。
- 冻结浏览器一次性入口如何兑换为 Guacamole 会话，不在 URL 中暴露长期
  Token、密码或完整敏感连接信息。
- 冻结 Gateway→API connect/disconnect 事件字段、认证和重试语义。

## 非范围

- 不实现 Gateway 服务。
- 不实现 Guacamole Java 扩展。
- 不生成交付 ZIP。

## 依赖

- ADR-0034。
- 现有 `POST /api/v1/leases/{id}/launch` 和内部事件 API。
- P2-001 租约状态机、P2-003 当前 Provider。

## 验收

- 契约包含正常、重复、过期、冲突、未授权和 Gateway 不可用场景。
- 明确浏览器入口的首用、刷新、断开后重连和回收行为。
- 可映射到自动化契约测试和公司现场检查命令。

## 现场门禁

- 至少一次真实浏览器入口兑换，不使用 Fake 结果替代。

## 回滚/交付

- 未冻结前只允许临时设计文件，不生成正式包。
- 交付为版本化源码和测试，随最终 P2-003 总 ZIP 一次交付。

## 允许修改目录

- `docs/tasks/`
- `docs/adr/`
- `docs/project/`
- `backend/tests/`（仅契约测试）
