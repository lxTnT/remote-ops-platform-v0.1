# P2-003C：Gateway 服务、幂等票据与事件可靠性

状态：`TODO`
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

## 允许修改目录

- `gateway/`
- `backend/app/guacamole/`
- `backend/app/api/`
- `backend/tests/`
- `docs/`
