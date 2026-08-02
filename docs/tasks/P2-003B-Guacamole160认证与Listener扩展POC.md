# P2-003B：Guacamole 1.6.0 认证与 Listener 扩展 POC

状态：`TODO`
负责人：后端/Guacamole 扩展开发

## 范围

- 验证 Guacamole 1.6.0 自定义认证扩展能把短期受控声明绑定到一条已有连接。
- 验证 `TunnelConnectEvent`、`TunnelCloseEvent` 能稳定取得 tunnel UUID、
  connection ID 和 launch reference。
- 验证事件认证、重复事件、扩展重启和事件发送失败行为。

## 非范围

- 不引入共享管理员/service account 作为默认方案。
- 不访问医院网络或真实凭据。
- 不实现医院资产级代理。

## 依赖

- P2-003A 已冻结的浏览器入口合同。
- Guacamole/guacd 1.6.0 P0 镜像和脱敏测试连接。

## 验收

- 连接、断开、重复连接、错误连接映射和不同租约复用均有可重复证据。
- 扩展 JAR 与 Guacamole 1.6.0 版本绑定并通过 checksum 校验。
- 不记录 Token、密码、医院地址或 VM/IP。

## 现场门禁/回滚

- 先在个人电脑脱敏 POC，再在公司 Ubuntu 受控环境验证。
- 扩展失败时回滚到 P0 只读验证形态，不删除业务数据库和审计。

## 允许修改目录

- `gateway/guacamole-extension/`（新增）
- `deploy/guacamole-poc/`（仅兼容性配置）
- `docs/`
- `backend/tests/`
