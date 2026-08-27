# FE012-04 文件传输 POC 脱敏回传模板

> 只在公司隔离环境复制并填写。回传前确认不含真实 IP、域名、医院名、VM 名称/ID、账号、
> 密码、Token、Cookie、证书内容、原始文件名、文件内容、屏幕截图或日志原文。每个字段只填
> `PASS`、`FAIL` 或 `PENDING`，并在下方写脱敏证据类别。

```text
POC_PACKAGE_OR_SOURCE_MATCH=
DYNAMIC_LEASE_POLICY=
WINDOWS_VIRTUAL_DRIVE=
UPLOAD_EVENT_ACCURATE=
DOWNLOAD_EVENT_ACCURATE=
DIRECTION_BLOCKING=
CONCURRENCY_LIMIT=
GLOBAL_CANCEL=
AUDIT_FAIL_CLOSED=
LEASE_DIRECTORY_ISOLATION=
CLEANUP_WITHOUT_RDP_BREAK=
POC_RESULT=
```

## 脱敏证据摘要

- 执行包文件名/外层 SHA-256：`仅填写包名和 SHA，不填写路径中的公司信息`
- 包内 `SOURCE-COMMIT.txt`：`40 位 SHA`
- Guacamole/guacd 版本：`仅版本号`
- Windows RDP 测试结果：`PASS / FAIL / PENDING；不写目标标识`
- 精确事件来源：`Guacamole 协议/扩展事件 / 未提供；禁止写 watcher 推断`
- 失败原因码：`稳定码，不填异常原文`
- 回滚/清理结果：`PASS / FAIL / NOT_RUN`
