# P2-003D 离线镜像和单一交付包规则

当前仅定义构建规则，不代表正式包已生成。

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
- Ubuntu前置检查、部署、状态、验证和回滚脚本；
- 传输/解压/校验/结果回传手册；
- 不包含真实Secret、CA、证书私钥、扩展JAR、医院数据或嵌套ZIP。

包生成后主线若有任何提交，原包立即作废并必须重打包。
