# 04 实现设计、迭代与验收

## 1. 目标目录（规划，尚未生成代码）

```text
backend/
  pyproject.toml
  alembic/
  app/
    main.py
    core/          # 配置、日志、错误、认证、租户事务
    modules/
      identity/    # 账号、会话、任职
      organization/# 集团、公司、部门、岗位
      authorization/# RBAC/ABAC/ACL、谓词编译、策略版本
      knowledge/   # 知识库、文件、版本、审核、发布
      retrieval/   # 召回、授权二检、排序、引用、问答
      audit/       # 事件、轨迹、证据访问
    infrastructure/# PG/Milvus/MinIO/Redis/模型适配
    workers/       # 解析、索引、定时发布、reconcile
  tests/
frontend/
  src/
    api/ router/ stores/ components/ views/
docs/
deploy/
```

分层：router → application service → domain policy → repository/provider。授权领域只依赖主体/资源/上下文；同时生成 PG 查询约束与逐项判定，两者使用同一规则语义并做一致性测试。禁止业务模块直接以无租户客户端查询 Milvus 或下载 MinIO；资源仓储接口要求显式 RequestContext。

每个请求/任务一个事务上下文；长时间模型调用不占用 PG 事务或行锁。模型调用前后分别短事务校验，返回前对照 policy_epoch、发布指针与有效期。授权变更不能只更新缓存不更新 PG。

## 2. API 草案

统一 /api/v1；时间 RFC3339 带时区，UUID 字符串。列表游标分页；错误 {code,message,trace_id}。租户上下文使用 X-Tenant-ID，JWT 身份与 membership 复核后才可使用。

| 接口 | 行为/约束 |
|---|---|
| POST /auth/login、/auth/refresh、/auth/logout | 短期 access token、轮换 refresh token、撤销检测、限流 |
| GET /me、/me/tenants、/me/permissions | 当前有效身份及范围 |
| /companies、/departments、/positions、/members | 组织 CRUD，树移动有环检测与事务 |
| /roles、/role-bindings、/policies | 授权管理，禁止越权授予自己没有的管理范围 |
| /knowledge-bases | 知识库管理与 ACL |
| POST /knowledge-bases/{id}/documents | multipart 上传；幂等、配额、202 返回处理任务 |
| POST /documents/{id}/versions | 新版本上传，不覆盖既有原文件 |
| GET /documents/{id}、/versions | 按权限显示元数据/历史 |
| POST /versions/{id}/submit | 冻结快照、创建审核 |
| POST /reviews/{id}/approve、/reject | 自审/范围检查、乐观版本控制 |
| POST /versions/{id}/publish | 已批准且索引就绪；CAS 当前指针 |
| POST /documents/{id}/withdraw | 立即 PG 门禁阻断，异步清理 |
| GET /versions/{id}/download | 授权代理原文件，无公开对象路径 |
| GET /jobs/{id} | 仅本租户有权主体可查看 |
| POST /search | 受权切片与引用，不返回过滤候选 |
| POST /chat、GET /conversations/{id} | 缓冲答案、历史重鉴权、禁止任意注入历史消息 |
| GET /citations/{id} | 二次授权定位原文 |
| GET /audit/events、/query-runs/{id} | 独立审计权限，敏感证据另授权 |

创建/提交/审批/发布使用 Idempotency-Key；相同 key 不同请求体返回 409。组织、ACL 和发布使用 revision/If-Match 防止丢失更新。普通用户不能设置 submitted_by、reviewer、tenant_id、READY 或 current_version_id 等服务端字段。

## 3. 前端信息架构

- 登录和租户切换；切换时清空 stores、查询缓存与未完成请求，不能残留旧租户消息。
- 工作台：我的知识库、上传记录、待办审核、处理失败状态。
- 组织管理：公司树、部门树、成员任职、岗位、角色范围绑定。
- 知识库：文档列表、密级/可见范围/有效期筛选、版本历史、引用定位。
- 上传向导：文件 → 元数据/所属部门 → 密级与访问范围 → 时间/版本 → 提交审核。展示完整权限摘要，避免“公开”误解为互联网发布。
- 审核台：冻结版本预览、权限和时间变更对比、审批意见、索引状态。
- 问答：选择可用知识库、进度、最终答案、来源；无依据和无出站权限显示明确状态。
- 审计台：按 trace_id、操作者、事件、时间筛选，敏感正文使用独立授权入口。

日期输入明确用户时区并转 UTC，结束时间是排他边界；不把“日期截止”悄悄转为当天 00:00。前端路由守卫用于体验，权限接口失败不得默认放行。Markdown 预览禁原始 HTML/脚本，外链限制协议并清洗，避免知识内容造成 XSS。

## 4. 分阶段实施和出口条件

| 阶段 | 交付 | 出口条件 |
|---|---|---|
| P0 设计基线 | 本组文档、风险/假设清单 | 租户边界、时效/版本、授权语义一致 |
| P1 基础工程 | Python 3.12 venv、锁文件、配置校验、日志、健康接口、测试骨架 | 配置错误不泄密、干净环境可启动 |
| P2 身份组织与授权 | 迁移、RLS、会话、公司部门岗位、RBAC/ABAC/ACL | 真实 PG 租户与权限矩阵通过 |
| P3 文档工作流 | MinIO、DOCX/MD、版本、审核、任务/outbox、发布 | 未审批不发布、重复消费无副作用 |
| P4 检索问答 | embedding/Milvus、二检、rerank/DeepSeek、引用与审计 | 越权/到期/旧版无正文进入模型 |
| P5 Vue 前端 | 完整业务页面、路由、状态与错误处理 | 关键端到端流程和租户切换通过 |
| P6 上线准备 | 压测、恢复演练、监控告警、部署与回滚手册 | 经实测容量/SLO、备份恢复和凭据权限核验 |

编码时按垂直切片推进：首先跑通“登录 → 上传 → 审核 → 发布 → 受权检索 → 引用 → 审计”，随后扩展组织复杂度。每阶段记录迁移、测试结果与残余限制，不能用静态 mock 宣称基础设施联调完成。

## 5. 测试与验收矩阵

| 类别 | 必须验证 |
|---|---|
| 多租户 | API/PG RLS/Milvus/MinIO/Redis/Worker 全链路隔离，跨租户复合 FK 拒绝；连接池上下文不串租户 |
| 权限 | RBAC 有动作但 ACL 无范围拒绝；ACL ALLOW 不越过 ABAC；DENY 优先；高层岗位不自动读所有文档；管理不等于读 |
| 组织 | 多任职、任职到期、部门迁移、角色范围、下级部门开关、公司树闭环拒绝 |
| 时间 | NULL 永久、开始瞬间可读、结束瞬间不可读；生成期间到期丢弃答案；跨时区/DST 输入正确 |
| 版本 | 草稿不影响旧发布版、未来版本不提前替换、换版后旧向量即使残留也不返回、到期不回退 |
| 审核 | 自审拒绝、审核快照不可修改、驳回不发布、索引 READY 但未批不发布、并发发布 CAS |
| 故障恢复 | PG 提交后 Redis 故障、Worker 中断/重投、Milvus 写入后 PG 回写失败、MinIO 缺对象、过时代次不能发布 |
| 审计 | 答案到 chunk/版本/摘要可追溯，拒绝与失败也记录，应用不能修改证据，审计写失败时受保护操作拒绝 |
| 模型出站 | 被过滤片段、禁止区域正文和历史消息不进入任何外部提供方；mock 断言实际请求内容 |
| 历史 | 撤权/过期后不能通过旧问答正文、引用、下载、缓存读取 |
| 文件安全 | 伪扩展、超限压缩、宏、路径穿越、MD XSS/外链、非法编码、DOC 未启用时明确拒绝 |
| 质量 | 使用租户和权限标签的中文问答金标，测 Recall@k、引用正确率、答案忠实度和拒答质量 |
| 性能 | 分别测 embedding/召回/二检/rerank/生成 p50/p95、大 ACL 候选不足率、数据库连接与队列堆积 |

单元测试使用可控时钟和模型替身；RLS、事务竞态、Milvus 可见性和 MinIO 行为必须真实服务集成验证，不能用 SQLite 替代。首期不接触已有数据库 schema 或上传企业原文，直到按实施阶段建立命名空间和测试数据隔离。

## 6. 部署、回滚与运维

开发环境支持 Windows；生产建议 Linux 容器部署 API、Worker、scheduler、outbox 派发器，Celery Worker 不以原生 Windows 作为生产目标。模型/对象存储客户端复用连接并设置超时；凭据从环境/密钥服务注入，不写入镜像、日志和仓库。

迁移先做兼容增量、再部署应用、最后清理旧字段。embedding 升级用新 profile 双建索引，核对切片计数与召回评测后切换 active profile；旧 profile 保留回滚窗口。禁止把不同维度写到同一 collection。应用回滚不自动执行破坏性 downgrade。

监控：队列时延、outbox 积压、解析失败、索引一致性、模型超时/成本、授权拒绝异常增长、审计落库失败、磁盘使用和备份年龄。现有 Langfuse/OTEL 等配置只预留适配，默认不外发正文和 prompt。

当前尚无真实性能、服务连接、SDK 兼容性或数据库迁移验证结果；这些属于 P1–P6 的明确交付，不能作为本次设计已完成的功能报告。
