# FE012-04G v0.5.5-rc2 文件传输 POC 脱敏回传模板

> 只在公司隔离环境复制并填写。回传前确认不含真实 IP、域名、医院名、VM 名称/ID、账号、
> 密码、Token、Cookie、证书内容、原始文件名、文件内容、屏幕截图或日志原文。每个字段只填
> `PASS`、`FAIL` 或 `PENDING`，并在下方写脱敏证据类别。

```text
POC_PACKAGE_OR_SOURCE_MATCH=PENDING
DYNAMIC_LEASE_POLICY=PENDING
WINDOWS_VIRTUAL_DRIVE=PENDING
UPLOAD_EVENT_ACCURATE=PENDING
DOWNLOAD_EVENT_ACCURATE=PENDING
DIRECTION_BLOCKING=PENDING
CONCURRENCY_LIMIT=PENDING
GLOBAL_CANCEL=PENDING
AUDIT_FAIL_CLOSED=PENDING
LEASE_DIRECTORY_ISOLATION=PENDING
CLEANUP_WITHOUT_RDP_BREAK=PENDING
POC_RESULT=PENDING
```

## 本机合同状态（不属于公司 12 字段）

本机门禁只证明包结构、隔离路径、Compose 与 POC JAR 归属。它不证明
Windows RDP 或公司环境行为；`LOCAL_CONTRACT_EXACT_PROTOCOL_SOURCE` 在本机保持
`PENDING`。

```text
LOCAL_CONTRACT_SCOPE=PASS
LOCAL_CONTRACT_COMPOSE_ISOLATION=PASS
LOCAL_CONTRACT_RUNTIME_REALPATH=PASS
LOCAL_CONTRACT_COMPANION_TLS=PASS
LOCAL_CONTRACT_JAR_BINDING=PASS
LOCAL_CONTRACT_ARCHIVE_ENTRIES=PASS
LOCAL_CONTRACT_EXACT_PROTOCOL_SOURCE=PENDING
```

## 脱敏证据摘要

- 执行包文件名/外层 SHA-256：`仅填写包名和 SHA，不填写路径中的公司信息`
- 包内 `SOURCE-COMMIT.txt`：`40 位 SHA`
- Guacamole/guacd 版本：`仅版本号`
- Windows RDP 测试结果：`PASS / FAIL / PENDING；不写目标标识`
- 精确事件来源：`Guacamole 协议/扩展事件 / 未提供；禁止写 watcher 推断`
- 失败原因码：`稳定码，不填异常原文`
- 回滚/清理结果：`PASS / FAIL / NOT_RUN`

## rc2 外来协议流证据

- 真实向量：`filesystem → stream-index body/ack → audio → clipboard → 未注册 blob/end/ack/error`
- client/server 两方向：`PASS / FAIL / PENDING`
- tunnel/RDP 保活且无 `FILE_TRANSFER_STREAM_NOT_STARTED`：`PASS / FAIL / PENDING`
- 事件来源：`Guacamole 协议 decorator / 扩展事件；禁止 watcher 推断`
