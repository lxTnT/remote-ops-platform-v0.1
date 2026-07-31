# QA-001 本地质量门禁运行说明

## 前置条件

- Python 3.10 或更高版本。
- 在 `backend` 目录已安装项目开发依赖：

```powershell
python -m pip install -e ".[dev]"
```

不要在个人电脑配置公司、飞书或医院真实凭据。默认测试全部使用脱敏 fixture 和 Fake provider。

## 标准门禁

从仓库根目录进入后端目录执行：

```powershell
Set-Location backend
python -m pytest -q
ruff check app tests
ruff format --check app tests
mypy app
```

当前基线预期：全量 pytest 为 `48 passed, 6 skipped`（环境依赖和版本更新可能改变测试数量；以实际输出为准），Ruff 和 mypy 无错误。

个人电脑临时 Docker MySQL 8.4 运行时探针已验证 `6 passed`；该结果仅作为本地证据，不关闭公司 Ubuntu 运行时门禁。

## 只运行 QA-001 新增保护性测试

```powershell
python -m pytest -q tests/test_qa001_baseline.py
```

这些测试验证状态枚举、租约时间约束、单实例占用槽位和释放后的历史保留；不声称工作空间调度 API 已完成。

## MySQL 8.4 受控运行

MySQL 运行时检查默认跳过。只有在公司 Ubuntu 已按交付包准备好脱敏数据库、并确认不会带回敏感配置时，才由受控执行会话设置：

```bash
export RUN_MYSQL_RUNTIME_TESTS=1
export APP_DATABASE_URL='mysql+pymysql://<受控注入>@<受控地址>/<受控库>?charset=utf8mb4'
python -m pytest -q tests/test_mysql_runtime_constraints.py
```

实际地址和凭据不得写入 Git、日志、测试报告或回传个人电脑。受控结果只回传脱敏结论和失败分类。

## 失败分类

- 测试失败：先定位业务回归或 fixture 问题，不得直接放宽断言。
- MySQL 测试跳过：记录为 `PENDING`，不得写成 `PASS`。
- 工作空间/租约 API 不存在：保持矩阵 `PENDING`，由后续调度任务补齐，不在 QA-001 中创建业务实现。
- 真实飞书/医院/Proxmox/Guacamole 未执行：保持现场门禁 `PENDING`。
