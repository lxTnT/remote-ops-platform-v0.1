# Frontend

Vue 3、TypeScript、Vite 医院目录与远程环境页面。

## 页面入口

- `/`：医院目录。普通用户由服务端返回已启用远程环境医院；管理员可按远程接入状态筛选全部同步医院。
- `/hospitals/:id`：医院只读主数据、远程环境脱敏状态，以及管理员扩展配置入口。
- `/admin/sync`：管理员查看最近飞书同步批次和失败明细，并触发手动同步。

页面通过 `/api/v1/auth/me` 获取当前登录态；首版未登录时显示本地账号密码登录表单，真实飞书 OAuth 和域账号登录延期。管理员初始化或重置密码后，页面强制引导修改密码。当前后端主线已提供登录、医院目录/详情和同步接口，但医院详情尚未返回 `remote_environments` 扩展字段，远程环境 CRUD 端点也尚未合入；`vpn_entry`、`bastion_url` 及其配置状态因此保持待后端契约，页面不回显原始地址。页面会显示待接入提示，不会把失败请求伪装成保存成功。

当前列表接口只返回数组，没有 `total` 或 `has_more` 元数据。目录、同步批次和同步错误页面采用非破坏性分页探测：整页结果允许继续探测，但空结果不会替换当前页，并会保留上一页和重试入口；后端补充分页元数据后应优先切换为服务端明确的 `has_more`/`total`。

开发命令：

```text
npm ci
npm run test
npm run typecheck
npm run lint
npm run build
```

生产构建默认使用同源 API 路径，个人本地 Vite 开发时需要在未提交的
`frontend/.env.local` 中指定后端地址，例如：

```text
VITE_API_BASE_URL=http://127.0.0.1:8000
```

FE-004 的正式镜像构建会拒绝注入 `VITE_API_BASE_URL`；公司 Ubuntu 不运行
Vite/npm，只通过主机 Nginx 的同源 `/api/`、`/api/health` 路由访问后端。
