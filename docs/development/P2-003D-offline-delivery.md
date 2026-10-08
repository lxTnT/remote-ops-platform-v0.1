# P2-003D 离线镜像和单一交付包规则

## 2026-10-08适用说明

日常使用已提交源码构建开发候选，正式发布另按RELEASE-CHECKLIST冻结/唯一包。当前验收物料的SOURCE仍79c；后续文档/测试资产提交不能改标签冒同源，不为非交付状态记录反复组包。

参见[FE-014运行说明](FE-014-root持久化控制说明.md)与[受控验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)。

上一轮规则曾生成唯一候选包，但该包已因公司 Ubuntu 暴露的运行缺陷作废。修复后的代码、
任务书、台账和ADR-0038/D-038已完成冻结前审查；当前尚未生成新正式包。冻结提交后，源码、
镜像Manifest和扩展JAR必须绑定同一完整SHA；若主线随后产生任何提交，当前包立即失效，
必须重新构建。

## 镜像清单

- `remote-ops/api:<冻结ImageTag>`（本地构建）
- `remote-ops/gateway:<同一冻结ImageTag>`（本地构建）
- `remote-ops/frontend:<同一冻结ImageTag>`（FE-012 本地构建）
- `mysql:8.4`（业务与Gateway独立数据库）
- `mysql:8.0`（Guacamole 1.6.0兼容数据库）
- `guacamole/guacamole:1.6.0`
- `guacamole/guacd:1.6.0`
- `nginx:1.27-alpine`（FE-012 前端入口）

FE-012 当前默认路径包含上述八项镜像；历史 P2-003 六镜像路径仅作为兼容性回归。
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
  -OfflineRebase -NoPull -IncludeFrontend `
  -SourceCommit <当前冻结完整40位SHA> `
  -ImageTag <本次候选标签> `
  -ApiBaselineImage remote-ops/api:<历史可追溯标签> `
  -GatewayBaselineImage remote-ops/gateway:<历史可追溯标签> `
  -OutputDirectory <临时镜像输出目录>
```

FE-012/FE-004 的默认构建是八镜像路径，示例必须显式传入 `-IncludeFrontend`；未传入时仅保留
历史 P2-003 六镜像兼容路径，不能当作 FE-012 正式输入。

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
全部成功后才发布本机正式目标标签。构建器锁按规范化绝对 OutputDirectory 维度互斥，
相同目录的不同 ImageTag 串行、不同目录可并行；它只约束使用相同锁约定的受控构建器。由于 Docker
CLI 不提供跨命令 CAS，发布前的目标不存在/未改变重检只能缩小外部 `docker tag/rm` 竞争窗口，
不能伪造原子 no-clobber。当前实现拒绝预先存在的正式目标标签；失败回滚只清理本事务发布且
仍指向预期新Image ID的标签，发现外部改写或清理失败即固定 `BLOCKED`，不恢复或覆盖旧标签。
锁键生成前会检查 OutputDirectory 及其所有已存在祖先；只要发现 junction、symlink 或其他
reparse point 就拒绝该别名路径，不把别名解析成另一个锁键。staging/backup 输出目录只能在
精确输出父目录下创建，并以本事务唯一 owner marker、递归 reparse guard 和路径 leaf/parent
校验作为清理前提；staging 镜像 tag 只有在当前 immutable Image ID 仍等于本事务构建后捕获的
ID 时才可删除，外部替换、tag 消失或 rm/目录清理失败均固定 `BLOCKED`。
组包、包验证、Ubuntu预检、加载和运行时验证都会再次校验这些来源字段以及现场实际加载的
Image ID，任何字段缺失或在线/离线语义冲突均停止。

临时 rebase 容器只有 `docker create` 成功后才归本事务所有；其完整不可变 container ID 随即
记录，后续 start/exec/cp/commit/rm 均按 ID 执行，名称只作创建时冲突保护，名称替换不会触碰
已有容器；ID 缺失或容器删除失败固定为 `BLOCKED`。冻结上下文在创建成功后由当前事务持有，
唯一 owner marker、精确临时根路径和 reparse guard 覆盖 root/context/archive/expand 早期失败；
wheel/复制/校验失败会在函数内部按路径 ownership guard 清理并确认根目录消失，清理失败同样
固定为 `BLOCKED`，不会删除事务之外的临时路径。加载后的自有镜像最多保留一个精确 source alias：
`remote-ops/<component>:source-<full-lowercase-40-character-source-commit>`；跨组件、同后缀
错误前缀或旧发布 alias 均拒绝。官方镜像 native load 未执行时只记为
`PACKAGE_PENDING/COMPANY_PENDING`，不输出完整 GREEN。

正式 FE-012 组包入口还要求一个不入 Git、由公司官方原样加载产生的 native-load evidence sidecar：
schema 为 `fe012-official-native-load-v1`，必须 `result=PASS`、`evidence_origin=COMPANY_OFFICIAL_NATIVE_LOAD`、
`load_method=docker-load`、`daemon_version=29.1.3`，并绑定当前 source commit、当前八镜像
`MANIFEST.json` 的 SHA-256、ImageTag 以及八个完整 image ID。个人 Docker 的业务加载、测试输出或
手工 `docker tag` 均不构成该证据；sidecar 缺失、来自本地业务加载或与 Manifest 不匹配时，builder
固定输出 `PACKAGE_PENDING`/`BLOCKED`，不得发布正式 ZIP。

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
