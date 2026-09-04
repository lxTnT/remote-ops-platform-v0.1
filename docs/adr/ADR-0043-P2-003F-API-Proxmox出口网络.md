# ADR-0043：P2-003F API Proxmox 出口网络

状态：`PARTIALLY_SUPERSEDED_BY_ADR-0067（API 基线保留；FE-012 worker 成员范围已替代）`
日期：2026-08-10

> 2026-09-05 说明：ADR-0067 仅替代本 ADR 决策 2 的“仅 API 成员”范围，扩展 FE-012
> 的 `revoke-worker` 只读 PVE 出口。bridge 属性、最小权限、IT/主机防火墙证据和不得跨功能
> 复用出口等其余约束继续有效。

## 背景

公司脱敏证据表明 Ubuntu 主机到 Proxmox TCP 可达，但 P2-003 API 容器访问 Proxmox
API 超时。现有 API 只连接 `app-db`、`remote-ops-control` 和 `api-ingress`，没有独立
的 Proxmox 出口。主机可达性不能证明容器具备相同出口路径，导致 Proxmox refresh 返回
`PROXMOX_UNAVAILABLE`，P2-003F 后续现场闭环被阻断。

## 决策

1. 在 P2-003 Compose 中增加独立 `proxmox-egress` bridge；它必须是非 internal、
   `com.docker.network.bridge.enable_ip_masquerade=true`、
   `com.docker.network.bridge.enable_icc=false`。
2. P2-003F 原始基线仅由 `api` 加入 `proxmox-egress`。FE-012 的 `revoke-worker` 扩展见
   ADR-0067；API 仍保留 `app-db`、`remote-ops-control` 和 `api-ingress`，不得加入
   `feishu-egress`、`rdp-egress`、`guac-backend` 或 `gateway-db`；除 ADR-0067 明确的
   worker 外，其他服务不得加入 `proxmox-egress`。
3. preflight、Windows PowerShell 静态门禁和 Ubuntu runtime validator 必须分别检查
   声明拓扑、实际 Docker 网络字段和单成员集合。缺失网络、错误成员、internal、
   masquerade 或 ICC 不符合时均 fail closed。
4. `proxmox-egress` 的 Docker 成员/选项不等于公司 IT/主机防火墙目标 allowlist。
   `validate` 额外要求脱敏 `P2_003_PROXMOX_EGRESS_EVIDENCE_FILE`，证据只保留三行
   结构化批准状态，不记录真实目标、地址、规则、凭据或日志。

## 后果与待验证项

- 本机 Compose、静态和负向门禁可证明 API 具备声明级最小出口合同；Docker 可用时再
  执行真实网络字段回归。
- 公司 Ubuntu 必须用最新源码绑定的包重新部署，并取得 Proxmox egress 的 IT/主机
  防火墙或等效批准证据；此前 API 容器超时的现场闭环需重新验证。
- 本 ADR 不修改 Proxmox 凭据、CA、目标地址、代理配置或 IT 规则，也不表示 P2-003E
  真实 Guacamole 闭环已通过。没有公司证据时缺陷保持待验证，P2-003E 不得标记通过。

## 不采用的方案

- 复用 `feishu-egress` 或 `rdp-egress`，扩大跨功能出口成员。
- 将 API 加入 `guac-backend`、`gateway-db` 或共享非 internal 网络。
- 仅依赖 Docker 网络成员或主机 TCP 可达性，跳过 IT/主机防火墙 allowlist 证据。
