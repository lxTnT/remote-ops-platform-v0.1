# PVE 与虚拟机统一时间同步调研

## 1. 结论

“Ubuntu VM 和 Windows VM 从 PVE 主机同步时间”可以作为本项目的统一时间架构，但必须按下列方式实现：

1. PVE 使用 `chrony` 持续同步到公司批准的可信上游时间源；
2. PVE 的 `chronyd` 仅向指定 VM 网段提供 NTP 服务；
3. Ubuntu 24.04 VM 使用 `systemd-timesyncd` 持续向 PVE 的 NTP 地址同步；
4. Windows VM 使用 Windows Time Service（W32Time）持续向 PVE 的 NTP 地址同步；
5. QEMU Guest Agent 保持安装和启用，用于虚拟机启动、暂停恢复或迁移后的时钟校正，但不将它视为持续时间同步服务。

**只做到 PVE、Ubuntu 和 Windows 显示相同时间，不等于已建立“可信时间”。** PVE 必须能证明它正在同步到公司批准的上游源。如果 PVE 仅依赖本地 RTC，或使用 chrony 的 `local` 模式在无上游时对外宣称可同步，只能达成内部一致，不足以关闭 D-021/R-015。

## 2. 推荐架构

```text
公司批准的可信时间源
        |
        | NTP / UDP 123
        v
PVE chronyd（NTP 客户端 + 受限服务端）
        |
        | NTP / UDP 123，仅允许 VM 管理网段
        +--------------------+
        |                    |
        v                    v
Ubuntu systemd-timesyncd   Windows W32Time
        ^                    ^
        +-- QEMU Guest Agent-+
            仅做启动/恢复校正
```

在当前单 PVE 节点 POC 中，PVE 可以同时担任内部 NTP 转发节点。进入预生产/生产后，建议由公司提供至少两个独立内部 NTP 服务节点，并让 PVE 和 VM 使用同一组可信源。Microsoft 对 Windows 客户端配置多个对等端时建议准备三个或更多时间服务器；如果只有两个，应将其中一个标记为后备。

## 3. PVE 主机的时间源

Proxmox VE 管理指南指出，PVE 7 及以后默认使用 `chrony` 进行 NTP 同步，且 PVE 集群本身依赖节点间精确的时间同步。因此，先使 PVE 获得稳定、可验证的上游时间，是 VM 同步的前提。

PVE 上的建议配置原则：

- 上游只填公司批准的 NTP 名称或 IP；
- 使用 `allow <VM网段>` 仅允许指定 VM 网段访问 PVE 的 NTP 服务；
- 通过主机防火墙将 UDP 123 限制到 VM 网段；
- 不使用 `allow all`；
- 在未获得可信上游的情况下，不使用 `local stratum ...` 来伪装“已可信同步”。chrony 官方文档明确说明，`local` 模式可以让实际未同步到外部时间的服务器，在客户端看来仍是“已同步”，它主要用于只要求机器间一致、不要求真实时间的隔离网络。

示意配置（占位符必须在公司环境替换）：

```conf
# /etc/chrony/chrony.conf
server <trusted-ntp-1> iburst
server <trusted-ntp-2> iburst
makestep 1.0 3
rtcsync
allow <vm-management-subnet>
```

验收命令：

```bash
timedatectl status
systemctl is-active chrony
chronyc tracking
chronyc sources -v
chronyc sourcestats -v
ss -lunp | grep ':123'
```

验收证据必须显示：

- `System clock synchronized: yes`；
- `chronyc tracking` 有明确的 Reference ID/源，且 Leap status 不是 `Not synchronised`；
- `chronyc sources -v` 至少有一个当前选中的可信源；
- UDP 123 仅按网络设计向 VM 网段提供。

## 4. QEMU 虚拟时钟与 Guest Agent 的能力边界

QEMU 默认可使虚拟 RTC 由主机时间驱动，这能让客户机在启动时获得合理的硬件时钟。但这不是客户操作系统内的持续 NTP 同步服务。

QEMU Guest Agent 的 `guest-set-time` 是一个由管理端调用的“设置客户机时间”命令。QEMU 文档将它的典型用途描述为：客户机被暂停、保存、恢复或迁移后，修正由暂停间隔引起的大幅时钟差，以便 NTP 更容易重新收敛。该接口不包含定期轮询和持续校时策略。

因此：

- QEMU Guest Agent 应安装并保持可用；
- 可验证 VM 启动、暂停/恢复后的时钟校正；
- 不得仅根据“Guest Agent 已启用”就宣布 Ubuntu/Windows 时间持续同步通过；
- Ubuntu 和 Windows 内部仍必须各自运行操作系统支持的 NTP 客户端。

## 5. Ubuntu 24.04 VM 配置

Ubuntu VM 使用 `systemd-timesyncd`，将 PVE 的 VM 网段地址作为明确 NTP 源。`timesyncd.conf` 的 `NTP=` 支持以空格分隔的服务器名或 IP；`FallbackNTP=` 只在没有其他时间源时使用。对受控的隔离环境，建议显式配置并清空公网后备源，避免状态含糊。

`NTP=` 会与网络接口获得的 NTP 服务器合并。如果 DHCP 或 per-link 配置下发了其他时间源，必须在网络配置中禁用/覆盖它，并以 `timesync-status` 和 `show-timesync` 显示的实际 Server 作为验收依据。

```ini
# /etc/systemd/timesyncd.conf.d/10-project-ntp.conf
[Time]
NTP=<pve-ntp-address>
FallbackNTP=
```

应用与验收：

```bash
sudo timedatectl set-ntp true
sudo systemctl restart systemd-timesyncd
systemctl is-enabled systemd-timesyncd
systemctl is-active systemd-timesyncd
timedatectl status
timedatectl timesync-status
timedatectl show-timesync --all
journalctl -u systemd-timesyncd --since '-30 min' --no-pager
```

验收证据必须包含：服务已启用且正在运行、`System clock synchronized: yes`、服务器为 PVE 的 NTP 地址、最近成功同步时间和当前偏差。

## 6. Windows VM 配置

当前 VM 为非域成员时，使用 W32Time 的手工 NTP 对等端配置。如果未来加入 AD 域，应改为从域层次（`DOMHIER`）同步，不要在本机手工配置与域时间机制竞争的第二条持续时间链路。

非域 Windows VM 示意命令（管理员命令提示符）：

```bat
w32tm /config /manualpeerlist:"<pve-ntp-address>,0x8" /syncfromflags:manual /update
net stop w32time
net start w32time
w32tm /resync /rediscover
```

验收命令：

```bat
sc query w32time
w32tm /query /source
w32tm /query /status /verbose
w32tm /query /configuration
w32tm /query /peers
w32tm /stripchart /computer:<pve-ntp-address> /samples:10 /dataonly
wevtutil qe System /q:"*[System[Provider[@Name='Microsoft-Windows-Time-Service']]]" /c:20 /rd:true /f:text
```

验收证据必须包含：

- W32Time 正在运行；
- `/source` 明确显示 PVE NTP 地址，不是 `Local CMOS Clock`、`Free-running System Clock` 或不可证明的公网默认源；
- `/status /verbose` 包含最后成功同步时间、层级和偏差；
- `/stripchart` 的连续样本偏差在项目阈值内；
- Time-Service 事件日志中没有未解决的时间源不可用、长期未同步或大幅跳变。

对工作组 Windows，W32Time 可能使用 Trigger-Start，服务在某些状态下会自动停止。如果项目要求它始终常驻，应按 Microsoft 对工作组 W32Time 的说明核对 `sc qtriggerinfo w32time`，并将最终服务启动策略纳入 Windows 模板基线；不应只将启动类型改为 Automatic 就假设问题已解决。

Windows 10 支持 W32Time 的上述配置和验证命令，但具体 Windows 版本的生命周期和授权是独立准入条件。时间同步通过不会自动关闭 Windows 版本风险。

## 7. 无互联网机房的可行方案

按优先级选择：

1. **公司现有内部可信 NTP**：由 IT/基础设施团队给出服务地址、责任人、上游源和可用性承诺。PVE 向其同步。
2. **受限出口 NTP**：仅允许 PVE 或专用内部 NTP 节点向指定、批准的外部时间源发起 UDP 123；VM 不直连互联网。
3. **硬件参考时钟**：机房部署获得 GPS/GNSS 或其他公司认可参考源的内部 NTP 设备，PVE 和其他内部 NTP 服务向其同步。

如果上述都不具备，chrony 可以使用本地参考模式保持机器间大致一致，但官方文档明确它不一定与真实时间同步。这种模式仅能作为受限 POC 的一致性方案，不是 Phase 1/医院网络/预生产/生产的可信时间方案。

## 8. D-021/R-015 关闭所需证据

建议在同一验收窗口内保存以下脱敏证据：

1. **时间架构批准记录**
   - 公司 IT/基础设施团队确认的可信上游时间源；
   - PVE 作为 VM NTP 入口的责任人、网络范围和故障处理方式；
   - 防火墙对 UDP 123 的最小放行规则。
2. **PVE 证据**
   - `timedatectl status`、`chronyc tracking`、`chronyc sources -v`、`chronyc sourcestats -v`；
   - 显示正在使用已批准上游，而非本地自由运行时钟。
3. **Ubuntu 24.04 证据**
   - `timedatectl status`、`timedatectl timesync-status`、`timedatectl show-timesync --all`；
   - 明确显示 NTP 服务器是 PVE，并且同步状态为 `yes`。
4. **每台 Windows VM 证据**
   - `w32tm /query /source`、`/status /verbose`、`/configuration`、`/peers`；
   - 对 PVE 执行 10 次以上 `stripchart` 偏差样本；
   - 最近 Time-Service 事件日志。
5. **一致性和稳定性证据**
   - PVE、Ubuntu、10 台 Windows VM 的同一时刻 UTC 时间和偏差摘要；
   - 持续至少 24 小时后重复采集；
   - 至少选一台 Windows VM 和 Ubuntu VM，分别做重启、暂停/恢复后的重新同步验证；
   - 无未解决的大幅偏差、时间源丢失或自由运行状态。
6. **Ubuntu 预检**
   - 按 D-021 原定关闭条件，重新执行完整 Ubuntu 预检并保存 `RESULT: PASS`。

建议项目验收阈值：所有节点正在使用预期时间源；连续样本无丢失；相对 PVE 的偏差绝对值持续小于 1 秒。该阈值是本项目的工程验收值，不是 Microsoft/Proxmox 官方对所有工作负载的通用精度承诺。

只有上述证据齐全且经项目经理审核后，才可以：

- 将 D-021 从临时豁免转为已失效/已关闭；
- 将 R-015 关闭；
- 将时间同步从 `PENDING` 改为 `PASS`；
- 解除进入 Phase 1/医院网络测试的时间同步门禁。

## 9. 官方资料

- [Proxmox VE Administration Guide — Time Synchronization](https://pve.proxmox.com/pve-docs/pve-admin-guide.pdf)
- [QEMU Guest Agent Protocol Reference — `guest-set-time`](https://qemu.readthedocs.io/en/master/interop/qemu-ga-ref.html#command-guest-set-time)
- [QEMU system invocation — virtual RTC](https://qemu.readthedocs.io/en/latest/system/invocation.html)
- [QEMU Guest Agent](https://qemu.readthedocs.io/en/latest/interop/qemu-ga.html)
- [Ubuntu manpage — `timesyncd.conf`](https://manpages.ubuntu.com/manpages/noble/man5/timesyncd.conf.5.html)
- [systemd — `timedatectl`](https://www.freedesktop.org/software/systemd/man/latest/timedatectl.html)
- [chrony official documentation — `chrony.conf`](https://chrony-project.org/doc/4.7/chrony.conf.html)
- [Microsoft — Windows Time Service tools and settings](https://learn.microsoft.com/en-us/windows-server/networking/windows-time-service/windows-time-service-tools-and-settings)
- [Microsoft — Windows Time Service](https://learn.microsoft.com/en-us/windows-server/networking/windows-time-service/windows-time-service)
- [Microsoft — W32Time 在工作组计算机上的 Trigger-Start 行为](https://learn.microsoft.com/en-us/troubleshoot/windows-client/active-directory/w32time-not-start-on-workgroup)
