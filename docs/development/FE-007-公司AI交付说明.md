# FE-007 公司 AI 交付说明

状态：`HISTORICAL / SUPERSEDED_BY_FE-007A / COMPANY_PENDING`。本说明记录 FE-007 基础断开闭环，
不再作为当前包的首连修复入口；FE-007A 公司补验手册是 r7 的权威执行入口。包名、版本和 SHA
必须以包内 `P2-003-DELIVERY-README.md`、`SOURCE-COMMIT.txt` 和外层校验文件为准。旧 r5/r6
包、现场临时脚本、手工 tag 和无痕窗口绕行均不得混用。

## 1. 接收、校验和部署

在公司工作机执行，所有失败立即停止；不要输出 `.env`、Secret、CA、catalog、Cookie、ticket、session、tunnel、医院、VM、IP 或域名：

```bash
set -euo pipefail
PACKAGE_ZIP=/opt/remote-ops-platform/incoming/FE-005-remote-ops-v0.5.0-r6.zip
PACKAGE_DIR=/opt/remote-ops-platform/fe005-r6
cd "$(dirname "$PACKAGE_ZIP")"
sha256sum -c "$(basename "$PACKAGE_ZIP").sha256"
test ! -e "$PACKAGE_DIR" || { echo 'PACKAGE_DIR already exists'; exit 1; }
mkdir "$PACKAGE_DIR"
unzip -q "$PACKAGE_ZIP" -d "$PACKAGE_DIR"
cd "$PACKAGE_DIR"
```

从上一个批准运行目录重新绑定受控输入，不从 ZIP 复制 Secret：

```bash
set -euo pipefail
PREVIOUS_DIR=/opt/remote-ops-platform/p2-003-r10
install -m 600 "$PREVIOUS_DIR/deploy/p2-003/.env" deploy/p2-003/.env
cp -a "$PREVIOUS_DIR/deploy/p2-003/runtime/." deploy/p2-003/runtime/
test -r /etc/remote-ops/p2-003/runtime/guacamole-connection-catalog.properties
test -r /etc/remote-ops/p2-003/extensions/remote-ops-guacamole.jar
```

然后只使用包内入口：

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
bash deploy/p2-003/scripts/ubuntu-deploy.sh load-images
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate
```

首次空库管理员初始化必须使用 `bootstrap-admin` 入口；不得直接 `docker compose exec` 绕过 TTY/运行时边界。

## 2. FE-007 核心补验顺序

先完成一次正常的 Lease-A 浏览器闭环，再执行以下顺序。每一步均使用新的脱敏测试租约，失败就停止并回传固定字段：

1. 在同一个受控浏览器标签页中释放 Lease-A，确认撤销 outbox 已消费、旧会话已失效；不要用无痕窗口代替。
2. 申请 Lease-B，执行新的 launch/redeem/handoff。首次 extension connect 必须 `200`；旧 ticket 重放、跨租约 tunnel、错误 session 仍必须 `409`。只回传状态码和固定 `reason`，不回传值。
3. Lease-B 进入 `IN_USE` 后，在“我的会话”点击“断开连接”。该按钮必须调用用户 disconnect 接口，不是 release 接口；租约先保持 `IN_USE`/断开请求中，不能直接变为 `RELEASED` 或 `RELEASING`。
4. 等待 Gateway session-status/Guacamole tunnel close 和合法 disconnect witness；随后状态必须为 `DISCONNECTED`，`disconnect_requested_at` 清除。刷新“我的会话”后仍能看到已断开状态，并可用新 launch/redeem 重连。
5. 在 `IN_USE` 或断开请求等待期间，普通“释放”、进入、续用均应隐藏或禁用；只有 witness 后的 `DISCONNECTED` 才允许单独释放。管理员 force-release 仍需原因、确认和真实 witness。
6. 从医院详情发起连接时，若 launch/redeem/handoff 失败，页面必须显示稳定脱敏错误，并提供“重试连接”“前往我的会话”“释放租约”（按当前状态启用）；重试不得重复申请租约或更换原操作幂等键。
7. 管理员审计使用操作者用户名下拉筛选；强制释放按钮保持统一危险样式、确认和 loading，重复点击不得产生第二次请求。

前端不得读取、写入或清除 `document.cookie`；HttpOnly Cookie 轮换必须由同源服务端响应完成。不要把 409 改成 200，也不要因为缺少 disconnect witness 就提前释放租约。

## 3. 脱敏回传格式

只回传以下固定键及 `PASS/PENDING/BLOCKED/FAIL` 或数量，不回传原始响应：

```text
PACKAGE_SHA256_MATCH=PASS|FAIL
SOURCE_COMMIT_MATCH=PASS|FAIL
PREFLIGHT=PASS|FAIL
LOAD_IMAGES=PASS|FAIL
DEPLOY=PASS|FAIL
STATUS=PASS|FAIL
VALIDATE=PASS|FAIL
LEASE_A_RELEASE=PASS|FAIL
LEASE_B_CONNECT=PASS|FAIL
OLD_TICKET_REPLAY=409|OTHER
DISCONNECT_REQUEST=PASS|FAIL
DISCONNECT_WITNESS=PASS|FAIL
LEASE_STATUS_AFTER_DISCONNECT=DISCONNECTED|OTHER
RECONNECT_FRESH_TICKET=PASS|FAIL
FAILURE_RECOVERY=PASS|FAIL
UX_4=PASS|FAIL
UX_14=PASS|FAIL
UX_1=PASS|FAIL
UX_5=PASS|FAIL
FINAL_RESULT=PASS|PENDING|BLOCKED|FAIL
NEXT_ACTION=<固定脱敏说明>
```

## 4. 回滚

失败时不要修改包内代码或数据库结构：

```bash
set -euo pipefail
bash deploy/p2-003/scripts/ubuntu-deploy.sh rollback
```

确认 rollback 返回 `RESULT: PASS / ACTION: rollback` 后，切换上一批准版本目录，再按其包内入口执行 `preflight/load-images/deploy/status/validate`。停止状态下不要对当前目录声称 `status/validate` 通过；修复受控输入后在同一版本重试属于 redeploy，不是 rollback。
