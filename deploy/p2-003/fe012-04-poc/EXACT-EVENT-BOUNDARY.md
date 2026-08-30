# FE012-04 精确文件事件边界

本 POC 的 Java 连接在真实 `Connection.connect()` 返回的 tunnel socket 外包裹
reader/writer decorator。decorator 只解释 Guacamole 文件流指令，不使用目录 watcher、定时扫描
或文件出现/消失作为事件源：

- browser → guacd：`put` 的 object/stream、`file` 的 stream/mimetype/name、`blob`、`end`、
  `ack`、`error`；
- guacd → browser：`body`、`file`、`blob`、`end`、`ack`、`error`。

`body` 的 MIME 为 `application/vnd.glyptodon.guacamole.stream-index+json` 时，它是 filesystem
元数据（根目录或受控嵌套路径），不是文件传输：server index `body` 注册后，client/server
`ack/blob/end/error` 按同一 socket+stream 原样通过，不产生审计、方向占用或 kill-switch
副作用，并在 end/error/cancel/close 后清理 stream 状态。其他 MIME 的 `body` 与 server
`file` 才进入下载状态机；路径只用于提取安全叶子名，绝不作为本地写入路径。

状态机按方向产生 `START`、`COMPLETE`、`FAIL`、`CANCEL`。开始审计必须在首条文件指令转发前
持久化成功；失败立即拒绝该文件流但保留 RDP tunnel。上传只有 server success `ack` 后才完成，
下载只有 exact `end` 且无先前失败才完成。全局 kill-switch 通过 per-stream abort/end 和失败 ack
停止活动文件流，不发送 global error，也不关闭 RDP；之后的 blob/end 被拒绝。

本机 Java tests 证明上述协议解释、方向门禁、并发和状态竞态，但没有替代公司 Windows/RDP
现场证据。公司回传的 `UPLOAD_EVENT_ACCURATE`、`DOWNLOAD_EVENT_ACCURATE` 及其余 12 字段在
未取得脱敏现场证据前必须为 `PENDING`。目录变化或 watcher 日志永远不能把准确事件字段改为
`PASS`。
