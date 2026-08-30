# FE-012-04B v0.5.1 公司 AI 执行说明

本轮只验证 `FE-012-04-POC-NON-DELIVERY-v0.5.1.zip`，它是非交付 POC，不是正式
`v0.9.0-r1`。从全新目录执行包内 `COMPANY-POC-RUNBOOK.md`，不得复用 v0.5.0 容器、网络、卷或
运行目录，不得编辑包、手工改网络、手工灌 SQL、替换 JAR、运行包外代理或绕过失败门禁。

首先校验外层 `.sha256`、包内 Manifest 和 `SOURCE-COMMIT.txt`；然后严格按 runbook 执行
load-images、prepare、preflight、deploy、status、validate。`validate` 必须先证明 8184/8443 由
本次 Compose 的精确 Guacamole/companion 容器发布，再执行 HTTPS handoff 和 ROOT tree 烟测。
任一门禁失败立即停止并回传，未执行字段保持 `PENDING`。

公司 12 字段唯一口径：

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

回传两份 Markdown：本轮详细报告与 `CURRENT-VALIDATION.md`。顶部必须只保留 v0.5.1 当前状态，
v0.5.0 移入历史。回传必须脱敏，不含真实 IP、域名、医院、VM、账号、凭据、Token、Cookie、证书、
原始文件名、文件内容或日志原文。
