# INT-001：飞书 OAuth 登录

## 状态

`IN_PROGRESS`（本地实现完成；真实OAuth登录延期）

## 目标

基于企业自建飞书应用实现平台登录，并把飞书用户映射为平台用户。飞书身份负责证明用户是谁，平台数据库负责角色、启用状态和会话生命周期。

## 依赖

- DEV-001：FastAPI、配置、日志和本地 MySQL 运行基线。
- DEV-002：`users` 表及迁移。
- 飞书应用凭据和回调地址仅由公司受控环境注入，不进入 Git、测试数据或交付包。

## 本任务范围

1. 登录入口和回调接口：`/api/v1/auth/feishu/login`、`/api/v1/auth/feishu/callback`。
2. 通过 provider adapter 隔离飞书 SDK/HTTP 细节，并提供测试替身。
3. 校验 OAuth `state`、授权码、租户身份和用户唯一 ID；不得信任前端直接提交的用户信息。
4. 按 `feishu_user_id` 幂等创建或更新本地用户，默认角色为 `OPERATOR`，管理员角色只允许受控配置。
5. `DISABLED` 用户不能新建会话；登录失败、回调失败和状态不一致返回稳定错误码并写审计日志。
6. 使用服务端会话或安全 Cookie 保存登录态；Cookie、日志和错误响应不得暴露授权码、Token 或用户敏感信息。
7. 提供登出和当前用户接口，供前端判断会话状态。

## 明确不做

- 不在前端保存飞书 `app_secret`、access token 或 refresh token。
- 不在 Git 或 `.env.example` 中放真实凭据。
- 不实现复杂组织架构同步、自动管理员授予或自定义账号密码登录。
- 不接入医院、Proxmox、Guacamole 或工作空间租约。

## 验收标准

- 正常授权后可创建/更新用户，并返回平台会话。
- 重复回调或重复登录不会创建重复用户。
- `state` 不匹配、授权码无效、身份查询失败均被拒绝并记录审计。
- 已禁用用户不能登录或新建会话。
- 登出后访问受保护接口必须重新认证。
- 测试替身覆盖成功、失败、重复、禁用用户和敏感信息不落日志场景。
- `.env.example`、部署说明和 API 文档不包含真实应用配置。

## 交付物

- 后端认证模块、provider adapter、迁移（如需）和自动化测试。
- 不含秘密的配置模板及本地开发说明。
- API 错误码和验收记录。

## 本地实现记录（2026-07-31）

- 已实现 `GET /api/v1/auth/feishu/login`、`GET /api/v1/auth/feishu/callback`、
  `GET /api/v1/auth/me` 和 `POST /api/v1/auth/logout`。
- 已增加 `oauth_states` 一次性状态表和 `auth_sessions` 服务端会话表；数据库只保存
  state/session 的 SHA-256 哈希，不保存授权码、access token 或 refresh token。
- 已增加 `HttpFeishuProvider` 与无凭据 `FakeFeishuProvider`，生产配置仅从受控环境注入。
  当前 adapter 使用飞书 OAuth v2 token 接口和 user_info 接口；允许租户、初始管理员 ID
  均为受控配置，登录不会把已有用户提升为管理员。
- 稳定错误码：`AUTH_STATE_INVALID`、`AUTH_CODE_INVALID`、`AUTH_PROVIDER_DENIED`、
  `AUTH_PROVIDER_UNAVAILABLE`、`AUTH_TENANT_MISMATCH`、`AUTH_USER_DISABLED`、
  `AUTHENTICATION_REQUIRED`、`AUTH_PROVIDER_NOT_CONFIGURED`。
- 本地脱敏验证：Fake provider 覆盖成功、重复登录幂等、state 不匹配、provider 失败、
  禁用用户、登出后重新认证和敏感信息不落响应/日志；未使用真实飞书凭据，未执行公司环境操作。
- 待后续受控验收：公司飞书应用回调地址/租户配置、真实授权成功、禁用状态联动和生产
  `Secure` Cookie 配置；完成前不得把本任务视为公司环境验收通过。

## 首版范围调整（2026-08-01）

- 保留本任务的OAuth实现、数据模型和接口，真实飞书登录不作为首版公司Ubuntu联调前置。
- 不新增本地账号密码登录、密码修改、重置和锁定体系。
- 个人电脑使用 `FakeFeishuProvider` 和测试会话验证登录后业务逻辑；公司Ubuntu首版不进行人工登录，受保护接口继续要求真实会话。
- 真实OAuth登录列为后续版本优化项；不得把测试身份或Fake provider部署到公司运行时。

