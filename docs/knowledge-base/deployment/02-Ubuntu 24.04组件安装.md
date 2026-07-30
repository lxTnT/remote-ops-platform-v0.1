# 02 Ubuntu 24.04组件安装

最后验证：2026-07-30

状态：基础组件已验证；Phase 1依赖和MySQL 8.4运行时验收待公司环境执行

## 安装范围

Ubuntu管理/应用VM安装Docker、Compose、SSH、校验工具、诊断工具、QEMU Guest Agent、时间同步、Python虚拟环境和Node.js。MySQL、Guacamole和guacd都以容器运行，不在宿主机安装原生服务。

## 基础安装命令

```bash
sudo apt update
sudo apt install -y --no-install-recommends \
  docker.io docker-compose-v2 openssh-server ca-certificates curl gnupg \
  openssl unzip zip rsync jq netcat-openbsd qemu-guest-agent \
  systemd-timesyncd python3 python3-venv python3-pip python3-dev build-essential

sudo systemctl enable --now docker ssh qemu-guest-agent systemd-timesyncd
```

Node.js需满足项目的`>=20.19.0`要求。应使用公司批准的Node.js离线物料或签名仓库，不运行来源不明的一键安装脚本。

## 安装后验证

```bash
docker --version
docker compose version
python3 --version
node --version
systemctl is-active docker ssh qemu-guest-agent systemd-timesyncd
timedatectl show -p NTPSynchronized
```

## 镜像准备

当前网络可用时提前拉取并记录`mysql:8.4`镜像ID和SHA-256；网络收紧后使用受控镜像TAR和Manifest导入。P0的Guacamole MySQL 8.0镜像仅属于隔离POC，不代表V1业务数据库版本。

## 经验

组件安装必须分为“系统基础包”和“容器/应用依赖”两层。不要在Ubuntu上同时安装原生MySQL和容器MySQL，也不要在PVE宿主机安装业务组件。

## 权威入口

`deploy/dev/UBUNTU-24.04-RUNBOOK.md`包含完整安装、依赖准备、验收和回滚步骤。
