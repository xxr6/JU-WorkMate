# P3 文档工作流和异步入库

## 本地查看与启动

- Vue 实时控制台：http://127.0.0.1:5173/，Vite HMR 自动更新页面源码。
- 后端：http://127.0.0.1:8000/docs，`--reload` 自动重载后端源码。
- 开发账号、租户、知识库与部门 ID：`runtime/dev-access.json`，仅本机保存。员工 employee 上传，管理员 admin 审核和发布；禁止自审。
- `.env.local` 是受限开发账号配置；源 `.env` 不改动。开发 schema 为 jwm_local，MinIO 桶为 jwm-local-documents，向量集合为 jwm_local_chunks_v1。

已有环境可在项目根目录运行：

```powershell
.\scripts\start-dev.ps1
```

脚本后台启动服务，写日志与 PID 到 runtime。后端和前端会重载；Worker 源码变更需要重启 Worker，不能误以为旧进程已加载新算法。控制台每 3 秒读取真实状态，计数针对当前返回的文档列表；这只是 P3 验证控制台，完整组织管理和产品前端仍在 P5。

新机器先按 P1 安装根目录 .venv 和锁定依赖、安装前端依赖，再准备配置：

```powershell
.\.venv\Scripts\python.exe backend/tools/dev_setup.py --allow-plaintext
.\.venv\Scripts\python.exe backend/tools/service_probe.py --initialize
.\scripts\start-dev.ps1
```

`--allow-plaintext` 只针对当前开发 PG 不支持 TLS 的情况显式使用；生产保持 TLS。dev_setup 仅在配置的项目库不存在时创建它，初始化专用 schema、受限运行角色、开发租户和演示账号；不会覆盖同名既有角色的密码。初次生成的凭据只写入忽略文件。开发初始化不是生产部署脚本。

## 功能和状态

DOCX/UTF-8 Markdown 上传 → 私有 MinIO 原文件 → 不可变内容版本草稿 → 提交冻结内容/权限/有效期 → 审核与独立 Worker 入库 → 审核通过且索引 READY → 原子切换当前发布版本。

| 状态维度 | 路径 |
|---|---|
| 审核 | DRAFT → SUBMITTED → APPROVED / REJECTED |
| 入库 | PENDING → PARSING → EMBEDDING → INDEXING → READY / FAILED |
| 任务 | PENDING → RUNNING → SUCCEEDED；暂时失败 RETRYING；最终 FAILED / CANCELLED |
| 发布 | 当前发布指针独立存在；未来生效版本可显式安排定时发布 |

草稿只保存原文件，提交后才创建入库任务。审核并不设置 READY；入库完成也不会自动跳过审核或发布。新版本保留原发布版，版本号在文档行锁下递增。禁止通过旧版本替换较新的发布版本，恢复旧内容需新建版本重新审核。

版本有效区间为 UTC 半开区间 [from, until)，NULL 表示无边界。到期立即被授权查询过滤，无需等待清理任务。发布未来版本时传 `schedule_future=true` 会安排到期发布，默认不传则拒绝提前发布。调度执行会重新核对原操作者当前成员状态、角色、范围、密级和发布指针；撤权或指针冲突记为失败，不会绕过权限。Worker 延迟只影响可用性，不允许未生效内容提前读取。

## API

所有接口 `/api/v1`，JWT 与租户上下文沿用 P2。写操作需要 `Idempotency-Key`；相同键、不同请求体返回 409。上传采用 multipart：file + metadata（JSON 字符串），完整示例见 /docs。

| 接口 | 作用 |
|---|---|
| POST /knowledge-bases/{id}/documents | 上传文件和标题、所属公司/部门、密级、范围、有效期，返回 202 草稿 |
| POST /documents/{id}/versions | 所有者上传新版本，metadata 可选；不覆盖原文件 |
| GET /knowledge-bases/{id}/documents | 所有者/授权审核员可见处理状态；普通读者仅见当前已发布版本元数据 |
| GET /documents/{id}/versions | 所有者/授权管理范围查看历史；普通读者不枚举未发布历史 |
| POST /versions/{id}/submit | 冻结快照，创建审核、run、job 和 outbox |
| POST /versions/{id}/approve 或 /reject | 审核员操作；拒绝自审，驳回需说明 |
| POST /versions/{id}/publish | 要求 expected_current_version_id，支持 schedule_future |
| POST /documents/{id}/withdraw | 立即清空发布指针、提高权限 epoch 并留审计 |
| POST /versions/{id}/retry | 失败版本显式创建新入库代次，旧代次不能覆盖新状态 |
| GET /jobs/{id} | 授权的进度、错误代码、重试次数，不暴露任务正文 |
| GET /versions/{id}/download | 授权代理原文件，不提供公开或长效对象 URL |

## 存储、解析和权限

原文件按 region/tenant/kb/document/version/随机 ID 存储，不以文件名拼路径，不跨租户去重。PG storage_objects 先记录预留，再写 MinIO；业务失败留下可追踪孤儿，而不是静默丢失记录。原文件和解析 manifest 保存 SHA-256；读取时验证，失败不能发布。

33 张业务/基础表中 28 张租户表 FORCE RLS，复合外键防止跨租户关联。复用 P2 的角色动作、组织范围、密级、区域、ACL 和 ABAC SQL 谓词；普通上传者的所属组织必须来自有效任职，不能随意伪造其他部门归属。提交后数据库触发器冻结原文引用、内容摘要、文件信息、密级、可见范围、有效期、ABAC 和 ACL；审核与发布事件追加写。

审核预览是显式的 document.preview + document.approve 能力，普通读取仍只读已发布内容。审核预览可以越过普通读者的可见范围以执行审核，但不会越过租户、密级、区域、知识库门禁、ABAC 或显式 DENY。下载在 MinIO I/O 后重验在线会话和权限，防止读取期间撤权继续返回内容。管理员管理能力不自动等于普通正文读权。

上传默认 20 MiB，完整 multipart 另有总大小边界，包含无 Content-Length 的传输。DOCX 校验 ZIP 成员、重复项、路径、压缩比/展开大小、宏、嵌入对象、XML 实体；不下载外链或嵌入附件。解析保留段落/表格、标题路径、源 block/行和切片字符偏移。Markdown 禁止解析器执行 HTML，不获取远端资源。

传统二进制 `.doc` 明确返回 DOC_REQUIRES_CONVERTER，未声称支持该格式；转换服务属于后续可选扩展。扫描图片/OCR、Word 图片文字不在本阶段。首期切片使用可配置字符窗口（1600、重叠 150），不把字符数伪称精确 token 数，后续按向量模型 tokenizer 评测调整。

## 异步流程与恢复

Windows 本地使用独立 Python Worker + PG 持久化队列，不在 HTTP 请求中同步调用模型。生产 Linux 可使用 Celery + Redis；Celery 官方不支持 Windows，所以本地模式不依赖其进程池。两种模式共用同一 PostgreSQL 权威任务、outbox、租约和处理器。

```powershell
# Windows 本地模式
.\.venv\Scripts\python.exe -m app.workers.runner --env-file .env.local
# Linux/容器生产配置（设置 JWM_ENV_FILE 指向运行配置）
python -m app.workers.runner --env-file /run/secrets/app.env --broker celery
celery -A app.workers.celery_entry:app worker -Q jwm-ingestion --loglevel=WARNING
```

Celery 任务只传 tenant/job UUID，使用 JSON，不传原文、不接受 pickle。事务 outbox 至少一次投递；broker 故障不丢事件。Worker 通过 SKIP LOCKED、租约、claim_token 和当前 run_id 防止并发覆盖，稳定切片 UUID 支持重复 upsert；临时错误有限退避重试，格式/完整性/策略错误不盲目重试。租约过期可接管，旧 Worker 的完成写入被 fencing 拒绝。

模型区域和最大密级在出站前校验。提交时固定模型、集合和提供方指纹；全局不可变 embedding_profiles 保护 collection 的模型/维度/区域一致性。内网模型走已配置的 OpenAI-compatible embeddings 接口；Milvus 写后 Strong 读取确认可见，确认前不标记 READY。改模型需新 profile/collection，不把不同模型向量混进同一集合。

SDK 导入隔离了 pymilvus 自动 load_dotenv 的副作用，避免根目录管理凭据覆盖运行配置；gRPC 内网连接禁用外部 HTTP 代理。SDK 原始异常不会把正文/向量或连接凭据写入应用日志，异常栈和安全错误代码仍可查。

孤儿对象检查默认 dry-run，至少保留 24 小时；只有未被任何版本或 manifest 引用的对象才可删除，保留 PG 摘要与审计：

```powershell
.\.venv\Scripts\python.exe -m app.workers.maintenance --env-file .env.local
# 核对后显式执行：追加 --apply
```

历史向量/切片不因换版立即销毁，普通读取通过 PG 当前版本和当前 READY run 门禁排除；生产保留期、不可变归档和定期对账需结合 P6 运维策略。

## 验证记录与范围

已经通过真实开发服务分别验证 Markdown 和 Word 的上传、MinIO、审核、1024 维内网向量化、Milvus 3.0.3 写入/可见性和发布；Word 解析/表格来源定位及工作流也纳入测试。两份演示文件保留在开发知识库供页面查看。外部 DeepSeek/rerank 不在 P3 调用范围。

最终验证：95 项测试全部通过（约 85 秒），Ruff 检查和格式检查通过；前端 TypeScript 检查、生产构建及 Prettier 检查通过，实际浏览器登录和展示验证通过。测试使用真实 PostgreSQL 隔离 schema/受限角色，并用存储/模型替身覆盖故障、并发与权限边界；实际远端链路单独验证，不把替身测试当作远端联调。测试后清理临时 schema/角色。默认仍有 Starlette TestClient/httpx 弃用提示，不影响通过结果。

P4 的问答生成、混合召回、rerank、引用与问答历史尚未实现；P3 的 READY 表示文档索引可供后续检索链路使用。P5 的完整产品前端尚未实现。本地开发实例不是生产上线。

官方依据：[Celery 支持范围](https://docs.celeryq.dev/en/latest/getting-started/introduction.html)、[Redis broker](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)、[MinIO Python API](https://github.com/minio/minio-py/blob/master/docs/API.md)、[python-docx](https://python-docx.readthedocs.io/en/latest/)、[Milvus API](https://milvus.io/api-reference/pymilvus/v2.6.x/MilvusClient/Collections/create_collection.md)。
