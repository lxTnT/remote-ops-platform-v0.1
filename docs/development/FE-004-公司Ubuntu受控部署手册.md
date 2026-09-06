# FE-004 公司 Ubuntu 受控部署手册

本手册是 `FE-004-DELIVERY-TO-COMPANY.md` 的执行补充。技术权威仍为 Git 中的任务书、ADR、Compose 和脚本；本手册不包含任何真实环境值。

## 环境边界

- 个人电脑：执行 npm ci/build、Docker `linux/amd64` 镜像构建、离线 TAR/Manifest/SHA 和唯一 ZIP。
- 公司工作机：接收、校验、解压、编辑公司受控配置、驱动 Ubuntu 命令和浏览器验收。
- Ubuntu 24.04 VM：只执行离线 `docker load`、Compose、Nginx和验证；不下载/构建镜像。
- Proxmox/Windows VM/医院网络：由公司执行人员按已有 P2-003F 资料受控提供，真实数据不回传。

## 个人电脑最终包构建前置条件

FE-004 的 `-IncludeFrontend` 构建发生在个人电脑，不能转移到公司 Ubuntu：

```powershell
$env:VITE_API_BASE_URL = ''
.\tools\build-p2-003-offline-images.ps1 `
  -ImageTag <同一冻结提交标签> `
  -SourceCommit <完整40位提交SHA> `
  -IncludeFrontend `
  -NoPull
```

执行前个人 Docker 必须已有 `nginx:1.27-alpine` 的 `linux/amd64` 官方镜像；缺失时先在可联网的个人电脑执行一次受控拉取，再重新运行构建。`-NoPull` 会在缺少该基础镜像时立即失败，不会把下载动作隐藏在构建中。前端依赖由冻结源码的 `package-lock.json` 通过 `npm ci` 生成，`dist/` 只存在于临时构建上下文，不进入源码或公司执行端。即使传入 `-OfflineRebase`，该开关只表示 API/Gateway 使用离线基线重构；前端仍需个人电脑本地 npm 依赖获取和本地 nginx 基础镜像，不能宣称整个 FE-004 构建完全断网。

构建保存 TAR 时，归档标签重写器只允许三个受控业务镜像：`remote-ops/api:<tag>`、`remote-ops/gateway:<tag>` 和 `remote-ops/frontend:<tag>`；MySQL、Guacamole、guacd 与 Nginx 基础镜像保留官方标签。重写器会一致更新 TAR 内的 `manifest.json` RepoTags，以及 OCI `index.json` annotations（`io.containerd.image.name`、`org.opencontainers.image.ref.name`）；不会通过 `docker tag` 改写稳定目标标签。历史 P2-003 六镜像路径不包含前端，FE-004 必须使用 `-IncludeFrontend` 生成八镜像 Manifest。

只有镜像 TAR、Manifest、`SOURCE-COMMIT.txt`、JAR、唯一 ZIP 均绑定同一冻结提交并完成发布门禁后，才将 ZIP 传给公司工作机。

## 必须按顺序执行

| 顺序 | 动作 | 通过条件 |
| --- | --- | --- |
| 1 | 外层 ZIP SHA、解压到新目录 | SHA正确、目录无旧包混入 |
| 2 | `MANIFEST-SHA256.txt`、`SOURCE-COMMIT.txt`、镜像 Manifest | 每个文件和八个镜像绑定同一完整提交 |
| 3 | 创建 `.env`、Secret、CA、JAR、catalog、Fixture | 权限最小，真实值不进入 Git/回传 |
| 4 | `preflight` | Compose、Origin、证书、镜像、网络和现场证据全部 PASS |
| 5 | `load-images`、`deploy`、`status` | 只使用包内镜像和脚本，frontend/API/Gateway健康 |
| 6 | `validate` | 前端单成员网络、回环端口、API/Gateway/Guac既有门禁均 PASS |
| 7 | Nginx `-t`/reload | 443 TLS正常，四条同源路径命中各自后端 |
| 8 | 浏览器全量验收 | FE-002/P2-004/FE-003功能及Cookie/401/权限/SPA刷新PASS |
| 9 | rollback/redeploy | 前端停止/恢复，持久卷与审计保留 |
| 10 | 脱敏证据回传 | 真实值和原始公司材料已清除，PENDING边界明确 |

任何步骤失败都停止后续浏览器操作，先保留失败原因和包版本。不得在现场修改脚本、Compose、前端静态文件、镜像标签或关闭 TLS/Origin/网络门禁。
