# 稠密向量与 BM25 稀疏向量

Milvus 同一集合存储两个向量字段。稠密向量由当前配置的内部 BGE 模型生成；稀疏向量由 Milvus 原生 BM25 函数从分块原文自动生成，不使用人工关键词权重或数据库模糊匹配冒充 BM25。

| 字段 | 数据与索引 |
| --- | --- |
| `chunk_id` | 分块 UUID 主键 |
| `tenant_id`、`version_id`、`ingestion_run_id` | 租户、版本和入库批次追踪 |
| `vector` | FLOAT_VECTOR；维度取配置/嵌入结果；HNSW / COSINE |
| `text` | 分块原文，VARCHAR 65535 字节；启用 jieba 中文分词和 lowercase |
| `sparse` | SPARSE_FLOAT_VECTOR；由 BM25 函数生成；SPARSE_INVERTED_INDEX / BM25 |

BM25 参数 `k1=1.2`、`b=0.75`，稀疏索引使用 DAAT_MAXSCORE。写入时只提交稠密向量与文本，稀疏权重由 Milvus 管理；查询时 BM25 分支传入原始问题文本，使用同一分词规则。Milvus 原生 BM25 可参考[全文检索说明](https://milvus.io/docs/full-text-search.md)，中文分词参考 [Jieba 配置](https://milvus.io/docs/jieba-tokenizer.md)。

## 查询和权限

1. PostgreSQL 根据 RBAC、ABAC、ACL、租户、审核发布、有效期和当前版本确定允许查询的版本集合。
2. 稠密 COSINE 和稀疏 BM25 两路均使用相同的 `tenant_id + version_id` 过滤条件。
3. Milvus `hybrid_search` 使用 `RRFRanker(k=60)` 融合两路候选，不直接相加量纲不同的分数；参见[混合检索说明](https://milvus.io/docs/multi-vector-search.md)。
4. 返回分块 ID 后，再回 PostgreSQL 校验当前会话、组织与权限变化、文档版本、入库批次和时间。正文仅从通过复核的 PostgreSQL 记录获取，最终答案前继续执行既有权限复核。

单次范围最多 600 个已授权版本，避免拆批后错误比较局部 RRF 分数；超过范围时返回明确降级提示。跨区域策略和问题密级限制沿用现有规则。

稠密模型暂不可用时继续使用 BM25，并返回 `DENSE_SEARCH_UNAVAILABLE` 提示。Milvus 混合检索不可用时才降级到 PostgreSQL 的简单关键词匹配，明确提示 `HYBRID_SEARCH_UNAVAILABLE` 与 `KEYWORD_FALLBACK_NOT_BM25`。正常混合结果不额外叠加简单关键词排名。检索审计流程版本为 `rag-v2-dense-bm25-rrf`。

## 旧集合迁移

旧的纯稠密集合不能直接当作新集合使用；初始化会拒绝缺少 BM25 字段和函数的已有集合，不自动删除或重建。新项目默认集合名为 `jwm_chunks_hybrid_v2`；本地使用隔离名称 `jwm_local_chunks_hybrid_v2`。

迁移步骤：

1. 让已有入库任务完成，暂停上传/提交等写操作和入库 Worker；确认没有待执行、重试或运行中的旧配置任务。
2. 配置文件仍指向源集合，使用受限运行时数据库角色执行回填，逐一列出全部租户 UUID：

   ```powershell
   .\.venv\Scripts\python.exe backend/tools/backfill_hybrid.py --env-file .env.local --target-collection jwm_local_chunks_hybrid_v2 --tenant-id <UUID>
   ```

   多个租户重复传入 `--tenant-id`。工具按租户、当前入库批次与 READY 状态分页读取分块，验证源向量的租户/版本/批次，复用已有稠密向量，并写入文本以生成 BM25 稀疏向量。检查来源/目标嵌入配置一致性，幂等 upsert，读回确认后记录迁移审计并关联目标集合配置 ID。不删除源集合、不自动修改 `.env`。
3. 全部租户回填成功后，验证稠密、BM25、混合查询与跨租户拒绝；再更新 `MILVUS_COLLECTION` 并重启 API 和 Worker，恢复写入。
4. 未完成回填时保持旧发布版本及旧配置。需要回滚时一起回滚应用版本和集合配置；新混合检索代码不支持直接读取旧纯稠密集合。切换后的新上传数据须单独处理，旧集合不是实时镜像，不可直接回退而丢失新索引。

归档分块可随原始数据保留用于追踪，但可检索范围始终由 PostgreSQL 最新授权结果决定。新集合包含分块原文，应沿用私网访问、服务账号权限和存储保护措施。

## 本地验证

已有 34 个 READY 分块已回填，旧集合保留；真实 Milvus 验证了混合查询、BM25 单路和跨租户排除，普通员工真实问答返回无降级结果。单元测试验证两路过滤一致、BM25 schema、RRF、稀疏单路降级和旧集合拒绝，入库回归要求向 Milvus 提交原文而不手工提交稀疏权重。

完整后端回归 129 项通过；补充稠密不可用降级和提示后，相关 14 项再次通过。前端 7 项测试、TypeScript/Vite 构建、Ruff 检查通过。迁移已重复执行验证幂等、源/目标配置检查和目标审计关联；运维接口显示 5/5 核心服务可用并标注 BM25 集合。
