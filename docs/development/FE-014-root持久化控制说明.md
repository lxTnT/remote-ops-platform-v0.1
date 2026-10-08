# FE-014 root 持久化控制说明

本说明适用Linux受控canonical运行目录和已审FE-014 B源码。它不授予部署或PVE启用权限；截至2026-10-08，固定79c已在公司受控合成环境完成限定Linux/数据库/公开入口/API页面验收，具体范围见本说明末尾。

## 生命周期及命令

- 首次安装初始化DB仍为false。完成配置/凭据/CA/schema/唯一worker/source/image检查后，由获授权root最后显式执行`bash scripts/proxmox-refresh-control.sh enable --reason ACTIVATION_BEGIN`。
- 不在服务启动、迁移、日常升级或重启时调用enable/强制写DB true。
- 运维查看：`bash scripts/proxmox-refresh-control.sh status`。网页仅管理员只读状态；没有HTTP启停接口。
- 运维停用：`bash scripts/proxmox-refresh-control.sh disable --reason MAINTENANCE_DISABLE`（其他合法原因沿既有合同）。原顺序仍是DB false提交后排空，DB false跨重启保留；不要求把持久env改false。
- 保护/time_block/circuit/pending不由重启清除。修复原因后再在明确授权下root enable。

## enable的持久化与证明

必须以DB确认false、原activation-preflight/活动与保护门禁通过为起点。唯一worker的source/image/Cmd/UID及运行ENV必须已核；ENABLED且healthy可复用同CID，DISABLED/STOPPED只定向重建。UNKNOWN/重复/漂移/ENABLED不健康拒绝。

持久`.env`的唯一`APP_PROXMOX_BACKGROUND_REFRESH_ENABLED`键受控改true。缺键、重复、非布尔值、软/硬链接、非root安全权限、父路径漂移均拒绝。保留其他所有字节及mode/owner：同目录独占临时文件→文件fsync→原子replace→父dir fsync。helper只实现这一个键及精确原值恢复，纳入wrapper可信input_paths及摘要，并在执行前校验其字节/身份。

文件修改前创建已有inflight门闩。原env完整字节和before/after摘要、身份、阶段写在门闩目录内本invocation独占的`env.<invocation>.before`及`env.<invocation>.json`，root-only目录0700/文件0600；不向日志或公共输出打印env/秘密。备份和记录精确保留，不覆盖历史动作。

先验证原完整input集；合法修改后仅重绑定本动作生成的env字节/inode。其他所有input内容和metadata必须仍逐项等于原集，不整体重新信任外部变化。APPLY使用更新后的fingerprint和新v2 proof；canonical request hash、锁、phase、invocation绑定保持。还原原env也按相同窄规则重绑定。

成功同时要求：持久true、唯一正确worker ENV true/healthy、DB确认true以及本动作门闩清理确证。仅修改文件或仅启动worker都不是成功。

## 失败、残余与受控恢复

文件前失败无持久副作用。文件/worker/APPLY失败后只沿已有attested fence/drain读取及精确停止动作处理，不自动重放enable，不直接把DB写false。

- DB确认false、精确已知worker停止且drain确认时，才能恢复原env并窄重绑定，再确认worker保持停止、更新私有恢复记录和清本动作门闩。原失败结果仍FAIL，不能冒称本次开启成功。
- DB true或UNKNOWN、CONTROL_COMMIT_UNKNOWN、worker/input身份无法确认，保门闩和备份及真实状态；仅对已确认属于本动作的唯一worker可停止以防新后台请求。未知对象不猜停，不清保护/pending。
- 仍pending时不跳过排空。沿既有settle-only入口核收尾；失败enable没有owner attestation时，现有入口会拒绝未确认owner。保留pending/残余供PM签发现场恢复步骤，不新增读取owner或恢复写DB协议。
- 外部文件/记录漂移沿CONTROL_INPUT_CHANGED拒绝并不覆盖外部修改；已尝试文件还原遇到文件系统失败使用固定CONTROL_ENV_RESTORE_FAILED。目录fsync/操作结果未知不记录恢复PASS。
- 进程崩溃/UNKNOWN时保留inflight及原字节，status只显示残余；下一写操作被RESIDUAL_GATE_BLOCKED拒绝。不要删除门闩、猜原env值、按进程名停止对象或以重启代替恢复。

真实true/UNKNOWN的应急处理由PM依据现场证据单独签发恢复卡。卡必须绑定原invocation、before/after hash、source/image/完整CID、现有锁/attestation和确切停止/排空证明；本说明不提供绕过门禁的通用恢复命令。只有已确认成功或已知安全收口后才可按精确归属清临时秘密副本；UNKNOWN原件不清。

## 验证界限

本机adapter、真实Linux六POSIX、MySQL行为/迁移、c+d及D1真实控制入口、D2真实认证/API/页面按各自证据组合接受，未受影响项继承。不能互相冒充环境或单次全成功；helper无Windows弱fallback。完整范围与保留限制见[受控验收汇总](../reports/FE-014-受控开发验收汇总-20261008.md)。


## 宿主Python运行时与固定诊断码

root入口当前Python必须来自已批准的运行时。内部host preflight保留该解释器的词法venv路径，只向该子树传PATH（可信bin加固定工具路径）、HOME、LANG、PYTHONNOUSERSITE和PYTHONDONTWRITEBYTECODE；Docker/Compose其它子调用保持固定工具PATH，不能导入整份.env或任意父环境。

解释器、bin/prefix及祖先须root-owned且不可group/other写，venv pyvenv.cfg须普通单链接/root/安全权限。允许可信普通symlink，但原target含独立`..`组件直接拒绝；目标链和前后身份均检查。不要把resolve后的系统python当作同一个venv：二者可指向同一binary但sys.prefix与依赖不同。运行时依赖按受控离线清单准备，不通过全局装包、关闭guard或修改制品补通过。

| 固定码 | 含义与处理 |
|---|---|
| CONTROL_HOST_RUNTIME_INVALID | 运行时路径/信任/前后身份不成立；核准入解释器、目录与symlink，不盲重试或降权限检查 |
| CONTROL_HOST_SCHEMA_VALIDATOR_UNAVAILABLE | 原内H明确报告schema验证依赖不可用；检查批准运行时依赖，保固定安全原因码，不公开原配置/异常 |
| CONTROL_HOST_PREFLIGHT_FAILED | 内H其它拒绝或不能确认；按原原因及受控证据处理，不能把外层H通过代内层通过 |

三新码优先级85，CONTROL_COMMIT_UNKNOWN90与CONTROL_LOCK_LOST100仍优先；正常cleanup的泛化码不能遮蔽已知H失败。输出仍六字段，不附原env、cookie、Secret或任意traceback。

## 已完成事务与能力/运行开关

成功后inflight应清除，但env.<invocation>.before和.json的COMPLETE记录按精确归属保留，分类为已完成事务，不是未知残余。不得为目录全空删除恢复原件。文件能力true与数据库enabled=false可以同时成立：disable先写false再排空，文件能力仍true；普通重启或升级不能替代显式enable。

2026-10-08受控验收已证明同CID再次启用、DBtrue后的不同CID重建/新采样、原停用/排空及A0同0024读取和root disable。A0 enable、真实PVE目标、未知提交/全部故障组合、完整发布恢复演练不随正向通过自动接受。发生真实UNKNOWN仍按本说明保门闩/备份和原状态，不手写false或重放enable求绿。
