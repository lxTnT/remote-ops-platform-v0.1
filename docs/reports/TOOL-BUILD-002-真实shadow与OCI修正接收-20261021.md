# TOOL-BUILD-002：真实shadow与OCI修正接收

2026-10-21，PM，DEV-FAST-20261012。状态：NATIVE_COMPLETE / OCI_FIX_SOURCE_ACCEPTED / MATCHING_SOURCE_QUALIFICATION_PENDING。适用公司现有Ubuntu/daemon隔离builder，不是产品候选、部署或收益通过。

## 实际测量与原件

S0 d75a7df9a6f2604523565f8b2817e11712fd12c5，run e8b13d6dbf594915a3c7bfdde413cb62，native一次COMPLETE/cleanup COMPLETE，outer result131497bytes/32df27ce436f4fc8cff42f184324b7dfb4c400960fe056423b42fecee73c20fe原样保留。

| 项 | 实际观测 |
| --- | --- |
| 总monotonic wall | 117.142577677秒 |
| Maven | 1次，11.795158148秒；182tests/17reports/0skip |
| npm ci/build | 各1次，4.040338755/9.481472254秒 |
| docker save | 8次，共43.269023657秒 |
| T2 copy/cache probe | copy0，cache只读probe2 |
| 阶段 | JAR12.82798、IMAGES34.75180、EXPORT_VALIDATE62.96576、PUBLISH0.54859秒 |

阶段/命令为原time.time receipts，总wall为外层monotonic。PLAN/SOURCE receipt的0不代表实际耗时为零。尚无auto对照，不能据跳过编译计数推算实际收益。

PM核真实RESULT8225bytes/0aa2c03ac091385175e6c9e97adba1daf566d53b9d1770ae33c2b0fb101c6343，INDEX4249/54880968936b60587efe4fe43045614af2f573f15662452b8e9ed6d2bf05c4c7全26文件，SEAL474/cc5d966e7f9c367f5f400d890769572b847cc0591fb5624413482c5b37862d92。八archive、JAR及9个public hashes核同。原17容器全投影/6保护文件不变，13owned容器/3stage tag已清，窗口释放；发布资格材料和诊断依赖保留。

## 原资格为何未通过

frontend真实nested OCI index有唯一linux/amd64 runtime manifest和unknown/unknown attestation，runtime12层。原native及shell archive reader按目标平台选择而通过，新T2 reader错误要求nested总项数1，造成T2_PROOF_INVALID。此为新消费者实现/隔离图覆盖遗漏，公司环境或native构建并未失败。

PM已按生产者、reference、无Git runtime、retag与旧reader集中核对：只修T2共享选择，发布前也实际消费同一reader；保rootID/config/source/层路径与hash-size，不取首项、不忽略多个目标。API52/Gateway31/frontend12层原件均有hash和RootFS关系核同。准备tar.umask/sidecar收集参数/封存辅助错误保留，未作为额外源码缺陷或重放native。

## 修正及实际消费者接收

9197962ca96133e542c8a30a3727cc8e325312e0/treea70bba3fb536bd08221871b9cc0ccdf0c9a4260b，parentb637，3路径151add/6del。只有artifact_proof共享读取、reuse.publish_proof直接接线及小回归；旧native/shell/rewrite、descriptor/recipe依赖、3fd/peer/PVE/schema等保持。

独立Spec/Standards PASS、mustfix0：报告5257bytes/a884bb2311f8dee9534e5f8eec218a3487229732436b0f4e0b677bfd186d2b37。PM核修正RESULT5861/53cb6ee06bf53cf754330987b8ca714d0ec03b32c35e0661db5460de3cbdd018、INDEX1577/2cf0f98c75d0c30bbd00985c2e5443fd1dee569157274d1cecf8ad6d129a934a全9及SEAL438/47404dd1296a8f36a2413a9bf4ff4ce8433414370027dca8cf19e78a9dc18a19。Windows/Linux各3PASS/16subtest/0skip；三真实TAR经新T2/native/shell读取通过，owned前端副本原retag→三reader通过，18blob含attestation及9保护原件均保持，副本已清。没有新native/Docker动作或业务操作。

code919与artifact S0两来源分列：新reader接受旧图不回填原S0资格。旧QUALIFICATION_BLOCKED、117秒和全部首失败保持。修正recipe改变组件指纹，须绑定一次匹配新源的资格，不能删recipe依赖强迫旧源复用。

## 下一步

按[同一任务C1](../tasks/TOOL-BUILD-002-标准控制入口与T2构建复用-20261021.md)复用原窗口约束和已纠正执行/后验逻辑，冻结新源，一次完整shadow资格后再绑定唯一auto产品来源；资格不增加产品rc。以同一修正代码的真实shadow/auto总wall决定默认采用，测量前不扩新缓存/更多复用角色。公司原FE-013D接收、R-045/正式发布独立边界保持。原始配置、日志、归档及inspect只留公司私有位置；Git仅存摘要。
