# 04 Guacamole部署记录

最后验证：2026-07-30

状态：Phase 0已验证，正式环境仍有FOLLOW-UP

## 目标

在Ubuntu 24.04管理VM上通过离线容器部署Guacamole、guacd和POC数据库，为Windows工作空间提供受控浏览器RDP入口。

## 实际结果

- Guacamole、guacd和MySQL离线镜像启动并通过健康检查。
- Guacamole Web仅绑定Ubuntu回环入口，MySQL和guacd不发布主机端口。
- 两台Windows工作空间浏览器RDP、分辨率、键盘、中文输入、剪贴板、断线重连和会话保持通过。
- 管理员与普通用户权限隔离通过。
- 上传/下载方向开关、连接目录隔离、临时授权和测试材料清理通过。
- 至少一家代表性医院的VPN→Web堡垒机链路通过。

## 关键踩坑

部署过程中曾遇到初始化SQL权限、Docker网络入口、Secret文件权限和Secret末尾换行问题。解决方式分别是按镜像实际用户组授权、拆分入口网络与内部网络、按实际组授予只读权限、生成无换行固定长度Secret。完整细节保存在Git报告和交付包中。

## 不能直接复用的结论

POC中曾对人工核对目标使用忽略RDP证书选项，不能带入生产。历史上需要手机热点的医院链路、正式上架换IP后的网络权限，以及医院端30分钟/2小时/8小时稳定性仍需重新验证。

## 权威入口

- `deploy/guacamole-poc/COMPANY-RUNBOOK.md`
- `deploy/guacamole-poc/PACKAGE-TRANSFER.md`
- `deploy/guacamole-poc/OFFLINE-IMAGES.md`
- `deploy/guacamole-poc/TEST-MATRIX.md`
- `docs/reports/phase-0-poc-result.md`
