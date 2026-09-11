# FE-012-19D r6 第二连接 Shared Drive 缺失只读诊断

集成更正（2026-09-11，来源 `d42633cd1d83ac0bc909588613821fa77639a9f1`）：C2在线无设备观察为15:37:43.734Z菜单及15:38:55.440Z DOM；15:41:23.414Z重开已晚于15:40:53.917057Z断开约29.5秒。219.680秒只是跨在线/离线的归档跨度。有效enable-drive及filesystem投递记录不可恢复，console无可靠时间/栈关联；根因仍证据不足。用户现暂停专项，以下补采建议仅保留为未来获批恢复时参考，不派发新复现。

日期：2026-09-11。适用环境：公司 r6、Guacamole/guacd 1.6.0；本轮仅本机只读源码与既有脱敏报告核对。源码基线 `967f9074ae251ae2ad81a2b8329cd84425efb13d`；输入为验证 worktree b763 的 `d64eecc`、`5cc9531` 所载《FE-012-19D-r6剩余验证与只读状态核对》。本机 `git diff --quiet 967f9074 HEAD -- gateway backend frontend` 返回 0，相关源码与冻结基线一致。上游源码使用 Apache 官方 1.6.0 tag，只证明实现路径，不证明现场运行参数或事件。

```text
SYMPTOM=CONFIRMED_BY_EXISTING_REPORT
ROOT_CAUSE=INSUFFICIENT_EVIDENCE
LOCAL_EXACT_REPRO=NOT_AVAILABLE
SHARED_DRIVE_RECOVERY=NOT_VERIFIED
COMPANY_RETEST=NOT_EXECUTED
19D=BLOCKED
```

## 已确认与不能推导的事实

`d64eecc`：同一 BOTH 租约 C1 从 Shared Drive 上传 21 字节成功，UPLOAD/COMPLETED、START/COMPLETED outbox 与成功审计已配对；正常断开后 C2 桌面可见，报告记录 RDPDR 已建链，菜单重开并等待后仍无 Shared Drive。C2 没有执行上传，最终两条顺序会话正常断开、租约释放。**确认的是菜单观察与第二次上传无法开展；尚未确认 RDPDR 文件系统设备本身没有注册。** 没有第二条 transfer record 不能证明 Java 拒绝过上传。

`5cc9531` 是另一轮仅生命周期复测，没有打开文件菜单或传输文件；不能作为 Shared Drive 恢复证据。C1 成功反证“该 r6 所有连接均无文件能力”，不能证明 C2 有效参数、设备或浏览器状态相同。桌面画面不能证明 Windows 新建了登录会话，也不能证明复用旧 Windows session；RemoteOps remote_session、guacd client、浏览器 tunnel 与 Windows 登录 session 必须分别关联。

遵循 diagnosing-bugs 的证据优先要求；本轮授权明确禁止新现场复现和生产修复，故不执行技能中的现场反馈循环、修改插桩、修复阶段。已有报告无可重放的 C1/C2 协议捕获，本机现有 Java 流测试不能驱动真实 guacd/Windows/浏览器菜单这一完整症状，未制造一个假 RED，也不以静态检查或无关回归代替复现。以下是本轮明确要求的可反证分层核对，不是已完成复现后的根因判定。

## 路径与可反证分层

本地 Java 路径前缀为 `gateway/guacamole-extension/production/src/main/java/org/apache/guacamole/remoteops/`；下列行号均对应 r6。

| 核对层（按最小取证顺序） | 源码、现有支持与限制 | 可反证字段 |
| --- | --- | --- |
| 冻结策略 → launch/binding → 有效连接参数 | `backend/app/api/workspaces.py:1360`、`:1411` 从 lease 取方向快照；`gateway/app/service.py:920` 按 launch 获取/缓存策略并在 redeem 返回。`ProductionAuthenticationProvider.java:164` redeem 后从 catalog 生成配置并 apply；`ConnectionCatalog.java:47` 返回新配置，`LeaseDrivePolicy.java:55` 将 BOTH 映射 enable-drive=true、disable-upload/download=false。没有“第二次连接自动禁用 drive”的显式分支；仍缺两次实际输出，不能排除错误绑定/参数。 | 同 lease、两次 launch/binding/tunnel 归属，各次 claim/redeem/有效配置的布尔一致性；固定 drive-name 与 drive-path 相等判定、路径存在性。若 C2 有效 enable-drive=true 且身份关联正确，反证“第二次被配置为禁用”；仅页面 BOTH 不够。 |
| guacd 文件系统向浏览器声明 | 官方 [rdp.c](https://github.com/apache/guacamole-server/blob/1.6.0/src/protocols/rdp/rdp.c#L736) 在 drive_enabled 时分配 fs 并向 owner expose；[fs.c](https://github.com/apache/guacamole-server/blob/1.6.0/src/protocols/rdp/fs.c#L75) 发送名为 Shared Drive 的 filesystem。此处不是 Windows Device Reply 成功后的回调；禁用上传只影响 put handler。普通目录权限错误或 Windows 设备问题不能单独解释声明缺失，必须有该边界证据。 | C2 是否新 guacd client/owner，是否产生并送达 filesystem；若浏览器确收到，反证“guacd 未声明”。若加入旧 guacd client，需检查 owner/加入路径，不能把业务 connection_id 相同当成重用同一 guacd client。 |
| RDPDR 设备声明与 Windows 重连 | 官方 [rdpdr.c](https://github.com/apache/guacamole-server/blob/1.6.0/src/protocols/rdp/channels/rdpdr/rdpdr.c#L132) 按 drive_enabled 注册设备、terminate 释放；[rdpdr-messages.c](https://github.com/apache/guacamole-server/blob/1.6.0/src/protocols/rdp/channels/rdpdr/rdpdr-messages.c#L192) 的 Connected to RDPDR 仅在 server announce 时记录，设备列表发送和 device reply 是另外步骤。不能从建链推出文件设备成功，也不能从桌面续接推出盘符恢复。 | 两次 device announce/reply 的计数与固定状态码、Windows session 相等判定及精确 tsclient 盘是否曾观察。C2 成功 reply 可反证“Windows 拒绝设备”；仍不证明浏览器收到 filesystem。缺少 DEBUG 日志不是设备事件没有发生。 |
| Java 生命周期与文件流门禁 | `LeaseTransferConnection.java:109` 每次 connect 新 socket、configured handshake、session UUID 与 protocol factory；`ProductionAuthenticationProvider.java:127` 创建逐连接 protocol；`LeaseTransferProtocol.java:115` 注册、`:208` 退役本 socket。这里的 socket registry 不等于 RDPDR/浏览器 filesystem registry。`LeaseTransferSocket.java:205` 转发被接受的 server 指令；`LeaseTransferInterpreter.java:307` 对 filesystem/undefine 无特殊拦截，默认 true，目录 metadata 与真实 file/body 分开。ownership 检查仍先于解释器，异常可断开，不能排除所有 Java 故障。 | 若 upstream filesystem 存在但 browser 边界缺失，才沿 wrapper/tunnel 查投递与异常。须有 C2 ownership/close/error 时间线，不可拿历史 FILE_TRANSFER_STREAM_NOT_STARTED 代入。C2 未发上传，无法判定上传门禁拒绝。 |
| 浏览器对象登记与菜单观察 | 官方 [Client.js](https://github.com/apache/guacamole-client/blob/1.6.0/guacamole-common-js/src/main/webapp/modules/Client.js#L1278) 收 filesystem 后在有 onfilesystem 时创建对象；undefine 仅调用该对象回调（L1602）。[ManagedClient.js](https://github.com/apache/guacamole-client/blob/1.6.0/guacamole/src/main/frontend/src/app/client/types/ManagedClient.js#L579) 回调将对象加入 filesystems；[ManagedFilesystem.js](https://github.com/apache/guacamole-client/blob/1.6.0/guacamole/src/main/frontend/src/app/client/types/ManagedFilesystem.js#L171) 创建时请求根目录。不能假定 undefine 必定删除菜单项，也不能用菜单反推协议事件。重开菜单削弱单次未展开解释，但缺对象/console/精确等待时长。 | 确属 C2 的 browser tunnel、filesystem 接收顺序及计数、undefine/回调与 filesystems 计数、console 固定错误。若对象列表非空但菜单无设备，定位渲染/选中连接；若协议已到但对象列表为空，定位客户端注册；若协议也未到，则向上游定位。 |

以上顺序是取证成本与区分能力排序，不是根因概率排名。尤其 **Shared Drive 浏览器对象声明与 Windows RDPDR 盘设备声明不是同一件事**；只查 Windows 盘或只重开菜单均不足以闭合。

## 唯一最小补采请求与停止边界

已向验证父任务请求**只从原失败窗口归档**返回以下脱敏关系，不请求 VM/浏览器操作：C1/C2 UTC 与 lease/launch/binding/tunnel 关联；各次有效 drive 参数一致性；guacd owner/filesystem 声明、RDPDR announce/reply；浏览器 filesystem 接收/登记/注销及菜单时间线；已有 Windows session/tsclient 观察。缺项标 UNKNOWN，不输出真实标识、目录、凭据或原始敏感日志。应优先返回“filesystem 是否送达 C2 浏览器”与“C2 有效 enable-drive”这两个分叉字段；无需先补全所有层。

若归档已覆盖两个分叉及对应异常，可只做离线关联，不需现场重测。若当时未采集，当前已释放租约的状态不能恢复瞬时事实，本轮以 INSUFFICIENT_EVIDENCE 收口；只有 PM 后续确认需要继续且有可区分上述边界的采集能力，才考虑一次 BOTH 的 C1→正常断开→C2 菜单观察，先看设备声明，不重跑四策略、双下载或整轮传输。没有采集能力时不先申请租约、不靠重复点击碰运气。

本轮仅新增本报告；未装依赖、未改正式源码/脚本/断言、未增加测试设施，未现场重测或修复。设施分支仍为 `888ff9ae0844628ae189816231ec0451ea0fee6b`。验证为文档交叉核对、源码基线一致性与 diff 检查，不新增公司 PASS，不修改合同/决策；main、包、部署、数据库、VM 不变，不调查已暂缓的无会话释放。换服务器需重核运行版本、绑定、有效参数和两类设备声明，不继承本结论为现场通过。
