# ADR-0064：申请前按需刷新 Proxmox 快照

状态：ACCEPTED / SCOPE_FROZEN / LOCAL_GATES_PASS / PACKAGE_PENDING / COMPANY_PENDING

日期：2026-08-21

## 背景

当前申请只接受900秒内的安全Proxmox快照，超过后固定fail-closed；生产没有周期刷新器，正常试用因此依赖管理员反复点击单实例刷新。延长TTL会接受长期过期状态；新增周期worker会扩大Secret、egress、调度、可观测性和Compose范围。

## 决策

1. r3先采用申请时按需刷新，不新增周期worker。
2. 外部Proxmox I/O与租约分配事务分为两个内部阶段；不得在持有租约/实例占用锁时等待网络。
3. 有新鲜RUNNING候选时不刷新；仅刷新缺失/过期候选，DEDICATED最多1个、POOL最多2个。
4. 刷新后必须重新读取数据库并进入既有事务；租约槽位、幂等、活动事实和fail-closed检查不变。
5. 普通用户不能选择PVE目标或获得管理员刷新权限；provider继续只读、严格TLS、受控CA/Token/egress。
6. PVE失败、VM非运行态或异常响应不分配，不回显外部细节。
7. 周期worker作为后续增强；PVE启停另立RC-CRITICAL任务，本次VM保持ALWAYS_ON。

## 影响

- 首次过期申请可能增加最多20秒等待，前端必须显示明确loading并禁用重复提交；
- 小规模试用无需新容器、迁移或PVE写权限；
- 多次并发只读刷新可以发生，但最终分配仍由数据库唯一槽位裁决；若试用证明PVE负载或延迟不可接受，再启动周期worker任务；
- FE-009B与FE-009C完成、审查和冻结后只生成一个r3完整试用包。

## 本机实现结果（2026-08-21）

申请前按需刷新、fresh `RUNNING` 跳过 provider、unsafe/provider failure fail-closed、POOL
上限与并发回归、前端确认状态/禁用/同键重试均已通过；可重试失败 reopen 后保持同键唯一租约，
provider 单次调用硬上限 10 秒、单次申请刷新预算硬上限 20 秒，preflight 错误按同一幂等键持久化。Backend `307 passed / 12 skipped /
5 warnings`，Gateway `74 passed / 2 skipped / 1 warning`，Frontend `15 files / 115 passed`；
Ruff/mypy、受影响文件 format、Shell/PowerShell/validator 合同 PASS。Backend 全量 format
仅剩既有无关迁移 `0014/0015` 漂移，未重排无关文件。公司 PVE、MySQL、Compose、浏览器、
Guacamole/RDP、rollback 和试用仍为 `COMPANY_PENDING`。
