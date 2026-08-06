# P2-003D 离线镜像和单一交付包规则

上一轮规则曾生成唯一候选包，但该包已因公司 Ubuntu 暴露的运行缺陷作废。修复后的代码、
任务书、台账和ADR-0038/D-038已完成冻结前审查；当前尚未生成新正式包。冻结提交后，源码、
镜像Manifest和扩展JAR必须绑定同一完整SHA；若主线随后产生任何提交，当前包立即失效，
必须重新构建。

## 镜像清单

- `remote-ops/api:p2-003d`（本地构建）
- `remote-ops/gateway:p2-003d`（本地构建）
- `mysql:8.4`（业务与Gateway独立数据库）
- `mysql:8.0`（Guacamole 1.6.0兼容数据库）
- `guacamole/guacamole:1.6.0`
- `guacamole/guacd:1.6.0`

全部镜像必须以 `linux/amd64` 构建/拉取，记录镜像 RepoDigest、镜像 TAR SHA-256，
并绑定同一个冻结源码提交。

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
