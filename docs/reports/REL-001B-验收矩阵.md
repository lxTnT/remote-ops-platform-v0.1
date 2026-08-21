# REL-001B 验收矩阵

最后更新：2026-08-21

当前状态：`LOCAL_GATES_PASS / REUSE_DISABLED / COMPANY_NOT_REQUIRED`

当前分支：`codex/rel-001b-manifest-v2`

## 验收结果

| ID | 验收项 | 本机证据 | 状态 |
|---|---|---|---|
| REL001B-01 | backend/gateway/frontend/JAR 四类输入描述可从完整提交解析 | 四类 descriptor 解析，输入文件数与摘要输出稳定 | PASS |
| REL001B-02 | 非执行性文档变化不改变摘要，输入 blob 变化改变摘要 | `tools/test-rel001b-artifact-identity.ps1` | PASS |
| REL001B-03 | 路径穿越、反斜杠、重复、缺失和空 selector 固定拒绝 | fixture 负测 | PASS |
| REL001B-04 | Manifest v2 字段、输入摘要、制品 SHA 和工具链校验 | 合法 Manifest、篡改 artifact 负测 | PASS |
| REL001B-05 | 撤销制品、来源包和工具链漂移固定拒绝 | revocation、source package、toolchain drift 负测 | PASS |
| REL001B-06 | 旧 Manifest 继续走旧整仓绑定 | FE-009 validator legacy/positive/negative 回归 | PASS |
| REL001B-07 | shadow mode 能区分零差异和输入差异 | `SHADOW_MATCH` / `SHADOW_DIFFERENT` fixture | PASS |
| REL001B-08 | PowerShell 5.1、LF、敏感扫描和交付 validator 全门禁 | PS5.1 parser、REL-001B contracts、FE-009 validator/contracts、diff-check、范围和敏感扫描通过 | PASS |
| REL001B-09 | Spec 与 Standards 双轴审查 | 固定点 7f84926 的双轴审查，范围/证据问题已修正并复跑 | PASS |

## 已运行命令

```text
powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools/test-rel001b-artifact-identity.ps1
  RESULT: PASS
  REL001B_INPUT_IDENTITY_TESTS=9
  REL001B_MANIFEST_SHADOW_TESTS=9
  REL001B_GENERATOR_TESTS=3

powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools/test-rel001b-contracts.ps1
  RESULT: PASS

powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools/test-rel001b-contracts.ps1
  RESULT: PASS
  REL001B_CONTRACTS=PASS
  REL001B_FORMAL_REUSE=DISABLED

PowerShell 5.1 parser / git diff --check / allowed-path / sensitive-source gates
  PASS
  REL001B_CONTRACTS=PASS
  REL001B_FORMAL_REUSE=DISABLED

powershell.exe -NoProfile -ExecutionPolicy Bypass -File tools/test-fe009-validator.ps1
  RESULT: PASS
```

## 边界

- 本轮没有生成或修改镜像、JAR、ZIP，也没有启用组件复用。
- `FE-009C` 公司验证继续使用其既有冻结包，不读取本分支结果。
- 本任务不改变运行时、不生成正式包，也不要求公司现场重验；正式首次复用和生产 builder 接入仍明确禁用，必须另建启用任务并取得新的决策/定向验证。
