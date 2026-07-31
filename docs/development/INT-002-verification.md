# INT-002 本地验证记录

日期：2026-07-31
适用环境：个人电脑脱敏开发环境；未连接真实飞书、医院网络或公司环境
状态：本地通过，受控环境待验证

## 验证命令

```text
python -m pytest --override-ini addopts='' backend/tests
python -m ruff check backend
python -m ruff format --check backend
python -m mypy --config-file backend/pyproject.toml backend/app
```

## 结果

- pytest：34 passed，6 skipped；跳过项为未提供的本地 MySQL 8.4 运行时检查。
- Ruff check：通过。
- Ruff format check：通过。
- mypy：通过，检查 23 个后端源文件。
- 合成同步数据：4000 条，40 页，每页 100 条；未使用真实医院名称、地址、IP、域名、账号或凭据。

## 行为覆盖

| 场景 | 结果 |
|---|---|
| 配置化字段映射与分页 | PASS |
| 4000 条合成数据首次同步 | PASS |
| 重复同步与医院改名 | PASS；保持单条 `external_hospital_id` |
| 单条坏记录 | PASS；写入 `sync_errors`，其余记录继续 |
| 源停用/源缺失 | PASS；只更新 `enabled/source_status`，不删除关联历史 |
| 源不可用 | PASS；写入 `SOURCE_UNAVAILABLE`，保留最近成功缓存 |
| 重复触发 | PASS；不产生重叠运行 |
| HTTP 重试与超时 | PASS；使用合成传输失败替身 |
| 手动 API | PASS；管理员触发，医院主数据无 CRUD 写接口 |

## 待受控环境确认

- 飞书 Base 应用、表、视图和字段映射配置是否与实际租户一致。
- 受控环境最小权限、网络连通、每小时调度和生产日志脱敏。
- 使用脱敏结果确认真实 Base 分页、限流、字段类型和权限错误行为。
