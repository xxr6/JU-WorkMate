# P2 身份、组织、权限与租户隔离

## 交付范围

后端版本 0.2.0。实现 22 张表、Alembic 初始迁移及固定 DDL 快照、离线租户初始化/账号关联/运行角色配置命令、HTTP 身份和组织权限接口。

身份：Argon2id 密码哈希；固定 HS256、issuer、audience、必需声明的短期 JWT；每次请求核对 PG 会话、用户、租户与成员状态；退出、停用、刷新后旧 access token 立即失效。Refresh token 只存 HMAC 摘要，轮换保留已用摘要，真正的旧令牌重放会撤销会话，猜错 token 的随机请求不会撤销他人会话。并发刷新同一 token 视为重放，前端必须串行化刷新。

组织：公司树、公司内部门树、岗位、成员、任职；支持组织创建、编辑、分页查询、树移动、受引用保护的删除，以及成员启停和密级/区域更新。树闭包事务维护并拒绝环；任职支持多岗位、时区有效区间；每成员最多一个 is_primary=true 的标记，切换前先移除旧标记/任职。岗位定义属于公司，部门管理员不能隐式创建公司级岗位。已关联知识库的公司不能直接改区域，部门/岗位不支持直接跨公司迁移，避免破坏既有权限与数据驻留。

权限：租户/公司/部门/知识库四类角色绑定；自定义角色创建、修改、删除及角色绑定/撤销。权限委派不得超出操作者自身动作和范围；扩大到后代的委派暂限租户级 role.manage。内置角色不可通过 API 修改，禁止停用或撤销最后一个有效租户管理员。

ACL：知识库 ALLOW/DENY 门禁、版本成员/公司/部门/岗位/角色授权；DENY 优先、PRIVATE 仅 owner、父级组织不自动获得所有正文。ABAC：密级、成员可处理区域、有效任职，以及限定 DSL 的 allowed_regions / allowed_company_ids / required_position_ids。allowed_regions 指数据处理区域，不是依据浏览器 IP 推断的物理位置。

文档权限查询复用同一 SQL 谓词：列表查询 document_query 与单文档 authorization/check。未发布、未审核、索引未 READY、未生效、已过期、旧版本与已撤回记录不满足普通读取；preview/history 是独立动作，仍受租户、区域、密级、知识库门禁与 ACL 限制。草稿版本可通过版本 access 接口编辑规则，提交后冻结。此阶段仅建立文档/版本的授权元数据；上传、解析、审核发布和检索业务仍属于 P3/P4。

## 数据库隔离和审计

18 张租户表全部 ENABLE/FORCE RLS，以事务局部 app.tenant_id 设置租户；无上下文读不到租户数据，跨租户写入被拒绝。所有租户引用使用 tenant_id 复合外键。tenants、users、permissions 和 login_attempts 是受限全局表，HTTP 不提供任意枚举全局用户或租户的接口。

运行身份必须为非 owner、非超级用户、无 BYPASSRLS/CREATEROLE/CREATEDB，且不能通过成员角色取得这些权限或表/schema 所有权。启动与 ready 会检查角色、迁移版本和全部租户表的 FORCE RLS 标志；失败则身份业务返回 503，live 仍可用。配置管理角色不能直接当 API 运行账号。

Database 显式传递事务/主体上下文，目前使用 NullPool，避免 Windows 开发和不同事件循环共享连接；已经验证同一物理连接在事务结束后不残留租户上下文。生产连接池容量与压测属于 P6，不能把当前实现描述为已经调优。

组织/角色/ACL 写入在租户行锁下校验 If-Match，与 epoch 更新及成功审计一起提交；失败回滚。鉴权拒绝在原事务回滚后追加独立审计；身份失败提交限流及审计，不因返回 401 而回滚计数。无法落审计时不返回业务成功。日志只使用已验证主体标识，不信任客户端 tenant/actor 头。

设计细化：P2 将 audit_events 放在专用应用 schema 内，通过独立 INSERT/SELECT 授权和不可 UPDATE/DELETE 触发器保护；尚未拆独立审计 schema、不可变对象归档或 DBA 防篡改体系。ABAC 首期固化在版本 JSONB 中，并由 Pydantic 严格验证、数据库结构约束和查询谓词共同约束；没有开放任意表达式执行或通用动态策略引擎，命名策略目录及多版本策略绑定后续扩展。以上边界不放宽实际租户和文档门禁。

## 正式数据库初始化

本轮没有创建正式项目库或更改根目录 .env。本轮探测时配置中的项目库尚不存在；开发服务器为 PostgreSQL 16，拒绝 TLS 升级。真实测试显式选择 postgres 维护库和非 TLS 连接，仅创建本次随机测试 schema/角色，随后清理。正式库需要由数据库管理员创建；生产默认 POSTGRES_SSL=require，不自动降级 TLS。

先准备两个配置文件（均保留 .env.* 忽略规则，切勿提交）：

- .env.migration：可创建目标 schema/表/角色的受控凭据，POSTGRES_DB 为已创建的项目库；JWT_SECRET 仍需有效，重复键不可歧义。
- .env.runtime：POSTGRES_USER/PASSWORD 为下方创建的运行角色，DATABASE_ENABLED=true，POSTGRES_SCHEMA 与迁移一致，JWT_SECRET 与身份服务一致。不要向运行容器注入迁移密码。

项目根目录执行：

```powershell
.\.venv\Scripts\python.exe -m app.manage --env-file .env.migration migrate
# 用密码管理器/环境注入设置 JWM_RUNTIME_PASSWORD（至少 32 字符），不要放在命令行参数。
.\.venv\Scripts\python.exe -m app.manage --env-file .env.migration provision-runtime --role jwm_app
# 用独立环境变量 JWM_BOOTSTRAP_PASSWORD 注入初始管理员密码（至少 12 字符）。
.\.venv\Scripts\python.exe -m app.manage --env-file .env.migration bootstrap-tenant --code group_a --name GroupA --region cn --login admin_a
.\.venv\Scripts\python.exe -m app --env-file .env.runtime --check-config
.\.venv\Scripts\python.exe -m app --env-file .env.runtime
```

离线初始化不会覆盖已存在的全局账号密码。一个账号加入另一个集团可用离线 link-member --tenant-id UUID --user-id UUID --region cn；该操作不复制角色。账号之后使用原密码和目标 tenant_id 登录，分别获取会话。不开放公开注册或租户管理员重置其他租户共享账号密码的接口。

内置 tenant-admin 具备管理及文档动作的 RBAC 资格，但无自动知识库 ACL，因而没有隐式正文读取权；需要显式授权。employee、kb-admin、auditor 是可绑定的独立内置角色。创建普通成员后需显式绑定角色，知识库也需显式授予读取门禁。

## API 使用

开发模式 /docs 查看完整 OpenAPI。所有业务接口前缀 /api/v1。

1. POST /auth/login：tenant_id、login_name、password。返回 access_token、refresh_token、expires_in。
2. 后续 Authorization: Bearer token；X-Tenant-ID 可省略，若提供必须与已签名 tid 一致。不会因客户端修改该头而切换租户。
3. GET /me 获得当前 revision；组织、成员、角色、绑定、ACL、版本 access 等写操作带 If-Match: revision。409 后重新读取状态，不盲目重放。
4. GET/POST /companies、/departments、/positions，PUT /{id} 编辑；公司/部门 POST /{id}/move；DELETE /{id} 拒绝删除有子节点或被业务引用的记录。成员 PUT /members/{id}；任职 GET/POST /assignments、DELETE /assignments/{id}。
5. GET/POST /roles、PUT/DELETE /roles/{id}、GET/POST /role-bindings、DELETE /role-bindings/{id}。GET /me/permissions 可按公司/部门/知识库询问 RBAC 动作，但不代表已通过文档 ACL。
6. POST /knowledge-bases、POST /knowledge-bases/{id}/grants、DELETE /knowledge-bases/{id}/grants/{grant_id}；PUT /versions/{id}/access 只接受 DRAFT。
7. POST /authorization/check：document_id 和 action，统一返回 allowed，不回显拒绝对象的标题/内部原因。GET /audit/events 为租户级 audit.read 专属。

列表使用 after UUID 游标和 limit（默认 50、最大 200）；下一页将上一页最后一个 id 作为 after。权限变更递增 epoch，不缓存授权，因此现有令牌立即按新规则判定。身份当前需要明确目标 tenant_id，不提供跨租户租户目录；前端租户选择可用离线分配的租户信息，后续再设计安全的租户发现。

## 验证与后续工作

单元/基础 HTTP 测试无需数据库；真实 PG 用例默认跳过，启用方式：

```powershell
$env:JWM_TEST_POSTGRES = '1'
# 仅针对本地开发服务器的显式测试覆盖，不影响应用配置：
$env:JWM_TEST_PG_DATABASE = 'postgres'
$env:JWM_TEST_PG_SSL = 'disable'
.\.venv\Scripts\python.exe -m pytest backend/tests -c backend/pyproject.toml --tb=short
.\.venv\Scripts\ruff.exe check backend
.\.venv\Scripts\ruff.exe format --check backend
```

集成夹具仅从 .env 选择 PG 连接键，不让无关模型配置阻挡独立数据库测试；应用启动仍执行完整配置校验。测试账号需能创建临时 schema 与随机角色。用例覆盖 RLS、复合外键、无上下文/同连接上下文清理、JWT 声明与撤销、刷新重放/并发、真实 LOGIN 运行角色、限流、组织环/CAS、最后管理员、角色与 ACL、密级/区域/任职/有效期、审核冻结和审计事务回滚。仍有 P1 已记录的 Starlette 对 httpx 的测试客户端弃用提示。

OIDC/Keycloak 登录、前端、文档上传审核、异构存储任务、向量检索与答案追溯未在本阶段实现。正式部署需先完成数据库和受限角色配置，不能把本轮隔离测试描述为正式业务库上线。

本阶段最终验证：53 项测试全部通过（含真实 PostgreSQL 集成及 P1 回归，约 28 秒），Ruff 检查和格式检查通过，Alembic head 为 0001_p2。当前 .env 的类型/重复项校验通过；这不代表项目库或远端模型已经就绪。唯一测试提示为上述 TestClient/httpx 弃用提示。

依据：[PostgreSQL RLS](https://www.postgresql.org/docs/16/ddl-rowsecurity.html)、[SQLAlchemy asyncio](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)、[Alembic asyncio](https://alembic.sqlalchemy.org/en/latest/cookbook.html#using-asyncio-with-alembic)、[PyJWT 声明校验](https://pyjwt.readthedocs.io/en/stable/api.html)。
