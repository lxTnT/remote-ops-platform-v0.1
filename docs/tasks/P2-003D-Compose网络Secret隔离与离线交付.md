# P2-003D：Compose 网络、Secret 隔离与离线交付

状态：`IN_PROGRESS`
负责人：交付/基础设施开发

## 范围

- 为 API、Gateway、Guacamole、guacd、MySQL 设计明确网络边界。
- 修复 `env_file` 造成的非必要 Secret 注入；服务只接收所需配置。
- 增加 CA/Secret 只读挂载、权限检查、固定端口和安全不变量检查。
- 为 Gateway 的控制网络与专用数据库网络形成可审查的 Compose 实现；网络解释已由
  `ADR-0035` 接受，仍需公司运行时网络证据。
- 为 Gateway 与 Guacamole 增加独立 `guac-extension-control` internal 网络、扩展
  Secret、Gateway CA 和只读 connection catalog；该网络只允许两个服务。
- 设计单一 ZIP、linux/amd64 镜像 TAR、Manifest、内层 SHA、外层 SHA、部署、
  回滚和结果回传说明。

## 非范围

- Ubuntu 不在线下载或构建镜像。
- 不把真实 CA、Token、账号、密码或医院数据放入 Git/镜像/ZIP。
- 不在范围冻结前生成正式交付 ZIP。

## 依赖

- P2-003A～C 全部冻结并完成实现。
- 个人电脑 Docker Desktop linux/amd64 构建能力。

## 验收

- Compose 配置检查通过：无 guacd/MySQL 宿主暴露，Gateway 控制面不公网暴露，
  Gateway 不加入 `guac-backend`。
- Secret 作用域检查通过，CA/扩展 JAR 只读且 checksum 可回验。
- 单一 ZIP 通过 LF、无嵌套 ZIP、Manifest/SHA、源码绑定和回滚检查。

## 当前本地进展（2026-08-02）

- 已完成 API、Gateway、两个 worker、三套数据库、Guacamole/guacd 的 Compose
  预发布实现，以及 `env_file` 禁止、端口隔离、三方向 Secret、扩展控制网、CA/扩展
  catalog 只读挂载和 JAR SHA 前置检查。
- 已更新离线镜像构建脚本，覆盖两个自研 `linux/amd64` 镜像和四个官方镜像；
  自研镜像通过 `org.opencontainers.image.revision` 绑定完整源码 SHA，Manifest
  和 `SOURCE-COMMIT.txt` 必须一致。
- A～D范围已冻结候选；单一最终 ZIP 构建脚本已实际生成并通过外层SHA、内层Manifest、
  双份一致的`SOURCE-COMMIT.txt`、扩展JAR SHA、LF、无嵌套ZIP和部署文本检查。该包只
  证明本机交付门禁通过，仍需公司P2-003E现场证据后才能关闭P2-003。
- 本地已通过 Compose 静态安全门禁、Gateway 27 项测试、Backend 135 项测试/10
  skipped、Gateway Ruff/mypy、Java 扩展 Docker Maven 测试/打包；公司 Ubuntu 网络、
  实际 Secret/CA/catalog、镜像导入和浏览器闭环仍为 `PENDING`。

## 允许修改目录

- `deploy/`
- `tools/`
- `docs/development/`
- `docs/project/`
