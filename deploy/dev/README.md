# 本地 MySQL 开发环境

- `mysql80` 是 D-008 当前正式开发基线，使用 MySQL 8.0 版本系列。
- `mysql84` 仅用于 D-020 候选兼容性验证，需显式启用 Compose profile。
- 两个服务都绑定本机回环地址，并显式使用 InnoDB、`utf8mb4` 和 UTC。
- 密码只从未跟踪的仓库根目录 `.env` 注入。

启停和迁移验证命令见 `docs/development/README.md`。
