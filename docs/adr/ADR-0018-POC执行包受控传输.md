# ADR-0018：POC 执行包采用版本化 ZIP 和 SHA-256 受控传输

状态：ACCEPTED
日期：2026-07-30

## 决策

个人电脑生成 `remote-ops-guacamole-poc-v<版本>.zip`，同时生成 `MANIFEST.md` 和 `SHA256SUMS.txt`。公司 Windows 工作机使用 PowerShell `Get-FileHash -Algorithm SHA256` 校验后才允许解压和执行。

打包脚本使用显式文件白名单，不递归复制仓库。ZIP 只能包含无真实凭据的脚本、模板和手册，不得包含 `.git`、`.env`、Secret、日志、缓存、本地运行数据、测试结果或公司环境数据。

真实 `.env`、目标地址和 Secret 仅在公司环境依据模板生成，禁止回传个人电脑或提交 Git。

大体积离线容器镜像作为独立版本化 ZIP 交付，使用独立的镜像 Manifest、逐镜像 SHA-256 和整包 SHA-256，不得混入脚本 ZIP。镜像包只允许包含固定平台的官方镜像 TAR 和校验元数据。

## 影响

- 每次交付必须使用语义化版本号生成新包。
- SHA-256 不匹配时必须停止，不得解压或手工修改校验文件。
- `MANIFEST.md` 记录版本、UTC 生成时间、任务、文件清单和变更说明。
- 脱敏执行结果不进入原始 ZIP，应使用独立、人工复核的回传文件。
