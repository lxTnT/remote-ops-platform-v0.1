# 离线镜像包校验与导入

离线镜像与脚本 ZIP 是两个独立交付物。镜像包不得包含 `.env`、Secret、日志、测试结果或公司环境数据。

## 文件

- `remote-ops-guacamole-poc-images-v0.1.0-linux-amd64.zip`
- `IMAGE-BUNDLE-MANIFEST.md`
- `IMAGE-BUNDLE-SHA256SUMS.txt`

镜像包包含三个 Docker-load 兼容 TAR、内部 Manifest 和逐镜像 SHA-256：

- `guacamole/guacamole:1.6.0`
- `guacamole/guacd:1.6.0`
- `mysql:8.0`

## 公司 Windows 工作机校验

```powershell
$zip = '.\remote-ops-guacamole-poc-images-v0.1.0-linux-amd64.zip'
$actual = (Get-FileHash -LiteralPath $zip -Algorithm SHA256).Hash.ToLowerInvariant()
$expected = ((Get-Content -LiteralPath .\IMAGE-BUNDLE-SHA256SUMS.txt -Raw).Trim() -split '\s+')[0].ToLowerInvariant()
if ($actual -ne $expected) { throw 'Image bundle SHA-256 mismatch: stop' }
Write-Host 'PASS: image bundle SHA-256 matches'
```

不匹配时不得解压或导入，不得手工修改校验文件。

校验成功后：

```powershell
Expand-Archive -LiteralPath $zip -DestinationPath .\guacamole-poc-images-v0.1.0
scp -r .\guacamole-poc-images-v0.1.0 company-guacamole-poc:/tmp/
```

## Ubuntu 导入

先将脚本执行包安装到 `/opt/guacamole-poc`，然后执行：

```bash
cd /opt/guacamole-poc
sudo ./scripts/import-offline-images.sh /tmp/guacamole-poc-images-v0.1.0
```

预期：三个镜像分别显示 `PASS`、平台均为 `linux/amd64`，末行是 `RESULT: PASS`。

失败分支：

- SHA-256 不一致：停止，删除损坏副本并重新传输。
- `docker load` 失败：确认磁盘空间和 Docker daemon 状态，不删除未知镜像或数据。
- 平台不是 `linux/amd64`：停止，不启动容器。
- 标签缺失：停止，不手工改用其他版本标签。

导入成功后编辑本地 `.env`：

```text
OFFLINE_MODE=true
```

随后运行 `prepare.sh` 和 `deploy.sh`。离线模式会检查本地镜像并跳过所有 Registry 拉取。
