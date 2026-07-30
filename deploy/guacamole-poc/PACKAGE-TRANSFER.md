# D-018 受控文件传输与校验

## 个人电脑生成

在仓库根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\guacamole-poc\build-package.ps1 -Version 0.1.0
```

输出目录包含：

- `remote-ops-guacamole-poc-v0.1.0.zip`
- `MANIFEST.md`
- `SHA256SUMS.txt`

打包脚本使用固定白名单，不递归复制仓库。ZIP 不包含 `.git`、`.env`、Secret、日志、缓存、运行证据、测试结果或公司环境数据。

若同时交付离线镜像，镜像使用 `OFFLINE-IMAGES.md` 描述的独立 ZIP、Manifest 和 SHA-256，不与本脚本 ZIP 混合。

通过公司批准的受控文件传输方式，将上述三个文件传到公司 Windows 工作机。

## 公司工作机校验

在三个文件所在目录执行：

```powershell
$zip = '.\remote-ops-guacamole-poc-v0.1.0.zip'
$actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
$expected = ((Get-Content -LiteralPath .\SHA256SUMS.txt -Raw).Trim() -split '\s+')[0].ToLowerInvariant()
if ($actual -ne $expected) { throw 'SHA-256 mismatch: stop and obtain the package again' }
Write-Host 'PASS: SHA-256 matches'
```

预期输出：`PASS: SHA-256 matches`。

若不匹配：不要解压、不要执行，删除损坏副本并重新通过批准渠道传输。不得手工修改 `SHA256SUMS.txt` 以消除错误。

校验成功后：

```powershell
Expand-Archive -LiteralPath $zip -DestinationPath .\guacamole-poc -Force
```

解压后先阅读 ZIP 内的 `MANIFEST.md`、`README.md` 和 `COMPANY-RUNBOOK.md`。
