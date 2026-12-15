# 企业 RAG 知识库

当前版本：0.6.0。已补齐知识库维护、指定部门生效范围、员工角色与任职配置、自动文档版本、归档与删除约束；界面升级为 Element Plus，并提供互联网公司模拟场景。尚未部署生产环境。

按软件工程顺序阅读：

1. [需求、范围与技术选型](docs/01-requirements-architecture.md)
2. [数据库和存储设计](docs/02-data-design.md)
3. [权限、业务与检索流程](docs/03-business-security.md)
4. [实现、接口与验收计划](docs/04-implementation-plan.md)
5. [P1 安装、启动、配置和日志手册](docs/05-p1-foundation.md)
6. [P2 迁移、身份组织与权限运行手册](docs/06-p2-identity-authorization.md)
7. [P3 启动、文档、审核发布与异步入库手册](docs/07-p3-documents-ingestion.md)
8. [P4 受权检索、问答与证据审计](docs/08-p4-retrieval.md)
9. [P5 页面、会话安全与端到端验收](docs/09-p5-console.md)
10. [0.6 业务修复、互联网公司演示与验收](docs/10-business-refinement.md)
11. [系统运维：资源监控、服务状态与管理入口](docs/11-operations-monitoring.md)
12. [稠密向量与 BM25 稀疏向量混合检索及迁移](docs/12-dense-bm25-hybrid.md)

本地入口：[知识库控制台](http://127.0.0.1:5173/) · [API 文档](http://127.0.0.1:8000/docs)。账号信息保存在被 Git 忽略的 `runtime/dev-access.json`；请勿提交或公开该文件。

本地已启用明确标注的互联网公司模拟环境：管理员 `admin / admin123`、运维员工 `test1 / 123456`、审核员 `reviewer1 / 123456`。其他模拟岗位可在登录页选择。这些简化密码只用于 `jwm_local` 演示，正式环境仍要求至少 12 位密码。

本地 `.env` 不提交 Git；配置值不复制到文档。根目录 `.venv` 使用 Python 3.12；依赖通过 `backend/uv.lock` 锁定。

本方案以一个集团作为一个租户；集团内公司与部门通过组织范围隔离。跨租户知识共享不在首期范围。未明确事项及暂定规则见需求文档。
