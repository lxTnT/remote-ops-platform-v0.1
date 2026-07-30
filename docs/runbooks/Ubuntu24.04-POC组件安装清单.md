# Ubuntu 24.04 POC组件安装清单

更新时间：2026-07-30  
适用范围：公司Proxmox中的Ubuntu 24.04管理VM  
执行位置：公司环境  
执行人：用户/公司执行会话

本清单是当前可执行安装步骤。Phase 0至V1的完整组件边界见[全量组件与离线准备规划](../architecture/全量组件与离线准备规划.md)。

## 1. 安装原则

- 当前只建设Guacamole Phase 0 POC，不安装完整业务平台。
- Ubuntu管理VM只安装容器运行时、SSH、校验和基础诊断工具。
- Guacamole、guacd和MySQL均在容器内运行。
- 个人电脑生成离线镜像包；公司Ubuntu校验后执行`docker load`。
- Guacamole Web端口只绑定Ubuntu回环地址，通过公司工作机SSH隧道访问；不直接开放8080到公司网络或公网。

Ubuntu 24.04是当前Docker支持的Ubuntu LTS版本。当前POC选择Ubuntu仓库提供的`docker.io`和`docker-compose-v2`，避免额外配置Docker软件源。不要同时混装Docker官方仓库的`docker-ce`系列软件包。

环境术语：

```text
Proxmox物理机：虚拟化宿主机
├── Ubuntu 24.04 VM：管理/应用VM，安装Docker和Guacamole容器
└── Windows 10 VM：远程工作空间VM
```

## 2. 安装前检查

```bash
cat /etc/os-release
dpkg --print-architecture
df -h /
free -h
ip -brief address
timedatectl status
```

确认：

- 系统为Ubuntu 24.04 LTS。
- 架构为`amd64`，与离线镜像包一致。
- 系统盘建议至少保留10 GiB可用空间；镜像和MySQL数据增长需要额外预留。
- 时间和时区正常。
- 不把IP、DNS、路由等原始输出传回个人电脑。

检查是否已有冲突容器组件：

```bash
dpkg -l | grep -E 'docker|containerd|podman|runc' || true
```

新系统预期没有相关软件。如果已有组件，先停止安装并确认来源，不直接卸载。

## 3. Ubuntu管理VM必须安装

| 软件包 | 用途 |
|---|---|
| `docker.io` | Docker Engine/daemon |
| `docker-compose-v2` | 提供`docker compose`多容器编排 |
| `openssh-server` | 公司工作机传输文件和建立SSH隧道 |
| `ca-certificates` | HTTPS证书验证 |
| `curl` | 健康检查 |
| `openssl` | 生成本地数据库Secret |
| `unzip` | 解压受控交付包 |
| `zip`、`rsync` | 打包脱敏结果和受控本地同步 |
| `jq` | 处理脱敏JSON检查结果 |
| `netcat-openbsd` | 受控端口连通性检查 |
| `qemu-guest-agent` | 与Proxmox安全交换VM状态和关机信息 |
| `systemd-timesyncd` | 时间同步；已安装时不会重复安装 |

执行：

```bash
sudo apt update

sudo apt install -y --no-install-recommends \
  docker.io \
  docker-compose-v2 \
  openssh-server \
  ca-certificates \
  curl \
  openssl \
  unzip \
  zip \
  rsync \
  jq \
  netcat-openbsd \
  qemu-guest-agent \
  systemd-timesyncd

sudo systemctl enable --now docker
sudo systemctl enable --now ssh
sudo systemctl enable --now qemu-guest-agent
sudo systemctl enable --now systemd-timesyncd
```

安全约束：

- 暂不把普通用户加入`docker`组；POC命令使用`sudo docker`，因为`docker`组具有接近root的权限。
- SSH只允许公司批准的来源访问；具体防火墙规则由IT按实际网段配置，不把真实地址写入仓库。
- 不运行网络来源不明的“一键安装脚本”。

## 4. 安装后验证

```bash
sudo docker version
sudo docker compose version
systemctl is-active docker
systemctl is-active ssh
systemctl is-active qemu-guest-agent
timedatectl show -p NTPSynchronized
```

期望：

- Docker客户端和服务端均返回版本。
- `docker compose`可用。
- Docker和SSH状态为`active`。
- 时间同步返回`NTPSynchronized=yes`；若为`no`，先让IT处理NTP再继续。

由于公司Ubuntu不能访问Docker Hub，不使用`docker run hello-world`作为验证，也不关闭TLS校验或配置未知镜像站。

## 5. 容器内组件

以下组件不通过`apt`安装，由离线镜像包导入：

| 镜像 | 用途 |
|---|---|
| `guacamole/guacamole:1.6.0` | Guacamole Web应用和认证配置 |
| `guacamole/guacd:1.6.0` | RDP/VNC/SSH协议代理，本POC主要验证RDP |
| `mysql:8.0` | Guacamole账户、连接和配置数据库 |

Apache Guacamole官方容器化部署本身就是Guacamole Web、guacd和数据库三个独立容器。guacd和MySQL不得映射到Ubuntu管理VM的对外监听端口。

## 6. 暂不安装

Ubuntu管理VM不需要安装：

- Java/JDK
- Tomcat
- 原生MySQL/MariaDB Server
- FreeRDP或xrdp
- Nginx/Apache HTTP Server
- Node.js/npm
- Python项目运行环境
- Vue/FastAPI应用
- Guacamole源码编译依赖

这些组件要么已经包含在容器镜像内，要么属于后续业务平台阶段。POC阶段安装会增加冲突和维护面。

## 7. 下一步

1. 把脚本ZIP和离线镜像ZIP传输到公司工作机。
2. 使用`Get-FileHash -Algorithm SHA256`校验两个ZIP。
3. 再从公司工作机传到Ubuntu VM。
4. 在Ubuntu二次校验并解压。
5. 导入离线镜像。
6. 从`.env.example`创建仅存在于公司Ubuntu的`.env`。
7. 执行预检、部署和验证脚本。

具体命令以Phase 0交付包中的`COMPANY-RUNBOOK.md`和`OFFLINE-IMAGES.md`为准。
