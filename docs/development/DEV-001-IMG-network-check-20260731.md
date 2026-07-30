# DEV-001-IMG：公司 Ubuntu 镜像仓库网络检查

检查日期：2026-07-31  
执行环境：公司 Proxmox 上的 Ubuntu 24.04 VM  
执行目的：确认是否可以直接从 Docker Hub 获取 Phase 1 镜像

## 脱敏结果

| 检查项 | 结果 | 说明 |
|---|---|---|
| `registry-1.docker.io` DNS | PASS | 可解析；未记录原始地址 |
| `auth.docker.io` DNS | PASS | 可解析；未记录原始地址 |
| `production.cloudflare.docker.com` DNS | PASS | 可解析；未记录原始地址 |
| Registry HTTPS | FAIL | 连接被重置，未取得有效 HTTP 响应 |
| Auth HTTPS | FAIL | 连接超时，`http_code=000` |
| Docker 镜像下载 | NOT RUN | 基础 HTTPS 链路未通过，未执行 `docker pull` |

## 结论

公司 Ubuntu 当前不能可靠访问 Docker Hub 镜像仓库，不能把在线拉取作为 Phase 1 执行前提。DEV-001-IMG 必须在独立、具备 Docker 和外网能力的构建环境生成 `linux/amd64` 镜像包，再通过公司工作机传输到 Ubuntu。

本记录不包含真实 IP、代理地址、账号、Token 或公司网络拓扑信息。
