# 本地 MySQL 8.4 LTS 开发环境

- `mysql` 是 V1 新建业务数据库的默认开发服务，使用 MySQL 8.4 LTS 版本系列。
- 服务只绑定本机回环地址，并显式使用 InnoDB、`utf8mb4` 和 UTC。
- 密码只从未跟踪的仓库根目录 `.env` 注入。
- 本配置不连接、升级或备份 P0 Guacamole 的隔离 MySQL 8.0 实例。

启停和迁移验证命令见 `docs/development/README.md`。
