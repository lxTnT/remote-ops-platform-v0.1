# ADR-0069：FE-012 `Download` 投递口与租约下载准入

状态：`ACCEPTED / FE012-18B_COMPANY_PASS / REVIEW_PASS / NO_PACKAGE`

日期：2026-09-09

## 背景

官方 Guacamole/guacd 1.6.0 把虚拟盘根目录作为普通租约共享区，把固定 `Download` 目录作为 Windows 到浏览器的一次性下载投递口。写入或移动到该目录会触发浏览器文件流，投递项可能立即消失，因此不能以普通目录的持久读取、重命名和手工删除合同验收它。

公司现场已经取得租约共享区 CRUD、`Download` 投递后的浏览器字节、transfer start/complete、outbox、审计、投递清理和 RDP 存活证据。成功运行组合中 backend 仍预创建 `Download`，生产 JAR 也未包含历史 `949a249` 的 basename 准入放宽；因此这两项历史候选都不能凭提交存在自动进入最终源码。

## 决策

1. 租约共享区承担普通 CRUD；`Download` 只承担一次性 Windows→浏览器投递。
2. backend 保留预创建 `Download`，并使用与租约根一致的受控组和 `0770` 权限。只有匹配公司 `File open refused (-2)` 的确定性 RED 证明预创建是原因时，才允许改变该合同。
3. Shared Drive 菜单的 `body` 下载继续使用对象路径和 symlink/realpath 证明；FE-012-18A-FIX-01 只通过受控补充组使 Java 能读取租约目录，不放宽路径边界。
4. guacd `file` 下载继续使用当前生产准入语义。历史 `949a249` 对 basename 的特殊放行不进入整理分支；只有正确 seam 的 RED 证明 guacd 已持有文件但 Java 观察时源项已不存在，且负向矩阵仍 fail-closed，才能另行采用最小修复。
5. 18B 公司 GREEN 以浏览器字节一致、decorator start/complete、outbox/审计、投递清理和 RDP 存活为准；同时保留路径型名称、symlink/realpath、跨租约、禁用方向、kill switch、磁盘和并发负向门禁。

## 影响与回滚

- 保留官方 guacd 1.6.0，不维护定制 fork。
- 18B 可以在“无新增生产代码”的情况下以证据收口；没有 RED 时不得为了匹配历史分支而制造修复。
- 当前 VM 的混合临时候选只作为证据输入。进入 18B 验收前必须用同一整理分支构建临时候选并记录源码、JAR、镜像和 Compose 身份。
- 回滚按组件恢复上一脚本/JAR/API 镜像，只重启实际变更的服务；租约、数据库和用户文件不作为回滚对象。

## 公司验证结论

2026-09-09，同一整理提交 `e1d8761b44d015d511543c9eb5665e9fdcdb6e30` 的临时 API/Gateway 镜像、Guacamole JAR、Compose 和入口脚本完成身份对齐。fresh BOTH 租约的正向 `Download`、字节/SHA、decorator/outbox/审计、清理及候选回滚/重部署已通过，18B 生产 RED 被证伪，没有引入历史延迟创建或 basename 特殊准入。补充现场又以 fresh `UPLOAD_ONLY` 租约证明真实浏览器/RDPDR 下载拒绝不产生越权字节且 RDP 存活，并完成根目录显式删除、同窗分层时间线及两条租约释放清理；双轴复审无未关闭 finding，18D 可以按独立任务书启动。
