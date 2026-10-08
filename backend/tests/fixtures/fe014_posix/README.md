# FE-014 六项直接 POSIX 补证资产

固定生产 helper 为同一 Git 树 `deploy/p2-003/scripts/proxmox-refresh-env.py`。测试不修改产品、旧 FileAdapter/R1 guard/harness或工具；不创建Docker/DB/worker/PVE对象，不读生产 `.env`、业务inflight或公共锁。

## 门禁与运行

仅PM另签真实窗口后，在 Linux effective UID0 下执行。必须同时设置：

- `FE014_POSIX_OPT_IN=1`。
- `FE014_POSIX_ROOT` 为执行卡指定、事先创建的独占绝对空目录，basename须 `fe014-posix-<32位小写hex>`，root:root/0700，根及完整祖先无link且满足生产可信目录规则。用户所有的祖先不能仅靠末级chown解决。

缺Linux/root/opt-in/指定根时明确skip；错误路径/owner/mode/链接/非空根拒绝。默认pytest不会写宿主。测试独占marker阻止第二个执行者复用，失败/保全后的根不允许再次跑；不自动删旧根求重试。

已有依赖：Python3、pytest、标准库，使用项目当前环境，不安装新依赖或另造runner。六个node均在 `backend/tests/test_fe014_b_posix.py`：

1. `test_real_prepare_persist_restore_complete`
2. `test_real_recovery_directory_same_name_swap`
3. `test_real_links_preserve_foreign_files`
4. `test_real_publish_then_directory_fsync_failure_retains_backup`
5. `test_real_backup_same_bytes_new_inode_is_rejected`
6. `test_real_env_input_drift_is_not_overwritten`

未来执行命令（ROOT及输出路径由真实卡替换，当前不授权运行）：

```text
FE014_POSIX_OPT_IN=1 FE014_POSIX_ROOT=<已批准的绝对空根> PYTHONDONTWRITEBYTECODE=1 \
  python3 -m pytest --noconftest -o addopts='' backend/tests/test_fe014_b_posix.py -q -s \
  --junitxml=<执行卡证据目录>/fe014-posix.xml
```

使用`--noconftest`隔离仓库业务App/conftest，这六个独立文件系统测试不需要数据库URL或Gateway配置。Windows仅AST/collect和六项平台skip，不是POSIX PASS。不要使用`--showlocals`、输出env bytes或配置/Secret。

## 真实调用、失败保全和清理

正常路径直接production snapshot/prepare/persist/restore/complete，真实os/open/stat/dirfd/replace/fsync；不替换module.os、uid/inode、目录读取或worker。测试callback只核本测试根/marker归属，不代证生产FD9/Bash锁。

唯一故障替身在第4项：只对匹配本测试env父目录真实dev/inode的目录fd注入EIO fsync，file fsync和其它目录继续原函数。核实际env已发布、inode已更换、原backup保留，complete拒绝；不尝试猜恢复或签durability成功。该项断言确认后仍保留全部known publish-failure原件和marker，结果明确RETAINED，不报清理完成。

每case只登记并操作自己创建的精确对象，rename保持已登记inode链；输出仅相对路径、kind/mode/uid/gid/dev/inode/nlink/hash及固定状态。正常验证完成的case在teardown先核所有对象都已登记、identity不变，逐对象unlink/rmdir；不使用递归删除。未知对象/identity漂移/断言失败时保留原件，未通过的case不会自动清理备份。用户提供的顶层根不删除；若无保留case，marker清除并返为空根。若第4项或失败保留存在，根及marker留交审，下一次执行需PM指定新根。

硬链接直接按真实nlink拒绝CONTROL_INPUT_CHANGED；symlink直接snapshot的真实O_NOFOLLOW errno为ELOOP，不伪造helper固定码。wrapper公开错误映射/受控恢复不由这六项代签。

范围只为env文件系统安全，不签Bash公共锁/attestation、enable/disable/sameCID、实际MySQL/worker/stop-settle、PVE或部署。后续一组标准canonical运行卡单独验证。
