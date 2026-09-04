# FE-012-15：到期收口 worker 的 PVE 配置闭环

## 1. 元数据

- 状态：`LOCAL_IMPLEMENTATION_COMPLETE / SPEC_REVIEW_PASS / STANDARDS_REVIEW_PASS / COMPANY_PENDING / RELEASE_BLOCKING`
- 对应缺陷：`DEF-FE012-13`；任务编号 FE-012-15 与缺陷编号不同，不得混用。
- 优先级：P1；分类：`RC-CRITICAL`（Secret、网络、释放与复用判定）。
- 执行顺序：FE-012-14 本机收口后启动；本次已完成实现及双轴复审。
- 基线：`995ce84132d24a848885a0623085004d4de617e6`，独立 worktree，记录完整 HEAD 和相对 r3 `72b60b4` 的差异。

```text
CHANGED_MODULES=revoke-worker Compose/env/entrypoint wiring, deployment gates, bounded worker tests
CHANGED_INTERFACES=worker read-only PVE runtime inputs and network access
RUNTIME_ARTIFACTS=deployment files; API image only if entrypoint/backend image inputs change
COMPANY_REVALIDATION=DEDICATED/POOL expiry, release, reuse and PVE failure negatives
```

## 2. 证据与目标

公司报告专属及共享池到期收口后出现 `not_configured`，实例进入 `MAINTENANCE/CLEANUP_REQUIRED`，
PVE 实际运行；报告还记录全部三个池成员受影响。源码中 revoke-worker 创建 HttpProxmoxProvider 并用于
到期/释放收口，但 Compose 缺少 PVE URL、Token/CA Secret 和 PVE 出口网络，存在可定位接线缺口。
个人侧不连接公司 PVE，现场报告中的次数/时间作为公司证据，不外推为本机实测。

目标：worker 使用与 API 相同的批准只读 PVE 配置、安全超时和证书校验。到期释放仍经撤销、会话见证、
文件清理和实时 PVE 检查，门禁成功才自动 READY；真实异常继续人工复核。

## 3. 允许修改与方案

执行器拥有 `deploy/p2-003/docker-compose.yml`、必要的 `.env.example`、runtime-env/app-entrypoint、
preflight/validate 和相应 tools/Backend worker 测试及本任务记录；共享台账由主代理更新。
不是唯一工作者，保留其他修改。业务 reuse/expiry 判定仅为回归对象，不因接线缺失直接改成无条件通过。

1. 建立旧 Compose 缺失输入的 RED，以及穿过实际 worker 入口→Settings→HttpProxmoxProvider 的测试。
2. 复用现有 PVE URL、只读 Token、CA、timeout/refresh budget/freshness 配置；仅给 revoke-worker
   增加所需 Secret 和批准的 proxmox-egress。确认容器真实 entrypoint 能读取 Secret；仅增加挂载不算完成。
3. 更新最小权限和启动门禁：缺 Token/CA、不可读、缺地址时明确失败；保持 TLS 校验、网络隔离和日志脱敏。
   不增加 host network、Docker socket、PVE 写权限、guac-db/rdp-egress 或无关 Secret。
4. 通过实际 Compose 配置解析和本地受控 TLS PVE stub 证明 worker 可发出只读请求；证明错误 CA、401、
   timeout 和 VM 非 RUNNING 无法 READY。真实公司 VM 仅由公司后续执行。
5. 记录历史已进入 CLEANUP_REQUIRED 的实例不会仅因配置修复自动洗成 READY；继续走既有管理员受控
   复核入口。不得批量清状态、伪造 witness、删 outbox 或写库恢复容量。

## 4. 验收矩阵

| 编号 | 验收 | 门禁 |
| --- | --- | --- |
| F15-01 | worker 实际取得地址/Token/CA/预算，Secret 不打印 | 实际 entrypoint+Settings 探针；输出仅布尔/固定码 |
| F15-02 | Compose 仅增加批准 PVE 网络/Secret；API 配置语义一致 | 渲染后服务配置正负门禁；不保存真实 env 渲染结果 |
| F15-03 | 专属/共享池正常到期→撤销→见证→清理→PVE→READY | worker 生命周期集成测试，两资源模式 |
| F15-04 | CA 错误/401/超时/离线/挂载缺失不返回 READY | TLS stub 和 provider 负测，准确固定原因 |
| F15-05 | 活动 tunnel/缺 witness/清理失败保持阻断；手动释放无回归 | 现有释放/复用测试 |
| F15-06 | 专属+池真实到期自动可再次申请，错误配置仍阻断 | 后续统一候选公司复验，当前 PENDING |

门禁按变化运行 Backend worker/释放回归与全量测试、受影响静态检查、Compose config、部署 Shell
`bash -n`、PowerShell AST/受影响部署合同；`git diff --check`。不以静态字段存在代替运行时接线证明。
Spec/Standards 分别审查，特别核对 Secret 最小权限、出口范围和失败分支。

## 5. 交付与回滚

提交独立原子修复及 RED/GREEN/真实本地入口证据；不生成 JAR/镜像/ZIP、不 merge/push、不接触公司 evidence。
若只改部署文本，不额外构建 Java JAR；最终发布仍遵守仓库源码绑定合同。
回滚撤销本任务配置/入口修改，保留租约、卷、审计和 outbox；公司只能使用批准兼容目标，当前
`ROLLBACK_TARGET=BLOCKED`。DEF09/DEF12、发布链和 UI 暂不可用独立问题不由本任务自动关闭。

## 6. FE-012-15 本机实现记录（2026-09-05）

- 状态：`LOCAL_IMPLEMENTATION_COMPLETE / SPEC_REVIEW_PASS / STANDARDS_REVIEW_PASS / COMPANY_PENDING / RELEASE_BLOCKING`。
- 分支：`codex/fe012-15-worker-pve-wiring`；worktree：`F:\codex_worktree\fe012-15-worker-pve-wiring`；基线：`995ce84132d24a848885a0623085004d4de617e6`。
- RED：在旧 Compose 上运行 `PYTHONPATH=backend python -m pytest -q backend/tests/test_guacamole_revoke.py -k pve_runtime_to_revoke_worker`，worker PVE URL 接线断言失败（`APP_PROXMOX_API_BASE_URL` 缺失）。
- 实现：revoke-worker 复用 API 的 PVE URL、CA、timeout、refresh budget、snapshot freshness；挂载只读 PVE token/CA Secret；仅加入 `proxmox-egress` 并将其设为唯一最高 `gw_priority`；app-entrypoint 的 Secret→`APP_PROXMOX_API_TOKEN` 运行时契约、Compose/preflight/validate 及负向门禁同步覆盖。API 与 worker 的 PVE 绑定值由回归测试逐项比较。
- 本机 GREEN：受影响 Backend `100 passed / 7 skipped / 1 warning`；包含专属与共享池 worker 到期→撤销→见证→PVE 刷新→READY 回归；Ruff check 与涉及测试 `ruff format --check` 通过；Compose config、部署 Shell `bash -n`、PowerShell 5.1 静态/AST 合同、运行时/网络优先级/同步 helper/负向测试及 `git diff --check` 通过。全量 Backend 为 `385 passed / 18 skipped / 6 failed / 5 warnings`，6 个失败均为未触碰的文件传输测试触发本机 C: 盘卷阈值 `TRANSFER_VOLUME_THRESHOLD`；未通过改阈值或跳过测试绕行。`mypy backend/app` 仍有主线既有错误，未修改生产 Python 源码；详细输出在执行器交接中记录。
- 现场边界：个人电脑未连接公司 PVE、Docker 真实栈、VM 或凭据；公司 F15-06 的专属/共享池到期、释放、复用及失败分支仍为 `COMPANY_PENDING`。未生成 JAR/镜像/ZIP，未 merge/push，未修改 evidence 或凭据。

## 7. FE-012-15 follow-up：运行时探针与 expiry budget/freshness（2026-09-05）

- 状态保持：`LOCAL_IMPLEMENTATION_COMPLETE / SPEC_REVIEW_PENDING / STANDARDS_REVIEW_PENDING / COMPANY_PENDING / RELEASE_BLOCKING`。本次从 `35b377e4c63e3bf8a1afd22cb7be0985a3c4d1fd` 在独立 worktree `codex/fe012-15-worker-pve-wiring-retry` 执行。
- 运行时探针：`app-entrypoint.sh` 在 PID1 成功读取非空 PVE Token 后写入仅含固定码的 root-only presence marker；`ubuntu-validate.sh` 不再依赖 `docker exec` 继承 PID1 动态环境，也不比较/打印 Token，仍从挂载 Secret 发起脱敏的只读 HTTPS `/version` 检查。
- 实际受控路径：新增 TLS stub 子进程测试穿过真实 entrypoint、`Settings` 与 `HttpProxmoxProvider`，覆盖成功、错误 CA、401、timeout 和 provider-unavailable/offline；请求只允许 PVE 状态 GET，输出只含固定成功/失败码。
- expiry 收口：worker iteration/scheduled worker 将同一 `Settings` 与 monotonic PVE refresh deadline 传入 expiry scan、revoke finalization 和 `complete_release`；reuse freshness、PVE timeout 和 refresh budget 使用 worker 配置，预算耗尽继续 `CLEANUP_REQUIRED/MAINTENANCE`，不自动洗历史状态。
- 本机验证：受影响 Backend `104 passed / 7 skipped / 1 warning`；全量 Backend `389 passed / 18 skipped / 6 failed / 6 warnings`，6 项均为既有 C: 盘 `TRANSFER_VOLUME_THRESHOLD`；目标源码 `mypy` 保留既有 8 项错误。Compose config、Git Bash `bash -n`、PowerShell 5.1 AST、Ruff check/format 和 `git diff --check` 均通过。
- 边界：未连接公司 PVE、Docker 真实栈、VM 或凭据；未生成 JAR/镜像/ZIP，未 merge/rebase/push，未修改 evidence 或凭据。公司 F15-06 与现场脱敏证据仍为 `COMPANY_PENDING`。

## 8. 父代理双轴复审结论（2026-09-05）

- Spec：PASS；presence marker、真实 entrypoint→Settings→HttpProxmoxProvider/TLS stub、expiry budget/freshness、专属/共享池负向边界均与本任务书一致。
- Standards：PASS；此前 `docker exec` 动态环境探针和 API-only PVE 出口决策已分别由 follow-up 与 ADR-0067 修订；无新增硬性问题。公司真实 PVE/VM 和回滚仍为 `COMPANY_PENDING`。
