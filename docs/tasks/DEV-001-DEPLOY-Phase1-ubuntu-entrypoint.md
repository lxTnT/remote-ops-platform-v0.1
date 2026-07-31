# DEV-001-DEPLOY：Phase 1 Ubuntu 统一部署入口

## 状态与目标

- 状态：开发完成，待公司 Ubuntu 执行验收。
- 目标：让公司执行人员通过一个安全、幂等、可审查的 Bash 入口完成 Phase 1 前置检查、离线镜像导入、Compose 配置检查和 MySQL 8.4 启动。
- 范围：只操作总 ZIP 解包后的 Phase 1 目录，不连接医院网络，不操作 P0 Guacamole MySQL 8.0。
- 运维形态：本任务只实现 Ubuntu 24.04 单节点、可审查、幂等的 Bash 入口；不引入 Ansible，也不要求 Ubuntu 安装 Python/Ansible。Ansible 作为未来多节点/多环境运维阶段候选，不纳入本总包。

## 入口与子命令

```bash
bash deploy/dev/scripts/ubuntu-deploy.sh deploy
bash deploy/dev/scripts/ubuntu-deploy.sh validate
bash deploy/dev/scripts/ubuntu-deploy.sh status
bash deploy/dev/scripts/ubuntu-deploy.sh down
bash deploy/dev/scripts/ubuntu-deploy.sh help
```

- `deploy`：Ubuntu 24.04 前置检查、`.env` 模式/示例密码检查、离线镜像逐文件 SHA 校验、加载两个 `linux/amd64` 镜像、Compose 配置检查、启动 MySQL 并等待健康状态。
- `validate`：显式调用 `ubuntu-validate.sh`，执行迁移、回滚、再升级、备份恢复和后端测试。
- `status`：只读显示 Compose 状态。
- `down`：停止 Compose 服务，默认不删除 `mysql84-data` 数据卷。
- `help`：显示用法。

脚本禁止 `docker pull` 和 `docker build`，不自动执行数据库迁移、回滚、备份恢复或删除卷。任何失败立即输出 `RESULT: FAIL` 和 `REASON`；成功输出 `RESULT: PASS`。

## 当前验证门禁

- 本机 Bash 语法、路径边界、镜像 SHA 校验逻辑和禁止下载/构建静态检查：待本任务完成。
- 个人 Docker 镜像构建和容器测试：已完成。
- 公司 Ubuntu 导入、启动和真实 MySQL 8.4 验收：未执行，必须保持“待验证”。
