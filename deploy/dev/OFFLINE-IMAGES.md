# Phase 1 离线镜像包

公司 Ubuntu 不能访问镜像仓库，因此镜像包必须在独立的 Docker-enabled 构建环境生成，再通过公司工作机传输。

## 构建环境要求

- Docker Engine/CLI 可用。
- 能访问镜像仓库。
- 构建平台可生成 `linux/amd64` 镜像。
- 已检出与代码 ZIP 相同的 Git 提交。

在仓库根目录执行：

```powershell
powershell -ExecutionPolicy Bypass -File .\deploy\dev\build-offline-images.ps1 -Version 0.1.0-r4
```

脚本会生成并校验：

- `mysql:8.4`
- `remote-ops/backend-validator:0.1.0-r4`

输出目录：

```text
deploy/dev/offline-images/dist/
├── remote-ops-platform-phase1-images-v0.1.0-r4-linux-amd64.zip
├── IMAGE-BUNDLE-MANIFEST.md
└── IMAGE-BUNDLE-SHA256SUM.txt
```

镜像包必须与代码 ZIP 独立传输。不得把镜像 TAR、`.env`、Secret、日志或运行数据提交 Git。

## Ubuntu 导入

在 Ubuntu 上只校验和导入，不执行 `docker pull`：

```bash
cd /srv/transfer/phase1-images
sha256sum -c IMAGE-BUNDLE-SHA256SUM.txt
unzip -q remote-ops-platform-phase1-images-v0.1.0-r4-linux-amd64.zip -d /tmp/phase1-images
cd /tmp/phase1-images
sha256sum -c /tmp/phase1-images/IMAGE-BUNDLE-SHA256SUMS.txt
sudo docker load --input /tmp/phase1-images/mysql-8.4.tar
sudo docker load --input /tmp/phase1-images/backend-validator-0.1.0-r4.tar
sudo docker image inspect mysql:8.4 --format '{{.RepoTags}} {{.Id}}'
sudo docker image inspect remote-ops/backend-validator:0.1.0-r4 --format '{{.RepoTags}} {{.Id}}'
```

校验失败、平台不是 `linux/amd64` 或镜像标签不一致时立即停止。镜像导入成功后，才执行代码 ZIP 中的 `ubuntu-validate.sh`。
