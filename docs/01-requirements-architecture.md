# 01 需求、范围与技术选型

## 1. 设计基线

项目是面向跨国集团的企业 RAG 知识库。首期采用模块化单体，API 与异步 Worker 独立进程部署，共用领域模型；不提前拆微服务。本文为实施依据，不表示任何服务已验证可用。现有服务版本、容量、备份情况均待实施阶段只读核验。

| 编号 | 需求 | 设计落点 | 验收重点 |
|---|---|---|---|
| R01 | Python 3.12 | FastAPI 后端、独立 Worker | 使用项目 .venv 运行 |
| R02 | 多租户、集团公司组织 | 租户、公司树、部门树、任职关系 | 跨租户 ID 猜测无法读写 |
| R03 | RBAC + ABAC + ACL | 统一授权服务、租户 RLS | API、下载、检索一致 |
| R04 | 文档密级与访问范围 | 独立字段、显式主体授权 | 高层职位没有隐式全局读权 |
| R05 | 生效/到期 | UTC 半开区间、查询时判断 | 到期后无需等待清理任务即可屏蔽 |
| R06 | 版本 | 不可变版本、原子发布指针 | 默认仅当前发布版本可检索 |
| R07 | 审计追溯 | 审计事件、召回轨迹、模型调用记录 | 答案可追溯到版本和切片 |
| R08 | 本地日志 | JSON 日志、轮转、脱敏、trace_id | 能定位 API 和 Worker 异常 |
| R09 | 上传审核 | 审核与索引状态分离 | 未审核、未就绪不能发布 |
| R10 | Word/Markdown | DOCX、MD；DOC 转换适配器 | 解析安全、结构和来源定位 |
| R11 | Vite + Vue | Vue 3 + TypeScript | 组织、审核、知识库、问答管理 |
| R12 | 现有基础设施 | PG / Milvus / MinIO / Redis | PG 为权威库，异构存储可恢复 |

## 2. 首期范围与假设

- 一个租户对应一个集团，一个集团包含多级公司和部门；用户可加入多个租户，每次请求仅使用一个经过服务端验证的租户上下文。公司独立成租户是另一部署模式，集团间共享需单独设计，不能靠取消 tenant 过滤实现。
- “公开”暂定为租户内所有已登录成员可读，不提供匿名互联网访问。
- “高层部门可访问”用指定部门/岗位/角色集合表达；不根据组织树高度自动推断高层。
- 用户身份与任职分离，一人可在多公司、多部门任职。岗位不是角色；岗位可作为属性或 ACL 主体。
- 密级用 PUBLIC / INTERNAL / CONFIDENTIAL / RESTRICTED 四级内部业务枚举；公开范围与密级不可矛盾。此枚举不是任何国家法定涉密分级映射。
- 首期支持 DOCX、UTF-8 Markdown。传统二进制 DOC 纳入需求，但需隔离部署 LibreOffice 转换后才可启用；不得把“不支持 DOC”静默当作支持 Word。
- 不做跨租户共享、外网匿名发布、扫描件 OCR、复杂代理工具执行；图片文字与嵌入附件首期不检索，上传界面明确提示。

## 3. 技术选择

| 层 | 选择 | 理由与边界 |
|---|---|---|
| 前端 | Vite + Vue 3 + TypeScript、Vue Router、Pinia | 遵守指定框架；首期原生 CSS 和 Vue 组件，不增加 UI 框架 |
| HTTP | FastAPI、Uvicorn、Pydantic v2、pydantic-settings | 类型化接口、OpenAPI、SSE |
| 数据访问 | SQLAlchemy 2.x async + asyncpg、Alembic | 事务、显式迁移；每个并发任务独立 Session |
| 业务元数据 | 现有 PostgreSQL | 身份组织、权限、版本、审核、审计、任务权威来源 |
| 向量 | 现有 Milvus + pymilvus | 仅保存向量和最少过滤元数据；不作为授权权威 |
| 原文件与解析产物 | 现有 MinIO，私有桶 | 版本化对象路径、摘要校验、通过后端授权下载 |
| 任务与缓存 | Celery + Redis | 异步解析/索引、重试；PG outbox 保证任务可恢复 |
| RAG | 自建确定性流水线 + LangChain 文本切分/模型适配 | 业务授权不交给链或 Agent；不引入 LangGraph 复杂状态图 |
| 文档解析 | python-docx、markdown-it-py | 标题、段落、表格、行号/段落定位；隔离资源限制 |
| 模型 | DeepSeek、阿里云 rerank、内网 embedding | 经统一 Provider Gateway，配置与业务解耦 |
| 身份 | 本地账号 + 短期 JWT；预留 Keycloak OIDC | 配置中存在 Keycloak，但不假设部署可用 |
| 日志 | Python logging + JSON 格式、集中队列写入 | Windows 开发可用；多进程不同时轮转同一文件 |
| 验证 | pytest、httpx、真实依赖集成测试；前端 Vitest/Playwright | 重点验证隔离、竞态、到期和恢复 |

不把最新版本号写死为可用事实。编码阶段核实服务器版本，解析 Python 3.12 依赖约束，提交锁文件；前端提交 package-lock.json。Milvus 客户端必须与实际服务端兼容，不能依据最新文档直接部署特性。

## 4. 组件关系

```mermaid
flowchart LR
  UI[Vue 前端] --> API[FastAPI API]
  API --> AUTH[统一授权服务]
  AUTH --> PG[(PostgreSQL)]
  API --> PG
  API --> OBJ[(MinIO)]
  PG --> OUT[Outbox 派发器]
  OUT --> Q[(Redis 队列)]
  Q --> W[Celery Worker]
  W --> PG
  W --> OBJ
  W --> V[(Milvus)]
  API --> RAG[授权检索流水线]
  RAG --> V
  RAG --> AUTH
  RAG --> G[模型网关]
  W --> G
  G --> E[内网 Embedding]
  G --> C[DeepSeek / 阿里 Rerank]
```

## 5. 配置契约与外部边界

现有 `.env` 键包含 POSTGRES_*、REDIS_*、MINIO_*、MILVUS_*、EMBEDDING_*、DEEPSEEK_*、DASHSCOPE_*、JWT_SECRET，以及 KEYCLOAK_*、LANGFUSE_*、OTEL_ENDPOINT、PROMETHEUS_URL、GRAFANA_URL、LOKI_URL、TEMPO_URL、UPTIME_KUMA_URL。仅确认键存在，不代表值正确或服务可达。

待补配置：DeepSeek 实际模型 ID、rerank 模型 ID、embedding 接口协议/维度/归一化、MinIO TLS 与桶、PG SSL、Redis TLS/DB 分配、JWT issuer/audience/算法、上传限制、数据区域及模型出站策略。DASHSCOPE 多个 base URL 只按所选接口读取一个，不静默拼接；重复键启动时提示键名并拒绝歧义，不输出值。

集团、公司和文档的区域/允许提供方策略取交集。对外部模型发送查询、切片和历史消息前必须满足租户数据出站策略；未配置时禁止向外部模型发送正文，提供授权检索结果即可。禁止策略不能在 rerank 故障后被备用提供方绕过。内网 embedding 也需验证区域可达和允许处理的密级。

跨国部署预留区域数据平面：PG、Milvus、MinIO、Redis、日志和备份均按区域路由；首期只实现单区域部署，不能宣称已经满足全球驻留。具体国家、跨境审批和保存年限待业务确定。

## 6. 待核实项与变更影响

| 事项 | 暂定值/处理 | 影响 |
|---|---|---|
| 用户/文档规模、并发 | 容量待测，先不承诺性能 SLA | 连接池、分区、索引、部署副本 |
| 租户边界 | 集团为租户 | 若公司也须硬隔离需调整组织/共享设计 |
| 高层定义 | 指定部门/岗位集合 | ACL 配置与审核职责 |
| 旧 DOC 文件比例 | 转换适配器后续启用 | 隔离转换服务与系统依赖 |
| 到期新版本后的回退 | 不自动回退 | 恢复旧版需重新生成版本并审核发布 |
| 审计/日志保存年限 | 环境可配置，上线前定值 | 归档、容量和删除流程 |
| 身份系统 | 本地账号起步，OIDC 可选 | 已有 SSO 时优先接入 |

## 7. 官方依据

- [PostgreSQL RLS](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)：行级隔离及 owner/BYPASSRLS 例外，支持本文的隔离设计。
- [Milvus 多租户](https://milvus.io/docs/multi_tenancy.md)、[Partition Key](https://milvus.io/docs/use-partition-key.md)：分区键是检索组织手段，不能替代业务鉴权。
- [SQLAlchemy 异步会话](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html)：并发任务使用独立 Session。
- [LangChain 发布策略](https://github.com/langchain-ai/docs/blob/main/src/oss/release-policy.mdx)：实施时核实兼容约束并锁定依赖。
- [DeepSeek Chat API](https://api-docs.deepseek.com/api/create-chat-completion/)、[阿里云重排 API](https://help.aliyun.com/zh/model-studio/text-rerank-api)：模型适配以选定接口和实际模型为准。
