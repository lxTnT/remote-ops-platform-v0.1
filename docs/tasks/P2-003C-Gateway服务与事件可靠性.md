# P2-003C：Gateway 服务、幂等票据与事件可靠性

状态：`FOLLOW_UP`
负责人：后端开发

## 范围

- 实现固定 `/v1/launches` Gateway 服务及浏览器入口兑换端点。
- 实现 launch reference 的短期票据、幂等、冲突拒绝、TTL 和一次性兑换。
- 实现 Gateway→API 的 connect/disconnect 事件转发、校验、重试和可恢复状态。
- 默认 fail-closed，错误响应不泄露外部原文、Token、密码或目标地址。

## 非范围

- 不提供任意 URL/method 代理。
- 不访问 Guacamole 管理 API、MySQL 或 guacd 后端网络。
- 不实现 VPN、堡垒机或医院资产代理。

## 依赖

- P2-003A、P2-003B 完成并冻结。
- 当前 API Provider 和 MySQL 8.4 迁移基线。

## 验收

- API→Gateway 固定 POST 正常/失败/超时/TLS/重复场景。
- 浏览器一次性入口真实兑换并绑定单连接。
- 事件重试、Gateway 重启、重复事件不制造重复 RemoteSession。
- API 缺少事件密钥时，启动在入口处 fail-closed。

## 回滚/交付

- 可独立停止 Gateway；应用回退为 Unavailable Provider。
- 代码、测试、镜像和配置模板只进入最终 P2-003 总 ZIP。

## 本地实现与证据（2026-08-03）

本地实现已提交 `4b6bf00`。已覆盖独立 Gateway、短期票据、同 attempt 幂等兑换、授权/提交握手、断线重连 claim、事件 outbox、canonical body、重试/死信、SQLStore 恢复、撤销墓碑、错误安全头和 fail-closed handoff allowlist。

本地门禁：Gateway 27 passed；backend 135 passed、10 skipped；Gateway/backend Ruff、format、mypy 和 compileall 通过；Gateway Alembic SQLite upgrade/downgrade/reupgrade 通过。新增扩展 redeem/event HTTP 合同、HttpOnly ticket Cookie 和连接事件幂等测试。

上述仅为个人电脑本地证据，不代表公司环境或真实 Guacamole 现场通过。MySQL 8.4 双连接并发、Gateway/Worker Compose 与重启、真实浏览器 handoff 路径、Guacamole tunnel 生命周期及公司 Ubuntu 脱敏证据转入 P2-003D/E；取得前保持 `FOLLOW_UP`。

## 允许修改目录

- `gateway/`
- `backend/app/guacamole/`
- `backend/app/api/`
- `backend/tests/`
- `docs/`
