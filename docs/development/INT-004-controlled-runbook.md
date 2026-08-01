# INT-004 公司 Ubuntu 受控验证手册

状态：`PENDING`，仅在取得公司环境脱敏证据后更新。
适用环境：公司 Ubuntu 24.04 上的 `remote-ops-app` Compose 项目；不适用于个人电脑、P0 Guacamole 项目或生产环境。

## 1. 前置条件

- 使用包含 INT-004 的最新 App Runtime 单一 ZIP，并先校验外层 SHA-256 与包内 `MANIFEST-SHA256.txt`。
- 不覆盖旧目录；将包解压到新的版本目录。
- 仅在该版本目录创建 `.env`，权限设为 `600`。保持 `APP_LOCAL_PASSWORD_ENABLED=true`、`APP_FEISHU_OAUTH_ENABLED=false`、`APP_LDAP_ENABLED=false`。
- 不把真实用户名、密码、Cookie、Token、医院名称、地址或完整 `.env` 回传到个人电脑或 Git。

## 2. 部署和迁移

```bash
bash deploy/app-runtime/scripts/ubuntu-deploy.sh preflight
bash deploy/app-runtime/scripts/ubuntu-deploy.sh deploy
bash deploy/app-runtime/scripts/ubuntu-deploy.sh validate
bash deploy/app-runtime/scripts/ubuntu-deploy.sh status
```

预期：API、MySQL、sync-worker 健康；Alembic 当前版本为包内声明的 head。`validate` 的通过不等于真实飞书 OAuth 已通过，真实 Base 同步仍按已有 INT-002 手册单独确认。

## 3. 创建首个管理员

仅允许在确认业务库为空、备份/回滚责任已明确时执行一次：

```bash
bash deploy/app-runtime/scripts/ubuntu-deploy.sh bootstrap-admin
```

命令会交互式要求输入两次密码，不接受固定默认密码；密码不得写入 `.env`、Shell 历史、日志或证据。若数据库已有用户，命令必须失败且不得覆盖现有数据。

## 4. 本地登录验收

使用受控浏览器或经批准的 API 客户端完成以下顺序，证据只保留脱敏状态码、错误码和时间：

1. 首次本地登录成功，并返回 `password_change_required=true`。
2. 在未改密前访问受保护业务 API，应返回 `403 PASSWORD_CHANGE_REQUIRED`。
3. 修改密码成功后，旧密码失效，新密码登录成功，`/api/v1/auth/me` 返回 `ADMIN`。
4. 管理员创建一个临时 `OPERATOR` 用户；确认普通用户不能访问 `/api/v1/users`。
5. 管理员禁用、解锁和重置该用户；重置后旧会话失效且必须首次改密。
6. 连续5次错误密码后账号锁定15分钟；错误响应不得区分“账号不存在”和“账号已锁定”。
7. 登出后会话失效；会话绝对24小时过期，不因访问而滑动续期。
8. 使用带错误 `Origin` 的 Cookie 写请求应被拒绝；无会话的登录请求仍可执行。

若使用 API 客户端保存 Cookie，文件必须位于临时受控目录、权限为 `600`，验证结束立即删除；不得用 `-i`、`-v` 或调试日志回传 `Set-Cookie`。

## 5. 结果记录

回传模板只填写：

```text
PACKAGE_SOURCE_COMMIT=<40位提交SHA>
ALEMBIC_HEAD=<revision>
DEPLOY=PASS|FAIL
VALIDATE=PASS|FAIL
BOOTSTRAP_ADMIN=PASS|FAIL|NOT_RUN
LOCAL_LOGIN=PASS|FAIL|PENDING
PASSWORD_CHANGE=PASS|FAIL|PENDING
ADMIN_API=PASS|FAIL|PENDING
LOCKOUT_CSRF_SESSION=PASS|FAIL|PENDING
EVIDENCE=<脱敏文件名>
```

不要填写真实账号、密码、Cookie、Token、IP、域名、医院或业务数据。若前端尚未部署，必须将“浏览器登录 UI”标记为 `PENDING`，不得用 API 健康检查替代前端验收。

## 6. 回滚

- 代码回滚使用同一版本化交付包，不在 Ubuntu 手工改代码。
- 数据库迁移回滚仅在空库或已确认可恢复的受控数据库执行，并由项目经理批准。
- 不执行 `down -v`，不删除 `app-mysql84-data`，不操作 P0 Guacamole 数据卷。
