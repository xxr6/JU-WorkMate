# 企业 RAG 知识库

当前阶段：P5 Vue 业务控制台，版本 0.5.0。已完成受权检索问答与组织、权限、文档、审核、审计页面；本地 Vue、热重载后端和独立 Worker 已启动，专用开发 schema 中保留演示文档，尚未部署生产环境。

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

本地入口：[知识库控制台](http://127.0.0.1:5173/) · [API 文档](http://127.0.0.1:8000/docs)。账号信息保存在被 Git 忽略的 `runtime/dev-access.json`；请勿提交或公开该文件。

本地 `.env` 不提交 Git；配置值不复制到文档。根目录 `.venv` 使用 Python 3.12；依赖通过 `backend/uv.lock` 锁定。

本方案以一个集团作为一个租户；集团内公司与部门通过组织范围隔离。跨租户知识共享不在首期范围。未明确事项及暂定规则见需求文档。
