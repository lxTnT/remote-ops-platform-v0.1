# Windows 资产连接配置编辑

基线 6ba66bda，当前分支 codex/hospital-access-info。与医院接入信息、协作修复和临时协作同版。用户授权开发和隔离验证，部署前另行确认。

- 管理员从已登记的资产直接进入编辑，支持导入、向导创建及换绑后的当前资产。只展示当前主机、端口、用户名和域。不得展示、传回或记录旧密码。密码留空沿用原值；支持单项修改和清空域。修改平台连接配置，不修改 Windows 账号。自动启停复用资产已有配置入口，不随连接更新隐式改变。
- 编辑前读取绑定和占用。忙碌时禁止更新并提示当前占用人。空闲资产不要求手动切换维护；保留原状态和复用检查。不得变更 VM、连接编号、分配关系、历史租约、NLA 或证书策略。来源漂移、版本过期或映射不唯一时拒绝。原有配置任务、等待空闲、审核、幂等、异常恢复和生效核验仍适用。
- 管理员 GET /api/v1/admin/resource-onboarding/instances/{instance_id}/connection 返回 instance_id、editable、reason_code、occupant_name、hostname、port、username、domain、revision。受阻时仅返回状态与必要提示，连接字段为空。禁止缓存。沿用提交接口 CREDENTIAL_UPDATE，credentials 增加可选 hostname、port、revision；username_action 和 domain_action 保留，未修改密码省略 password。新版表单必须提交读取时的 revision。
- 主机 RPC connection 由管理员接口按资产实际绑定发起，字段为 version、action、operation_id（资产 UUID）、connection_id、proxmox_node、proxmox_vm_id。成功仅返回 version、action、operation_id、ok、hostname、port、username、domain、revision。revision 为主机生成的 64 位小写十六进制不透明校验值，绑定当前资产、连接及配置。跨层禁止回传密码和原始配置。
- 验收包括忙碌、来源改变、并发、空密码、敏感数据隔离、非管理员、导入与向导资产、未改变字段及其他连接原样保留，测试不得接触正式凭据和正式服务。

## 生效和恢复

管理员可从每行或详情的「编辑连接」开始。空闲时保存只变更实际修改的字段。域清空使用明确的 CLEAR。自动启停由详情原有独立控件维护。IP 或主机名仍应指向所选 VM。旧版只更正密码的请求仍限维护中的向导资产，新版必须携带当前版本。

提交后按资产预约，申请及唤醒跳过该资产。配置服务在共享服务空闲后执行现有分阶段生效流程，核实加载结果后才报告完成。明确拒绝的输入终止并释放预约；响应丢失时保留原操作，按同一操作核实。成功或失败记录操作人和结果，不记录连接内容。不得以配置加载成功替代 Windows 登录验收。

电源服务使用当前生效且已核对加载结果的 Catalog 为登记目标生成临时就绪检查地址表。只传递资产标识、主机和端口。原 PVE 托管范围、快照绑定摘要及持久化目标清单不变。未匹配的目标禁止回退到旧地址做检查。

部署前需同步核验主机接入服务、当前版本 API、Guacamole 及电源服务。隔离主机验证 Unix Socket、MySQL 并发、旧配置升级和回退、实际登录及修改地址后的关机唤醒。正式环境切换需另行确认。
