# FE-012-20 / D-110 S3-COMPAT 作者修复记录

日期/最后本机验证：2026-09-12。适用Windows本地开发与合成测试；权威worktree `remote-ops-fe013-dev-20260911`，分支`codex/fe013-dev-20260911`。本批base：`c1813958cfe2740ddba4d0666e1a23800d6ee76c`；修复源码提交：`e760b88062e8d8f59dd61cf663beb139fb0db8c1`，父提交为该base。最终可审查HEAD由后续独立文档提交确定，不自写自引用SHA。

状态：`S1_CLOSED / S2_CLOSED / S4_CLOSED / S3_COMPAT_AUTHOR_FIX_READY / INCREMENTAL_REVIEW_PENDING / BASELINE_WARNINGS / COMPANY_PENDING / DEPLOYMENT_NOT_AUTHORIZED`。S3新后端的全局筛选/排序/计数/分页已在c181395独立通过；本批仅修S3-COMPAT/P2，作者不自行CLOSED。

已完整读取PM接受的独立报告`FE-012-20-D110-S1-S4-Incremental-Spec-Standards-c181395.md`及其`review-compat.test.ts`、`test_old_query_contract.py`和日志；原独立evidence只读未改。旧fa9f480真实路由忽略新参数仍200的独立复验1 passed继续继承，不在本轮重跑旧路由。权威：[任务书](../tasks/FE-012-20-PVE后台快照新鲜度与容量展示纠偏.md)、[验收矩阵](FE-012-20-验收矩阵.md)。本轮变更不重开设计7c57f30及S1/S2/S4关闭项，也不重做上一轮安全/全量/coverage检查。

## 唯一回执合同

现有`GET /api/v1/remote-environments`的`include_freshness` envelope添加可选字段`applied_summary_query`，不新增端点、服务或版本框架。只有已校验的summary参数确实参与该次items/total生成后，才构造回执；正常空页同样返回。其对象只允许两个必有字段：

| 字段 | 允许值 | 未指定 |
| --- | --- | --- |
| summary_state | DISABLED、CONFIGURATION_ERROR、BUSY_OR_BLOCKED、AVAILABLE、CHECK_FAILED、PENDING_UPDATE、NOT_RUNNING | 显式null |
| summary_sort | CAPACITY | 显式null |

至少指定一个summary参数才返回对象；只用原参数的envelope返回`applied_summary_query: null`。旧默认参数路径、未请求envelope时的原列表形状、原hospital/name/status条件和权限、nullable业务字段不变。summary非法枚举/空值/小写继续422；回执不是未处理的任意请求回显。

客户端仅在remote-environments专用normalize路径处理回执：普通对象、恰好两个必有键、值为上述枚举/null才保留；缺失、数组、错误字段/枚举、undefined、额外键均归为null。plain-list不视为支持新查询，其他集合normalize不变。此结构验证不等于查询已匹配；WorkspaceResources还逐值对照发起请求时捕获的state/sort，只有完全一致且请求代次仍有效，才提交新items/total/获取时间、ready及“已应用”提示。HTTP200、非空页和item含summary均不是支持证据。

## 未确认时的交互和请求边界

回执缺失、错误或不匹配时，显示“当前后端不支持此筛选/排序，尚未应用”，停用摘要选择框及CAPACITY参数，不做本页过滤/排序。保留用户选择供手动重试，并最多发起一次去掉两个summary参数的旧查询；name/status及原权限继续保留，回退到首个分页（offset=0，limit=10），不因高级条件失效扩大基础筛选范围。当前组件无hospital选择控件；API已有hospital_id透传和后端权限路径保持原样。

仅回退成功后显示该原查询的items/total/顺序，并明确标注“原有条件下的列表计数和顺序”。回退失败保留上次成功列表与获取时间并显示错误；没有成功历史时明确“当前条件下的列表尚未获取”，不展示未经确认的items。基本条件和分页仍可使用；普通操作/自动/可见性刷新不再探测高级查询。缺能力停止摘要驱动轮询；既有活动实例轮询如仍需要只发送原查询。用户显式点击“刷新列表”可重新探测一次，成功后恢复摘要控件及精确“已应用”提示。

所有异步成功/错误和回退前后都检查当前loadRevision、mutationRevision与mounted；迟到响应不提交也不启动新回退，离页停止。原页码越界修正保留且每次load最多修正一次；兼容回退直接从首分页开始，避免二次页码回退。无无界拉页、自动能力探测风暴或PVE调用。

## 版本化反例和直接验证

命令使用现有Python3.14.3/SQLAlchemy2.0.51/Alembic1.18.5及Vue3.5.40/Vitest4.1.10。未修改依赖或安装软件。下表python为`backend/.venv-fe013/Scripts/python.exe`；根目录pytest带`-B -m pytest --no-cov -q -p no:cacheprovider --tb=short`。vitest为`frontend/node_modules/.bin/vitest.cmd`，根目录加`--root frontend`。

| 证据 | 实际结果 | 范围/保存位置 |
| --- | --- | --- |
| 两个原兼容反例 RED → GREEN | 2 failed / 14 skipped → 2 passed / 17 skipped | `vitest run src/components/WorkspaceResources.compat.test.ts -t 'does not advertise' --root frontend`；compat-original-red.txt / compat-original-green.txt。两种旧契约分别有summary及缺summary；版本化用例先取得合法初页，再在AVAILABLE请求中收到旧契约，模拟回退/混版。原错误断言未弱化，新增初次缺回执及有界降级资产 |
| 后端回执 RED → GREEN | 3 failed / 8 passed → 11 passed，各2 warnings | `backend/tests/test_fe01220_summary_query.py`；仅子执行会话工具输出，无补造本地历史日志 |
| 客户端normalize RED → GREEN | 11 failed / 17 passed → 28 passed | `vitest run src/api/platform.test.ts`（frontend目录）；platform-red-frontend-cwd.txt / platform-green-vitest-final.txt |
| 最终直接前端消费者 | 76 passed / 3 files | platform.test.ts 28、WorkspaceResources.test.ts 29、WorkspaceResources.compat.test.ts 19；frontend-final.txt |
| 后端直接提供方 | 28 passed / 2 warnings | test_fe01220_summary_query.py、test_remote_environments.py、test_fe01220_get_cache.py；子执行会话工具输出 |
| 静态 | PASS | 后端2文件Ruff check/format、列表路由定向strict mypy（follow-imports=silent）；前端vue-tsc、5个变更文件ESLint/Prettier；typecheck-final.txt及会话工具输出 |

直接消费者覆盖缺/错/不匹配回执、正常新页及AVAILABLE零结果空页、第11条命中、全局顺序/计数、新旧字段、422、GET零PVE、旧参数有界回退、普通失败、初次回退失败、迟到成功/错误、离页及手动再探测。新测试在RED后增加边界用例，因此最终收集数高于首次RED。并行接线期间曾在API验证器导出前提前运行组件，出现未集成失败；最终76项为接线完整后的结果，不将该中间输出误作最终GREEN。

新日志仅在忽略目录`evidence/d110-s3-compat-local/`，不入Git。未重跑S1/S2/S4及安全全轮、完整后端/前端或新coverage；c181395独立317/48及前端73/3、作者314/48和188/17、fa9f480的82%均只属于各自历史SHA，不当作本批结果。原全仓mypy8项及2个未改Prettier文件继续BASELINE_WARNINGS，本批核对相应路径无diff。

源码定位：后端回执模型`backend/app/api/remote_environments.py:159`、处理完成后的构造点`:846`；客户端结构验证`frontend/src/api/platform.ts:57`、专用normalize`:243`；组件当前请求检查`frontend/src/components/WorkspaceResources.vue:651`、请求比对`:697`、单次回退`:709`、迟到错误检查`:751`、手动探测`:825`。原两个兼容反例在`frontend/src/components/WorkspaceResources.compat.test.ts:107`；空结果`:198`、无自动探测及手动恢复`:219`、迟到/离页`:317`和`:343`。

## 差异与门禁

源码范围仅列表response/路由、API客户端、WorkspaceResources及对应测试共7文件。S1共享writer、S2聚合、S4详情、迁移、worker、传输、安全业务及原静态告警路径相对c181395无diff；文档仅本记录、原修复记录历史提示、任务当前S3合同、验收矩阵、STATUS和知识库首页，不重写15份历史合同。6份文档的79个相对链接均存在，UTF-8读取及git diff --check通过；evidence、.agents和skills-lock.json不入Git。

真实MySQL41项、Linux/Compose强杀/接管/时间DB异常/最小能力、实际PVE规模/总负载与330/900覆盖、浏览器、恢复/回退和飞书同步回读保持PENDING。换服务器重新核验这些环境、软件及证据边界。没有VM、公司DB、真实PVE、浏览器、部署/启用、main合并/push、正式组包或后续P01/P02操作；稳定HEAD仅交PM安排本项增量复核后停止。
