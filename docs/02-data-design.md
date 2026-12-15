# 02 数据库和数据存储底层设计

## 1. 建模规范

以下为可用于后续 Alembic 迁移的逻辑关系模型，尚未执行 DDL。主键 UUID；业务表包含 tenant_id、created_at、updated_at，时间使用 timestamptz，入库 UTC、前端按用户时区显示。租户表和全局身份表例外。非敏感扩展字段允许 JSONB，核心权限、引用和状态不得只存在 JSONB。

所有租户表除 id 主键外添加 UNIQUE(tenant_id,id)，跨表引用使用复合外键 (tenant_id, xxx_id)，防止把本租户记录关联到别的租户。业务唯一键均带 tenant_id。迁移逐表维护约束、索引和 RLS 清单。

## 2. 身份与组织表

| 表 | 主要字段/约束 |
|---|---|
| tenants | id, code UNIQUE, name, status, region, policy_epoch bigint, settings jsonb |
| users（全局） | id, login_name UNIQUE, password_hash nullable, status；不存租户角色 |
| external_identities（全局） | user_id, issuer, subject；UNIQUE(issuer,subject) |
| tenant_members | id, user_id, status, clearance_level；UNIQUE(tenant_id,user_id) |
| companies | id, parent_id nullable, code, name, country_code, data_region；UNIQUE(tenant_id,code) |
| company_closure | ancestor_id, descendant_id, depth；联合主键含 tenant_id，包含自身 depth=0 |
| departments | id, company_id, parent_id nullable, code, name；UNIQUE(tenant_id,company_id,code) |
| department_closure | ancestor_id, descendant_id, depth；部门祖先必须在同一公司 |
| positions | id, company_id, code, name；岗位定义，不直接表示权限 |
| assignments | id, member_id, company_id, department_id, position_id nullable, is_primary, starts_at, ends_at |
| roles | id, code, name, system_managed；租户内唯一 code |
| permissions | id, code UNIQUE（全局动作字典），例如 document.read、document.approve |
| role_permissions | role_id, permission_id；复合主键带 tenant_id |
| role_bindings | id, member_id, role_id, scope_type, company_id?, department_id?, kb_id?, include_descendants |

组织变更使用事务维护闭包表，禁止环和跨租户/跨公司部门挂载；公司闭包可跨集团内公司。assignment 到期后立即不参与 ABAC。主岗不代替全部有效任职。用户停用/租户停用与成员停用分别生效。

## 3. 授权与知识表

| 表 | 主要字段/约束 |
|---|---|
| knowledge_bases | id, company_id, owner_member_id, name, status, classification_floor, region |
| kb_grants | id, kb_id, effect, action, member_id?/department_id?/role_id?/position_id?/company_id?, include_descendants；恰有一个主体 |
| documents | id, kb_id, owner_member_id, owning_company_id, owning_department_id, title, current_version_id nullable, policy_revision bigint, deleted_at nullable |
| document_versions | id, document_id, version_no int, source_object_id, content_sha256, review_status, index_status, classification, visibility, effective_from?, effective_until?, external_processing_policy, immutable_at? |
| version_grants | id, version_id, effect ALLOW/DENY, action, member_id?/department_id?/role_id?/position_id?/company_id?, include_descendants；恰有一个主体 |
| access_policies | id, code, revision, validated_rule jsonb, status；限定 DSL，禁止可执行 Python/SQL |
| version_policy_bindings | version_id, policy_id, pinned_revision；审核内容包括权限快照 |
| storage_objects | id, bucket, object_key, object_version_id?, sha256, byte_size, mime_type, region, encryption_key_ref?, state |
| ingestion_runs | id, version_id, generation, parser_version, chunker_config jsonb, embedding_profile_id, state, error_code?, lease_until?, started_at, finished_at |
| embedding_profiles | id, model_id, model_revision, dimension, metric, normalization, collection_name, status |
| chunks | id, version_id, ingestion_run_id, ordinal, text_object_id?, text_body?, text_sha256, token_count, locator jsonb, heading_path, embedding_state |

chunks 正文首期存 PG text（便于授权后的全文候选和取文）；大文档可迁移至 MinIO，PG 保留定位与摘要。locator 保存 DOCX 段落/表格/单元格或 Markdown 行范围，不承诺 DOCX 固定页码。切片元数据索引 (tenant_id,version_id,ingestion_run_id,ordinal)，UNIQUE(tenant_id,ingestion_run_id,ordinal)。

版本约束：UNIQUE(tenant_id,document_id,version_no)；effective_until IS NULL OR effective_from IS NULL OR effective_until > effective_from。documents 的 current_version 使用 (tenant_id,id,current_version_id) 指向版本的 (tenant_id,document_id,id)，保证当前指针属于本篇文档。versions 反向引用 document，迁移使用可延迟约束解决环依赖。

审核提交后内容、原文件摘要、权限、密级和有效期冻结；修改生成新版本。紧急撤权可以在文档级增加 deny/撤回门禁并递增 policy_revision，无需等待审核，但放宽权限必须走新版本审核。版本号是显示顺序；当前版本以发布指针为准，不以 MAX(version_no) 推断。

## 4. 流程、任务和审计表

| 表 | 主要字段/约束 |
|---|---|
| review_requests | id, version_id, submitted_by, status, submitted_at, decided_by?, decided_at?, reason；每版本最多一个待处理请求 |
| review_events | id, review_request_id, actor_id, action, reason, snapshot_hash；追加写 |
| publication_events | id, document_id, from_version_id?, to_version_id?, action, actor_id, occurred_at |
| outbox_events | id, aggregate_id, event_type, payload, idempotency_key, available_at, dispatched_at?, attempts；tenant+key 唯一 |
| jobs | id, outbox_event_id, kind, status, attempts, next_retry_at, lease_until?, error_code?, progress |
| idempotency_records | id, member_id, route, key, request_hash, result_ref, expires_at；tenant+member+route+key 唯一 |
| sessions | id, member_id, refresh_token_hash, expires_at, revoked_at?, token_version；不存明文 refresh token |
| conversations | id, owner_member_id, title, region, status |
| messages | id, conversation_id, role, encrypted_content_ref?, status, query_run_id? |
| query_runs | id, conversation_id?, actor_member_id, trace_id, query_hash, protected_query_ref?, started_at, finished_at?, policy_epoch, outcome, pipeline_revision |
| retrieval_hits | id, query_run_id, chunk_id, version_id, ingestion_run_id, stage, rank, score?, authorization_decision, policy_revision, content_sha256 |
| model_calls | id, query_run_id?/ingestion_run_id?, provider, model, request_id?, config_revision, input_digest, output_digest?, latency_ms, usage jsonb, status |
| answer_citations | id, message_id, chunk_id, version_id, locator_snapshot, text_sha256 |
| audit_events | id, actor_id?, action, resource_type, resource_id?, outcome, reason_code, trace_id, before_digest?, after_digest?, occurred_at, protected_payload_ref? |
| audit_exports | id, period, object_id, manifest_sha256, signature_ref?, state |

审计必须覆盖登录、组织与权限变更、上传、解析、审核、发布、撤回、下载、检索拒绝、召回过滤、模型调用和删除。query_runs 先持久化再处理；未能记录审计时拒绝受保护操作，模型调用失败仍补记结果。候选轨迹仅审计员可见，不能向请求者暴露被过滤文档标题。

首期审计表独立 schema、应用角色仅 INSERT/SELECT，禁止 UPDATE/DELETE；追加写不等于防 DBA 篡改。生产导出签名清单到独立凭据控制的不可变存储（先核实 MinIO Object Lock/保留策略），密钥与运维权限分离。摘要能验证内容一致性；仅有摘要不能完整重放模型答案。需要精确复现时，按权限加密保留输入上下文、提示模板、模型配置和输出快照，仍不保证远端模型确定性。

## 5. PG 租户隔离与索引

每个租户表启用 ENABLE ROW LEVEL SECURITY 和 FORCE ROW LEVEL SECURITY。API/Worker 使用非 owner、无 BYPASSRLS、非超级用户角色。迁移使用独立角色。每个事务通过 set_config('app.tenant_id', validated_id, true) 设置局部上下文，策略为 tenant_id = NULLIF(current_setting('app.tenant_id',true),'')::uuid，同时定义 USING 和 WITH CHECK；上下文为空则拒绝，不使用连接级残留变量。

全局 users 不允许租户管理接口直接枚举；tenant_members 管理走受限仓储。租户隔离 RLS 不替代文档 ABAC；所有元数据、正文、下载和候选查询统一复用授权谓词。多租户后台扫描由专用派发器枚举租户，再逐租户事务处理，不给普通 API 开全局旁路。

关键索引：tenant_members(tenant_id,user_id,status)，assignments(tenant_id,member_id)，documents(tenant_id,kb_id,deleted_at)，versions(tenant_id,document_id,review_status)，grants(tenant_id,version_id,action)，outbox(available_at) WHERE dispatched_at IS NULL，audit(tenant_id,occurred_at DESC)，query_runs(tenant_id,actor_member_id,started_at DESC)。日期索引不使用 now() 部分索引；到期通过查询条件判断。中文关键词首期用受权候选内字符匹配/pg_trgm 可选扩展，不假设 PG 默认分词能提供优质中文 BM25。性能不满足后再评估分词/全文组件。

## 6. Milvus

collection 按 embedding profile / 区域分开；维度和模型变更建立新 collection，禁止混写。共享 collection 字段：chunk_id 主键、tenant_id（partition key，版本支持后启用）、kb_id、document_id、version_id、ingestion_run_id、classification、vector。ID 存规范 UUID 字符串；不存正文，防止未经 PG 二次鉴权取文。

所有查询强制服务端 tenant_id 过滤，并尽可能加知识库、当前版本/允许版本集合；不能让客户端提交任意 Milvus 表达式。partition key 是性能优化，不是独立安全边界。严格物理隔离租户可使用独立数据库/collection/实例，需基于实际租户数及 Milvus 配额选择。

索引初选 HNSW + COSINE（需 embedding 验证），维度由实际 embedding 响应确定并写入 profile，不能猜测 768/1024。候选只返回 ID 和分数，PG 校验版本、运行代次和权限后才能读取正文。可分批加入允许版本过滤；限制表达式规模与总召回预算，候选不足允许少返回，不能放松权限补满。

## 7. MinIO 和 Redis

对象路径：region/tenant_uuid/kb_uuid/document_uuid/version_uuid/{source|parsed|manifest}/random_id.ext。文件名单独存元数据；禁止使用用户文件名直接拼路径。桶私有，服务凭据最小权限；不做跨租户内容去重。原文件不可覆盖，sha256 用于校验与审计。下载经 API 复核后流式代理，首期不直接发长效签名 URL，避免撤权后仍可下载。

Redis key 带环境、区域、tenant_id；权限缓存另带 member_id 与 policy_epoch。Redis 不承担权威权限和审计。初期不缓存答案，避免权限和时间失效漏洞；embedding 缓存也带租户和模型指纹。队列、缓存使用不同实例或明确隔离配置，Redis DB 编号不作为安全隔离；业务正确性不依赖分布式锁，最终用 PG 行锁/唯一约束保障。

## 8. 一致性、备份与删除

PG 事务提交元数据、审计事件和 outbox；派发器至少一次投递，Worker 用 idempotency_key、运行代次、PG 状态 CAS 去重。Milvus 写成功后确认可检索再标记 READY；发布前 PG 验证 READY。重复消费可重复 upsert，同一代次使用稳定 chunk_id；失败或过时代次永不变成当前运行。

撤回/删除先在 PG 阻断读取，再异步删向量和对象。定时 reconciliation 对比 PG manifest 与 Milvus/MinIO，修复缺失索引、清理孤儿；不得反向据向量索引发布文档。过期无需等待后台任务。

PG 做基础备份和 WAL/PITR，MinIO 原文件/解析清单保留版本；Milvus 可从切片和 embedding profile 重建，生产仍考虑快照减少恢复时间。备份清单记录区域、时间点和 profile；恢复期间关闭检索，完成跨存储核对才开放。RPO/RTO 需容量评估与恢复演练后确定。法定留存/冻结优先于物理删除；到期不可检索不等于立即销毁审计证据。
