# FE012-04 公司隔离文件传输 POC 执行手册

状态：`POC ONLY / NON-DELIVERY / COMPANY_PENDING`

本手册只用于公司批准的隔离窗口。它不授权部署正式 FE-012，不改变现有 P2-003 运行环境。
不要使用真实医院、生产工作空间、正式凭据或医院 VPN；只用 IT 批准的临时 Windows RDP 测试 VM、
临时低权限账号和虚构测试文件。

## 0. 先校验边界

在公司工作机执行：

```bash
sha256sum -c FE-012-04-POC-NON-DELIVERY-*.zip.sha256
unzip -t FE-012-04-POC-NON-DELIVERY-*.zip
```

解包目录必须是新目录。若目录已存在、包名不是 `POC-NON-DELIVERY`、外层 SHA 不匹配，立即停止。
不执行正式 `deploy/p2-003/scripts/ubuntu-deploy.sh`，不使用正式 Compose project 名称，不挂载正式
JAR/catalog/volume/network。

## 1. 准备临时输入

```bash
cp .env.example .env
mkdir -p runtime/secrets runtime/results
chmod 0750 runtime
chmod 0700 runtime/secrets
```

`.env` 只能保留本 POC 的路径与版本项；密码必须是本机随机生成的临时 Secret 文件，不可内联。
`prepare.sh` 会生成临时 Secret 和合成 catalog。若替换 catalog 或 JAR，只能使用隔离测试物料，
不得从正式 P2-003 目录复制运行数据。

## 2. 自动门禁

本包不包含可直接加载的 Guacamole JAR，且 POC Java seam 不注册正式 manifest。若公司没有另行
批准的、明确标记为 FE012-04 POC 的隔离 JAR，到这里为止只运行 `validate.sh` 的静态合同门禁，
将运行部署和 `WINDOWS_VIRTUAL_DRIVE` 保持 `PENDING`；不得使用正式 JAR 冒充 POC 物料。只有
取得隔离 JAR 后，才继续执行以下 Compose 命令：

```bash
bash scripts/prepare.sh
bash scripts/preflight.sh
bash scripts/deploy.sh
bash scripts/status.sh
bash scripts/validate.sh | tee runtime/results/local-contract.txt
```

预期：Compose、离线镜像、loopback host binding、隔离资源名和输入权限为 `PASS`。`validate.sh`
输出中的 `UPLOAD_EVENT_ACCURATE=FAIL`、`DOWNLOAD_EVENT_ACCURATE=FAIL` 是当前无精确 Guacamole
事件源的故意 fail-closed 结果，不得改成 `PASS`。

## 3. Windows/Guacamole 现场矩阵

只有 IT 明确批准临时 Windows 测试 VM 后执行。连接配置仅使用本次隔离 POC 的随机目录，目录名不含
医院、用户、VM 或原始文件名。四种策略逐一验证：

| 场景 | 上传 | 下载 | 预期 |
| --- | --- | --- | --- |
| `NO_FILE` | 关 | 关 | 两方向无入口/拒绝 |
| `UPLOAD_ONLY` | 开 | 关 | 仅上传 |
| `DOWNLOAD_ONLY` | 关 | 开 | 仅下载 |
| `BOTH` | 开 | 开 | 两方向均可 |

每个方向同时只启动一个传输；第二个必须稳定拒绝。执行全局取消后，活动传输必须产生取消事件，
但 RDP tunnel 必须保持可用。开始审计持久化失败的注入/演练必须拒绝传输，不能影响 RDP。

### 精确事件证据要求

每个方向至少记录脱敏的 `start`、`complete`、`fail`、`cancel` 事件类别、稳定原因码、方向和
字节数。事件必须来自 Guacamole 协议或正式扩展事件；只看到文件出现/消失、目录大小变化或
watcher 日志时，该字段记 `FAIL`。

## 4. 回传

```bash
bash scripts/collect-evidence.sh
cp templates/POC-12-FIELDS.template.md runtime/results/FE012-04-POC-回传报告.md
```

填写 12 字段并人工脱敏。字段缺证据填 `PENDING`。如果任一准确事件字段为 `FAIL`，
`POC_RESULT=FAIL`，停止 FE012-05，不得进入正式迁移或生产实现。

## 5. 回滚/清理

先撤销临时 Guacamole 授权和临时 Windows 账号，再执行：

```bash
bash scripts/rollback.sh --stop
```

这只移除显式 FE012-04 POC 容器/网络，保留 POC 命名卷。确认已备份所需脱敏结果且批准删除全部
临时数据后，才可执行：

```bash
CONFIRM_FE012_04_REMOVE_DATA=REMOVE-FE012-04-POC-DATA bash scripts/rollback.sh --remove-data
```

脚本在 `compose down` 前再次检查 project/resource 命名空间；不要手工使用 `docker system prune`、
`docker network rm`、`docker volume rm` 或针对宽泛目录的删除命令。清理结果不能证明正式 RDP/租约
已经完成，必须单独回传脱敏状态。
