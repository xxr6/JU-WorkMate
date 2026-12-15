# 企业 RAG 知识库

当前阶段：设计基线 v0.1（2026-12-15），尚未实现业务代码、创建数据库或连接远端服务。

按软件工程顺序阅读：

1. [需求、范围与技术选型](docs/01-requirements-architecture.md)
2. [数据库和存储设计](docs/02-data-design.md)
3. [权限、业务与检索流程](docs/03-business-security.md)
4. [实现、接口与验收计划](docs/04-implementation-plan.md)

本地 `.env` 不提交 Git；只检查过配置项名称，没有在文档中复制配置值。当前工作区未发现 `.venv/Scripts/python.exe`，实施阶段需要准备 Python 3.12 虚拟环境。

本方案以一个集团作为一个租户；集团内公司与部门通过组织范围隔离。跨租户知识共享不在首期范围。未明确事项及暂定规则见需求文档。
