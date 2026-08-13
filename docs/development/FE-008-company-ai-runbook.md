# FE-008 Phase 3 公司 AI 执行手册

状态：`COMPANY_PENDING`。本手册是 FE-008 试点前端基线的唯一公司执行入口，适用包名为
`FE-008-remote-ops-v0.6.0-r1.zip`。它只使用包内脚本和公司受控输入，不把个人电脑的
组件测试、截图或本机 Docker 结果写成公司通过。

禁止回传真实医院名称、IP、域名、账号、密码、Token、Cookie、Ticket、Secret、证书、VM
标识、连接目录或原始日志。回传只填本手册规定的固定字段和值。

## 1. 接收、校验、解压

在公司 Ubuntu 受控终端执行；校验失败不得解压，目标目录必须全新且不得混入旧版本：

```bash
set -euo pipefail
PACKAGE_ZIP=/opt/remote-ops/incoming/FE-008-remote-ops-v0.6.0-r1.zip
PACKAGE_SHA="$PACKAGE_ZIP.sha256"
sha256sum -c "$PACKAGE_SHA"
PACKAGE_DIR=/opt/remote-ops-platform/fe008-phase3-r1
test ! -e "$PACKAGE_DIR"
mkdir "$PACKAGE_DIR"
unzip -t "$PACKAGE_ZIP" >/dev/null
unzip -q "$PACKAGE_ZIP" -d "$PACKAGE_DIR"
test -f "$PACKAGE_DIR/SOURCE-COMMIT.txt"
test -f "$PACKAGE_DIR/docs/development/FE-008-company-ai-runbook.md"
test -f "$PACKAGE_DIR/docs/reports/FE-008-验收矩阵.md"
```

`SOURCE-COMMIT.txt`、包内 `MANIFEST-SHA256.txt`、离线镜像 Manifest 和外层 SHA 必须属于
同一个包；不接受旧 r11/r10 目录中的源码、镜像标签、JAR 或 Compose 文件拼接到本包。

## 2. 受控输入和运行时门禁

沿用公司已经批准的 `.env`、Secret、CA、Guacamole catalog、Nginx HTTPS 配置和出口证据；
只从上一个批准运行目录复制受控输入，不输出其内容。个人电脑不接入公司网络，Ubuntu 不执行
`npm ci`、`docker build` 或 `docker pull`。

```bash
cd "$PACKAGE_DIR"
test -f deploy/p2-003/.env.example
# 按公司受控流程建立/核对 deploy/p2-003/.env、Secret、CA、catalog 和 Nginx 输入
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
bash deploy/p2-003/scripts/ubuntu-deploy.sh load-images
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate
```

任一门禁失败立即停止，不在包外修改源码、静态资源、Compose、脚本或镜像标签。

## 3. FE-008 浏览器基线

使用批准浏览器和脱敏测试数据，按以下顺序各执行一次；每项记录 `PASS|FAIL|PENDING`：

1. 普通用户登录，按医院名称搜索、查看详情、申请工作空间并在新标签页进入 RDP；
2. 连接失败时验证页面不会重复申请租约，并能使用重试、我的会话或安全退出；
3. 在平台会话入口验证断开、释放、断开中和自动清理状态，不把状态文字互相替换；
4. 管理员打开看板，按医院名称、用户、开始时间和结束时间筛选，验证清空、分页、后退/前进
   恢复、空结果和反向日期提示；筛选选项必须是可读名称，手工改写未知 URL 值不得进入 API 查询；
5. 普通用户访问管理员路由、管理员执行强制释放和审计查询，验证 401/403、二次确认、请求防重
   和脱敏提示；
6. 培训/支持人员按固定 T1/T2/T3 脚本执行一次，不直接操作浏览器存储或包内文件。

固定回传字段：

```text
PACKAGE_SHA256_MATCH=PASS|FAIL|PENDING
SOURCE_COMMIT_MATCH=PASS|FAIL|PENDING
PREFLIGHT=PASS|FAIL|PENDING
LOAD_IMAGES=PASS|FAIL|PENDING
DEPLOY=PASS|FAIL|PENDING
STATUS=PASS|FAIL|PENDING
VALIDATE=PASS|FAIL|PENDING
FE008_LOGIN_SEARCH=PASS|FAIL|PENDING
FE008_WORKSPACE_HANDOFF=PASS|FAIL|PENDING
FE008_FAILURE_RECOVERY=PASS|FAIL|PENDING
FE008_DISCONNECT_RELEASE=PASS|FAIL|PENDING
FE008_ADMIN_FILTERS=PASS|FAIL|PENDING
FE008_URL_HISTORY=PASS|FAIL|PENDING
FE008_PERMISSION_MATRIX=PASS|FAIL|PENDING
FE008_T1_T2_T3=PASS|FAIL|PENDING
```

## 4. 首批代表用户试用与指标

只选择 2～3 个脱敏站点编号或代表用户组，不直接扩到全部十家。使用固定版本和固定任务脚本，
记录聚合的登录耗时、从医院名称搜索到 RDP 可操作的接入耗时、任务成功率、失败分类、恢复成功率、
协助次数和 1～5 分满意度。不要回传医院名称、屏幕内容、网络参数或原始日志。

```text
PILOT_SCOPE=SITE-XX,SITE-YY|PENDING
PILOT_RUN_ID=<脱敏编号>
PILOT_TASK_SUCCESS_RATE=<聚合值或PENDING>
PILOT_FAILURE_CLASS=<USER|PLATFORM|NETWORK|WORKSPACE|UNKNOWN|PENDING>
PILOT_RECOVERY_RATE=<聚合值或PENDING>
PILOT_ASSIST_COUNT=<聚合值或PENDING>
PILOT_SATISFACTION=<1-5或PENDING>
```

首批结束后只允许一次有版本边界的 P0/P1 评审。只有明确的 P0/P1 才能进入后续修正；P2 建议
进入 Phase 3 结束后的增强清单，不能在试点中直接改容器文件。

## 5. 回滚和回传

失败时停止新连接，保留脱敏字段，先停止当前包，再切换上一批准包目录；不要在同一目录混解两个包：

```bash
bash "$PACKAGE_DIR/deploy/p2-003/scripts/ubuntu-deploy.sh" rollback
PREVIOUS_DIR=/opt/remote-ops-platform/approved/<上一批准版本目录>
test -d "$PREVIOUS_DIR"
bash "$PREVIOUS_DIR/deploy/p2-003/scripts/ubuntu-deploy.sh" deploy
bash "$PREVIOUS_DIR/deploy/p2-003/scripts/ubuntu-deploy.sh" status
bash "$PREVIOUS_DIR/deploy/p2-003/scripts/ubuntu-deploy.sh" validate
```

最终回传包含上述固定字段、`ROLLBACK_REDEPLOY=PASS|FAIL|PENDING` 和
`FINAL_RESULT=PASS|FAIL|PENDING`。`FINAL_RESULT=PASS` 只能在所有纳入现场的字段均为 PASS
且没有未解释的失败时填写；未执行项必须保持 `PENDING`。公司证据仍保留在公司受控侧，个人仓库
只接收脱敏结论。
