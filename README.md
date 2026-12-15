# 企业 RAG 知识库

当前阶段：P1 基础工程，已搭建后端基础；尚未创建数据库或连接远端服务。

按软件工程顺序阅读：

1. [需求、范围与技术选型](docs/01-requirements-architecture.md)
2. [数据库和存储设计](docs/02-data-design.md)
3. [权限、业务与检索流程](docs/03-business-security.md)
4. [实现、接口与验收计划](docs/04-implementation-plan.md)
5. [P1 安装、启动、配置和日志手册](docs/05-p1-foundation.md)

本地 `.env` 不提交 Git；配置值不复制到文档。根目录 `.venv` 使用 Python 3.12；依赖通过 `backend/uv.lock` 锁定。

本方案以一个集团作为一个租户；集团内公司与部门通过组织范围隔离。跨租户知识共享不在首期范围。未明确事项及暂定规则见需求文档。
