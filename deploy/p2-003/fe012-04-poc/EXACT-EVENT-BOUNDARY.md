# FE012-04 精确文件事件边界

Guacamole 1.6 的公开 `Listener` 接口可观察 tunnel connect/close，但本 POC 当前没有公开、
可审计的虚拟磁盘上传/下载 start、complete、fail、cancel 事件来源。目录新增、目录大小变化、
定时扫描或 watcher 只能作为近似信号，不能写入正式审计，也不能证明“完成”或“取消”。

因此 Java `Fe01204TransferEventBridge` 只接受 `ExactEventSource`，并要求实现明确声明
`isExact()=true`。source 缺失或声明为 watcher-like 时抛出稳定
`EXACT_EVENT_SOURCE_UNAVAILABLE`；不会向租约状态机报告伪造的事件。Python `TransferController`
使用同一门禁。

公司 POC 只有在真实 Windows RDP 上拿到扩展/协议事件的 start/complete/fail/cancel 脱敏证据后，
才能把两个准确事件字段改为 `PASS`。如果现场只能看到目录变化，字段必须为 `FAIL`，并停止正式
文件传输实现。
