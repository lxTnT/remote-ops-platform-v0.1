# FE012-04 隔离文件传输 POC（NON-DELIVERY）

本目录是 FE-012 文件传输正式实现前的隔离验证物，明确标记为 **POC ONLY / NON-DELIVERY**。
它不是 `FE-012-remote-ops-v0.9.0-r1.zip`，不得复制到正式 P2-003 Compose project、正式
Guacamole、正式数据库或生产 Gateway。

## 当前结论

本机可以证明：

- 租约策略能够覆盖 Guacamole 的 `enable-drive`、`disable-upload`、`disable-download`、
  `drive-name`、`drive-path`、`create-drive-path` 六个服务端参数；
- browser handoff 只返回固定 `/v1/browser/handoff` 路径，不返回 catalog、目标地址、凭据或
  租约目录；
- 上传/下载方向、每方向一个并发、全局取消、开始审计失败拒绝、随机租约目录和 RDP 不受清理
  影响的边界可以用本机合同测试验证；
- Guacamole 1.6 公共 tunnel lifecycle listener 没有准确的文件传输 start/complete/fail/cancel
  事件。因此本 POC 没有使用 filesystem watcher 近似；无精确事件源时明确输出
  `UPLOAD_EVENT_ACCURATE=FAIL`、`DOWNLOAD_EVENT_ACCURATE=FAIL` 和 `POC_RESULT=FAIL`。

本机静态合同 PASS 不等于公司 Windows RDP PASS。公司真实 POC 仍必须按
`COMPANY-POC-RUNBOOK.md`执行；任何字段缺证据保持 `PENDING`，两个准确事件字段不能从目录变化推断。

## 文件结构

- `docker-compose.yml`：独立的 MySQL 8.0、guacd/Guacamole 1.6 试验 project；所有 volume/network
  名称固定带 `remote-ops-fe012-04-poc` 前缀。
- `scripts/`：`preflight`、`prepare`、`deploy`、`status`、`validate`、`rollback`、`cleanup` 和
  脱敏证据采集。`rollback` 默认只做 dry-run；删除数据需要精确确认词。
- `validator/`：只读静态契约检查和 12 字段结果输出。
- `templates/`：公司回传模板。
- `gateway/app/poc/fe012_04_file_transfer.py`：不被正式 Gateway 路由导入的 Python seam。
- `gateway/guacamole-extension/production/.../poc/`：不注册生产 manifest 的 Java seam 与测试。

本包不携带可直接加载的 Guacamole JAR；Java 目录是隔离的源代码合同和测试材料。公司若没有
另行批准、且明确标记为 FE012-04 POC 的 JAR，应只执行静态合同门禁并保持运行部署为
`PENDING`，不得把正式 JAR 填入 POC 的 `FE012_04_POC_EXTENSION_JAR_HOST_PATH`。

## 本机命令

从仓库根目录执行：

```powershell
$env:PYTHONPATH = (Join-Path (Get-Location) 'gateway')
python -m pytest gateway/tests/test_fe012_04_file_transfer_poc.py -q
```

Java/Maven 使用仓库既有的生产扩展测试门禁；没有 Java/Maven 时，不能把 Python 结果写成 Java
通过。使用 `build-poc-package.ps1` 生成的 ZIP 必须带 `POC-NON-DELIVERY` 名称，并且只作为
临时验证物。

## 严格边界

- 不修改正式 migration、环境策略 API、frontend、正式 Compose、项目台账或 `evidence/`。
- 不连接医院 VPN，不使用真实医院、生产 VM、正式凭据或真实文件。
- 不实现文件网页上传器、病毒扫描、配额、文件内容安全承诺或 Windows 本地文件删除。
- POC 失败时停止 FE012-05；不得以 watcher、手工数据库修改或包外脚本替代证据。
