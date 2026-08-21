# P2-003D 离线镜像和单一交付包规则

上一轮规则曾生成唯一候选包，但该包已因公司 Ubuntu 暴露的运行缺陷作废。修复后的代码、
任务书、台账和ADR-0038/D-038已完成冻结前审查；包级状态保持 `PACKAGE_PENDING`。冻结提交后，源码、
镜像Manifest和扩展JAR必须绑定同一完整SHA；若主线随后产生任何提交，当前包立即失效，
必须重新构建。

## 镜像清单

- `remote-ops/api:<冻结ImageTag>`（本地构建）
- `remote-ops/gateway:<同一冻结ImageTag>`（本地构建）
- `mysql:8.4`（业务与Gateway独立数据库）
- `mysql:8.0`（Guacamole 1.6.0兼容数据库）
- `guacamole/guacamole:1.6.0`
- `guacamole/guacd:1.6.0`

全部镜像必须以 `linux/amd64` 构建/拉取，记录镜像 RepoDigest、镜像 TAR SHA-256，
并绑定同一个冻结源码提交。
`ImageTag`是构建脚本和组包脚本的必填参数，不再使用固定`p2-003d`默认值；组包器会把同一
标签写入包内`.env.example`，最终包验证和Ubuntu preflight均会拒绝环境引用与Manifest漂移。

## Docker Hub不可用时的显式离线重建

默认构建仍从正式Dockerfile的`python:3.12-slim`在线构建，不会自动改用历史业务镜像。
只有确认Docker Hub不可用、当前依赖仍兼容且本机已经加载可追溯的历史正式API/Gateway
镜像时，才允许在个人电脑执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\tools\build-p2-003-offline-images.ps1 `
  -OfflineRebase -NoPull `
  -SourceCommit <当前冻结完整40位SHA> `
  -ImageTag <本次候选标签> `
  -ApiBaselineImage remote-ops/api:<历史可追溯标签> `
  -GatewayBaselineImage remote-ops/gateway:<历史可追溯标签> `
  -OutputDirectory <临时镜像输出目录>
```

执行前用`docker image inspect`确认两个基线均为`linux/amd64`，且
`org.opencontainers.image.revision`为完整40位、确实存在于当前仓库的Git commit。不得使用带`unknown`、
`local-uncommitted`或无法对应历史交付证据的镜像。脚本会把本地引用解析为不可变Image ID，
直接以该ID创建`network none`临时容器；输入tag只记录为审计证据，不参与容器创建。该路径
不调用BuildKit registry解析并禁止pull，
从指定commit的`git archive`建立临时上下文，在`--network=none`下重建并验证：

- 卸载旧项目distribution，删除旧工作目录和entrypoint；
- 当前项目仅以`pip install --no-deps --no-index`安装；
- 当前pyproject specifier（含PEP 508 extras依赖闭包）、Python版本和`pip check`通过；
- tracked `app`、`alembic`、配置和entrypoint集合/哈希精确，import来自当前受控目录；
- 新镜像为`linux/amd64`且Image ID不同于基线；
- 临时容器提交后的环境、用户、端口/卷/健康检查等继承配置与基线等价，entrypoint和workdir
  精确恢复为当前组件值；
- labels与`MANIFEST.json`均记录当前commit、`offline-rebase`、基线Image ID、原revision和审计tag。

构建只写入本次独占临时镜像标签和同盘临时输出目录；业务镜像 TAR 从已验证的临时镜像 ID
保存，并仅在 TAR 内写入候选正式标签。历史 P2-003 六镜像路径覆盖 API/Gateway；FE-004
在同一受控流程中增加 Frontend，形成八镜像路径。归档标签重写器只允许
`remote-ops/api`、`remote-ops/gateway` 和 `remote-ops/frontend` 三个业务仓库，官方运行时
镜像保留其上游标签。各路径的镜像内校验、Manifest和SHA
全部成功后才发布本机正式目标标签。失败时脚本清除本次临时物料；若正式目标标签原先存在，
恢复其原Image ID而不是删除或覆盖。组包、包验证、Ubuntu预检、加载和运行时验证都会再次
校验这些来源字段以及现场实际加载的Image ID，任何字段缺失或在线/离线语义冲突均停止。

任一项失败即停止，不得把输出TAR送往公司。该动作只产生临时镜像物料，不生成ZIP；
最终ZIP仍须等最新提交重新冻结并通过全部发布门禁后唯一生成。

## 单一ZIP

正式包只能在P2-003A～D范围冻结、代码/测试/手册/台账完成后生成，且只能有一个ZIP。
包内至少包含：

- 根级 `deploy/p2-003/`；
- `offline-images/*.tar`、Manifest、逐镜像SHA和`SOURCE-COMMIT.txt`；
- `extensions/remote-ops-guacamole.jar` 及其 SHA（由冻结提交构建，非真实凭据）；
- Ubuntu前置检查、部署、状态、验证和回滚脚本；
- 传输/解压/校验/结果回传手册；
- 不包含真实Secret、CA、证书私钥、医院数据或嵌套ZIP；扩展JAR本身不含公司配置，
  由冻结源码构建并在公司 preflight 中以 SHA 校验。

包生成后主线若有任何提交，原包立即作废并必须重打包。
