# FE-004 正式前端总包：公司 Ubuntu 执行说明（历史，已作废）

状态：`SUPERSEDED`。FE-004D/r4 已因 FE-005 源码变化作废；本文件不得用于公司执行，当前唯一入口是 `docs/development/FE-005-r5公司补验执行手册.md`。保留正文仅供历史追溯。

本文件从总 ZIP 解压目录开始，适用于公司工作机/Ubuntu 24.04 执行端。Ubuntu 不安装 npm、不运行前端编译、不从 Registry/GitHub 下载镜像，也不在包外修改 Compose、脚本或静态文件。真实 origin、证书、CA、Token、Feishu Secret、Guacamole catalog 和 Fixture 只在公司环境创建，不能回传。

## 1. 接收与解压

在公司工作机接收唯一 `FE-004-remote-ops-v<版本>.zip` 和对应的外层 SHA-256 校验文件（例如同名 `.sha256`）。先使用校验文件验证外层 ZIP，再解压到全新目录；不要覆盖旧 P2-003 目录，也不要在旧 Compose 项目上执行。

```bash
sha256sum -c FE-004-remote-ops-v<版本>.zip.sha256
unzip -q FE-004-remote-ops-v<版本>.zip -d /opt/remote-ops-platform/fe004-v<版本>
cd /opt/remote-ops-platform/fe004-v<版本>
sha256sum -c MANIFEST-SHA256.txt
cat SOURCE-COMMIT.txt
```

将 `MANIFEST.json`、`SOURCE-COMMIT.txt`、`offline-images/MANIFEST.sha256` 和各 TAR 的 SHA 与包内文件逐项核对。任何 SHA、文件、源提交或镜像标签不一致都停止。

## 2. 创建公司受控输入

```bash
cp deploy/p2-003/.env.example deploy/p2-003/.env
install -d -m 700 deploy/p2-003/runtime/{secrets,certs,results,acceptance}
```

按 `deploy/p2-003/.env.example` 创建根密码、方向密钥、API/Gateway 内部 CA/证书、PVE CA/Token、Feishu Secret、Guacamole 扩展 JAR 和只读 catalog。将 `API_IMAGE`、`GATEWAY_IMAGE`、`FRONTEND_IMAGE` 保持包内冻结值；三项必须使用同一 ImageTag，不得手工 tag。

将 `APP_CORS_ORIGINS`、`GATEWAY_BROWSER_ALLOWED_ORIGINS`、`GATEWAY_GUACAMOLE_BROWSER_ORIGIN` 设置为同一个已批准 HTTPS origin（无路径），并将 `GATEWAY_HANDOFF_ALLOWED_PATHS=["/guacamole/"]`。浏览器证书 SAN、Nginx upstream CA 和文件权限必须先满足手册要求。

## 3. 安装并验证 Nginx

将 `deploy/p2-003/nginx/remote-ops-p2-003.conf.template` 安装到 `/etc/nginx/conf.d/remote-ops-p2-003.conf`，仅替换模板占位符、证书和 CA 路径；不要增加公开容器端口或改 Compose。

```bash
sudo nginx -t
sudo systemctl reload nginx
sudo ss -lntp | grep ':443'
```

Nginx `/` 代理正式前端；`/api/`、`/v1/browser/` 和 `/guacamole/` 必须继续使用既有受控路由。缺证书、CA、SAN 或 upstream 时停止，不关闭 TLS 校验。

## 4. 离线镜像导入和部署

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh preflight
bash deploy/p2-003/scripts/ubuntu-deploy.sh load-images
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
bash deploy/p2-003/scripts/ubuntu-deploy.sh validate
```

`preflight` 必须证明八个镜像（API、Gateway、Frontend、MySQL 8.4、MySQL 8.0、Guacamole、guacd、Nginx基础镜像）均与 Manifest/SHA/源提交绑定。`validate` 必须证明 frontend 仅加入 `frontend-ingress`、前端端口仅为 `127.0.0.1`、所有历史控制面和数据库网络边界未改变。

首次管理员创建只能由人工真实 TTY 执行 `bootstrap-admin`；AI或脚本不得输入密码。不要删除已有数据卷来重复初始化。

## 5. 浏览器验收

在公司工作机浏览器访问批准的 HTTPS origin：

1. 登录/首次改密；
2. 医院目录、详情、远程环境；
3. 申请工作空间、Gateway cookie-only handoff、Guacamole/RDP、我的会话、释放/重连；
4. 管理看板、审计查询、用户创建/禁用/解锁/重置；
5. 直接打开 `/hospitals/<脱敏ID>`、刷新和回退，确认 SPA fallback 不影响 `/api/`、`/v1/browser/`、`/guacamole/`；
6. 退出/401 后页面回到本地账号登录，普通用户访问管理员页面得到拒绝；
7. 浏览器开发者工具确认 Cookie 为同源、Secure、HttpOnly（适用项），URL 不出现 ticket、Token 或目标信息。

管理员和释放专项必须另外留证：

- 管理看板显示租约开始时间、预计结束时间、最后活动时间、持续时长、`RELEASING`/异常状态和脱敏错误提示；审计页支持操作者、动作、结果、对象类型、对象 ID 和时间范围筛选，结果成功/失败同时有文字和颜色语义。
- 普通用户释放和管理员 force-release 都要验证：外部会话可能存在时先进入 `RELEASING`，Gateway/Guacamole 受控会话随后断开，只有 revoke 与 disconnect 双事实成立才回到终态并归还实例；期间不得重复提交释放，也不得继续操作 RDP。Gateway/扩展查询失败时必须保持 `RELEASING`，不得把 revoke 成功当作 RDP 已断开。
- 选择一个受控同步记录，确认医院名称同步成功；医院目录仅按名称搜索，默认每页 20 条、总条数和上一页/下一页均可用，不显示或筛选区域。
- 用户管理仅支持停用、解锁、重置密码等保留审计的操作，不提供破坏历史的硬删除；确认退出登录会清理前端工作区状态并回到登录页。
- 检查所有页面的时间字段带 UTC 标识并按浏览器本地时区显示；不要以旧 r1 页面结果替代 r2 复验。

RDP 自签名证书仅按 ADR-0046 在指定 TEST/DEDICATED 目录允许 `ignore-cert=true`，保持 NLA；医院、预生产和生产禁止该例外。

## 6. 回滚和重新部署

```bash
bash deploy/p2-003/scripts/ubuntu-deploy.sh rollback
bash deploy/p2-003/scripts/ubuntu-deploy.sh deploy
bash deploy/p2-003/scripts/ubuntu-deploy.sh status
```

回滚只停止/删除容器和网络，保留 MySQL、Gateway、Guacamole 命名卷、审计和 PVE/Windows 状态。回滚后必须确认前端容器停止，再从同一总包目录 redeploy；不得用包外静态文件或手工 image tag 恢复。

## 7. 脱敏回传

回传 `status`、`preflight`、`validate`、浏览器验收矩阵、回滚/redeploy 结果和失败原因。删除真实 IP、域名、医院名称、用户名、账号、密码、Token、证书/CA内容、catalog、Fixture和原始浏览器截图；没有证据的项写 `PENDING`，不要把本机 PASS 写成公司通过。
