# INT-001/INT-002 application runtime controlled runbook

## 2026-10-08适用说明

生产bootstrap仍要求原人工TTY/隐藏输入流程；D2精确合成账号fixture只用于隔离测试，不是业务初始化后门。新功能运行与原业务部署分开登记，真实凭据不写Git。

参见[FE-014运行说明](FE-014-root持久化控制说明.md)与[受控验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)。

适用环境：公司 Ubuntu 24.04 / amd64。个人电脑只负责脱敏镜像构建、静态检查和交付包生成；本手册不得被理解为公司现场通过证据。

## 运行时组成

- `mysql:8.4`：V1 业务数据库，独立命名卷 `app-mysql84-data`。
- `remote-ops/api:<version>`：FastAPI、Alembic、INT-001/INT-002 API。
- 同一 API 镜像的 `sync-worker`：每小时调用 `python -m app.tasks.feishu_sync`，真实失败不会覆盖最近成功缓存。

## 受控配置

真实 `APP_FEISHU_*`、数据库口令和回调地址只写入 Ubuntu 的 mode 600 `.env`；不得回传、提交或打印完整 `.env`。字段和权限要求以 `docs/development/INT-002-controlled-runbook.md` 为准。

## 判定

本机测试/镜像导出 = `PASS (local/offline only)`；Ubuntu 无真实 Base 配置时只能判 `PENDING`。按D-031，首版使用本地账号密码登录；真实飞书 OAuth 和域账号登录延期，不作为本包现场门禁。首版现场门禁是 API 存活、MySQL 健康、Alembic 当前版本、真实 Base 同步结果和本地管理员登录验证，不得把部署入口 `validate` 单独写成真实飞书同步通过。

## 首次管理员引导

迁移和服务启动成功后，仅由人工在公司 Ubuntu 的真实交互式终端执行一次；stdin
和 stdout 都必须是 TTY。统一使用宿主安全入口：

```bash
bash deploy/app-runtime/scripts/ubuntu-deploy.sh bootstrap-admin
```

宿主脚本会在调用 Compose 前检查真实 TTY；管道、重定向、CI 或 AI/自动化执行器会
fail-closed。AI/自动化只能发起预检或提示人工，不能接收、代填或转发密码。命令通过
隐藏输入读取两次密码；密码不得写入命令行、环境变量、`.env`、普通日志或回传证据。
如果数据库已有用户或已被使用，不得删除数据库/卷、清空业务表或重复 bootstrap；只回传
脱敏的 `RESULT`/`REASON` 和错误类别。首次登录后必须修改临时密码。管理员用户管理 API
只允许管理员访问；管理员不能禁用或降级系统最后一个有效管理员。

## 回滚

先备份并停止 `api`、`sync-worker`，再由项目经理批准后显式设置 `ROLLBACK_TARGET` 执行 `ubuntu-deploy.sh rollback`。不删除 `app-mysql84-data`。
