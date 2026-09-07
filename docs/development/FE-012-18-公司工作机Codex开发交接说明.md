# FE-012-18 公司工作机 Codex 开发交接说明

文档状态：`FORMAL_HANDOFF / SCOPE_FROZEN / COMPANY_EXECUTION_READY / NO_PACKAGE / RELEASE_BLOCKING`

适用任务：`FE-012-18` 16A/16D 公司证据驱动修复闭环  
交接对象：公司工作机上的 Codex 执行会话  
最小任务书基线：`d991ffb642ea495ccf068ea4b0a38cba99e4e01c`  
远端分支：`origin/codex/fe012-17-diagnostic`  
诊断候选源码：`c5ce17417cdf30666202ee50040c8f62f6623ebb`

## 1. 交接目标

本次交接把 FE-012-18 的开发和真实运行栈验证移至公司工作机完成。公司工作机具备 GitHub、Docker
Compose、真实 Guacamole/guacd、Gateway/API、PVE 与 Windows RDP 环境，因此可以在同一机器上完成：

1. 根据公司已取得的同租约证据建立真实 RED；
2. 在独立分支实施最小修复；
3. 执行本机自动化测试和真实 Docker/RDP 验证；
4. 形成原子提交及脱敏回传报告；
5. 保留可审查、可回滚的生产边界。

本次交接不授权合并或推送 `main`，不授权生成正式交付包，也不改变 FE-012 的正式发布状态。

## 2. 权威输入与优先级

发生冲突时，按以下顺序执行：

1. 仓库根目录 `AGENTS.md`；
2. `docs/tasks/FE-012-18-16A-16D公司证据修复闭环.md`；
3. `docs/v0.2/README.md` 及 `docs/project/DECISIONS.md`、`RISKS.md`；
4. `docs/tasks/FE-012-17-16A-16D公司定向诊断候选.md`；
5. `docs/development/FE-012-16AD-公司定向诊断手册.md`；
6. 公司本地保存的 FE-012-17 16A/16D 脱敏回传报告及原始证据。

聊天摘要、旧包说明和旧候选均不得覆盖上述权威输入。真实 IP、医院、账号、密码、Token、路径和业务数据
只保留在公司受控环境，不进入 Git、Issue、PR 或回传文档。

## 3. 开始前检查

公司 Codex 必须先做只读检查，不得直接重置或覆盖现有工作：

```powershell
git status --short --branch
git remote -v
git fetch origin codex/fe012-17-diagnostic
git show --no-patch --oneline origin/codex/fe012-17-diagnostic
git merge-base --is-ancestor d991ffb642ea495ccf068ea4b0a38cba99e4e01c origin/codex/fe012-17-diagnostic
```

最后一条命令必须以退出码 0 结束，证明远端执行分支包含已冻结任务书；公司 Codex还要记录当前
`origin/codex/fe012-17-diagnostic` 的完整 SHA，作为本次 `HANDOFF_COMMIT`。远端 HEAD 可以包含本交接说明等
后续项目管理文档，不能仅因其晚于 `d991ffb` 就回退分支。

若工作区存在未提交修改、同名本地分支包含未推送提交，或远端提交不一致，停止切换并先报告，不得使用
`git reset --hard`、`git clean` 或强制覆盖命令。

在工作区干净且本地不存在同名执行分支时创建：

```powershell
git switch -c codex/fe012-18-repair --track origin/codex/fe012-17-diagnostic
git rev-parse HEAD
```

如果 `codex/fe012-18-repair` 已存在，由公司 Codex先核对其提交、上游和工作区状态，安全保留已有工作后再继续。

## 4. 执行范围与顺序

执行顺序固定为 `18A → 18B → 18D`。每片均采用：

```text
证据锁定 → TDD RED → 最小生产修复 → 定向 GREEN → 全量回归
→ Spec 审查 → Standards 审查 → 原子提交 → 公司真实栈验证
```

### 4.1 FE-012-18A：Shared Drive 流身份

使用公司抓包建立至少包含以下顺序的 RED：

```text
SERVER body(index MIME, name=/, stream=0)
CLIENT ack
SERVER blob
SERVER end
CLIENT file(stream=0)
CLIENT ack/后续传输
```

修复目标是区分元数据流和真实文件流的方向、类型、socket、租约与连接代次。不得把 stream 0 设置为全局
可信，不得允许未注册、自有但过期、跨方向、跨 socket 或跨租约的传输流。迟到 ACK、重复 end、stream
复用和外来协议流必须进入回归矩阵。

现场 GREEN 必须看到下载请求到达正确 decorator/guacd 路径、文件成功、start/complete 审计存在且 RDP
隧道保持存活。

### 4.2 FE-012-18B：Windows Download RDPDR 路径

先固定“共享盘根目录可写、`Download` 子目录出现 `-2/-7`”的 RED，再确定失败发生在路径解析、realpath、
RDPDR open、guacd drive 映射还是 decorator。不得通过全局 chmod/chown、关闭 realpath 或放开所有目录解决。

现场 GREEN 必须证明受控 `Download` 目录内虚构文件的创建、上传、下载、读取和删除；同时验证越界路径、
符号链接/realpath 逃逸和跨租约访问仍被拒绝，审计、清理、磁盘及并发门禁仍有效。

### 4.3 FE-012-18D：API 容器替换收敛

使用真实 Compose 对 API 执行受控 force-recreate，记录容器代次/IP、DNS、health/ready、Gateway、API 与
transfer-status 分层时间线。修复应使旧连接/IP 被有界淘汰，恢复期间返回明确临时状态或有界 503，恢复后
命中当前 API。

禁止无限重试、静默吞错、绕过 readiness 或把所有 5xx 改为 200。既有 RDP 和租约不得被误杀。

旧报告中的 6.5 分钟恢复长尾尚未在最新证据中复现，必须保持 `PENDING`；约 27 秒的 force-recreate
收敛完成不能自动关闭该历史问题。

## 5. 开发与验证门禁

每片提交前至少完成：

- 新增测试先 RED，保存失败断言及对应生产缺口；
- 定向 Java/协议测试 GREEN；
- Java 默认全量测试；
- `PYTHONPATH=gateway python -m pytest -q gateway/tests`；
- Compose 配置校验、Git Bash shell 语法、PowerShell AST；
- Manifest/JAR/路径和镜像合同适用项；
- `git diff --check`；
- Spec 与 Standards 双轴审查无未关闭 P0/P1/P2。

公司真实栈还必须验证：

- linux/amd64、guacd 1.6.0、Companion、MySQL、Gateway/API 的实际运行组合；
- 同一租约和连接代次的真实 Windows RDP；
- BOTH 策略下虚构文件上传和下载；
- decorator start/complete 与审计 JSONL；
- RDP 会话存活、清理结果和负向拒绝；
- 18D 容器替换前后的恢复时间线；
- 回滚前后源码、JAR、镜像和 Compose 身份。

自动化测试只能标记 `LOCAL_PASS`；没有公司真实栈脱敏证据时必须保持 `COMPANY_PENDING`。

## 6. Git 和提交规则

- 只在 `codex/fe012-18-repair` 或其独立子分支修改；
- 18A、18B、18D 各自形成可独立审查、可独立回滚的原子提交；
- 提交说明引用 `FE-012-18A`、`FE-012-18B` 或 `FE-012-18D`；
- 不提交 `evidence/`、`.agents/`、`skills-lock.json`、凭据、真实日志或业务数据；
- 不合并或推送 `main`，不创建正式 tag，不修改正式发布版本；
- 是否向远端推送执行分支，由项目经理在审查提交和脱敏结果后决定。

## 7. 停止条件

出现以下任一情况时停止当前分片，保存证据并报告，不得扩大修改范围：

- RED 无法命中公司已证明的真实层级或协议顺序；
- 需要关闭全局安全门禁才能使测试通过；
- 需要真实凭据进入源码、测试 fixture 或日志回传；
- 真实栈身份、JAR、镜像、Compose 项目或租约代次不能唯一确认；
- 修复导致新租约、RDP 断开、跨租约访问、审计缺失或无法回滚；
- 工作区包含来源不明的用户修改；
- 需要修改 FE-012-18 任务书外的架构或产品范围。

## 8. 分片回传模板

每完成一个分片，使用以下格式回传项目经理：

```text
TASK_SLICE=FE-012-18A|FE-012-18B|FE-012-18D
BRANCH=codex/fe012-18-repair
TASKBOOK_BASE=d991ffb642ea495ccf068ea4b0a38cba99e4e01c
HANDOFF_COMMIT=<检出时远端分支的40位SHA>
IMPLEMENTATION_COMMIT=<40位SHA>
WORKTREE_CLEAN=PASS|FAIL
CHANGED_FILES=<脱敏相对路径列表>
TDD_RED=PASS|FAIL
RED_ASSERTION=<简述，不含敏感信息>
TARGETED_GREEN=PASS|FAIL
FULL_REGRESSION=PASS|FAIL
SPEC_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
STANDARDS_REVIEW=P0:<n>/P1:<n>/P2:<n>/P3:<n>
REAL_DOCKER_STACK=PASS|FAIL|PENDING
REAL_WINDOWS_RDP=PASS|FAIL|PENDING
DECORATOR_AUDIT=PASS|FAIL|PENDING
NEGATIVE_GATES=PASS|FAIL|PENDING
ROLLBACK=PASS|FAIL|PENDING
UNRESOLVED=<NONE或脱敏问题>
SLICE_RESULT=LOCAL_PASS|COMPANY_PASS|COMPANY_FAIL|BLOCKED
```

同时附上测试命令及结果摘要、真实栈时间线摘要和回滚身份，不回传原始敏感日志。

## 9. 完成与后续边界

公司 Codex 完成三个分片并不等于 FE-012 正式发布。项目经理还需要：

1. 审查三个原子提交和回传证据；
2. 补齐 FE-012-17 遗漏的固定 digest/16D 时间线台账；
3. 明确 6.5 分钟历史长尾状态；
4. 完成最终 Spec/Standards 双轴审查；
5. 合并主线并记录冻结 SHA；
6. 执行 16C Docker 29.1.3 native-load sidecar；
7. 另建正式发布冻结任务，再生成唯一正式交付包和回滚包。

在以上步骤完成前，统一状态保持：

```text
NO_PACKAGE / PACKAGE_PENDING / COMPANY_PENDING / RELEASE_BLOCKING
```

## 10. 给公司 Codex 的启动指令

```text
请阅读仓库根目录 AGENTS.md、docs/tasks/FE-012-18-16A-16D公司证据修复闭环.md 和
docs/development/FE-012-18-公司工作机Codex开发交接说明.md。先安全核对工作区、远端分支与
d991ffb642ea495ccf068ea4b0a38cba99e4e01c 的祖先关系，记录实际 HANDOFF_COMMIT，然后在独立
codex/fe012-18-repair 分支按
18A→18B→18D 顺序直接执行证据锁定、TDD RED、最小修复、全量回归、双轴审查和公司真实栈验证。
不要只输出计划；在未触发停止条件时持续完成当前分片。每片形成独立原子提交并按第 8 节模板回传。
不得合并/推送 main，不得生成正式交付包，不得提交 evidence、凭据或真实敏感信息。
```
