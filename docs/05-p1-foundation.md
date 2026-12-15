# P1 基础工程运行手册

## 交付边界

Python 3.12、根目录 .venv、可安装的 backend 包与 uv.lock、类型化配置、JSON 本地日志、trace_id、统一错误、健康接口及隔离测试。组织/授权/数据库/任务/模型模块仅建立包边界，不声称已实现。

P1 不连接或修改 PostgreSQL、Redis、Milvus、MinIO 和模型服务。开发环境 ready 仅指 bootstrap 完成，返回 dependencies=not_checked；生产/staging 的 ready 固定 503，待后续实现真实依赖探测后才能用作上线就绪信号。live 仅检查进程可响应。

## 安装与运行（项目根目录 PowerShell）

需要 Python 3.12 和 uv。首次创建环境：

```powershell
uv venv --python 3.12 .venv
$env:UV_PROJECT_ENVIRONMENT = (Join-Path $PWD '.venv')
uv sync --project backend --frozen
```

必须设置 UV_PROJECT_ENVIRONMENT，否则 uv 会在 backend 下另建环境。uv.lock 应提交，.venv 不提交。uv sync 默认包含 dev 测试依赖；生产可加 --no-dev。

已有 .env 时保留现有文件；新机器从 .env.example 复制，并用独立随机值填写 JWT_SECRET（至少 32 字符，不使用示例或复用服务密码）。启动：

```powershell
.\.venv\Scripts\python.exe -m app
```

可先运行 `.\.venv\Scripts\python.exe -m app --check-config`，只校验配置，不输出配置值、不连接服务。
可用 `--env-file 路径` 显式选择配置文件，用于独立环境或启动验证。

默认监听 127.0.0.1:8000。可传 --host 和 --port；对外服务应经 TLS 反向代理。开发 API 文档位于 /docs，生产/staging 禁用。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health/live
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health/ready
```

## 配置约定

配置优先级：显式测试注入 > 进程环境 > 根目录 .env > 非敏感默认值。.env 路径基于源码位置，不依赖启动目录；不修改进程环境。字段名不区分大小写。兼容现有 APP_ENV=dev/prod 等写法。JWT_SECRET 必填，无内置密钥。现有基础设施字段为可选配置，真正启用适配器时再增加其必填组合校验。

重复键相同值允许（兼容当前配置），不同值拒绝；语法错误报告行号。无效类型/缺失配置仅报告字段名，不输出输入值、配置快照或 Pydantic 错误原文。未知键忽略，以兼容后续服务配置，已知字段仍严格验证。日志目录相对根目录解析。

EXTERNAL_PROCESSING_ENABLED 默认 false，只是后续网关总开关，不能替代租户/文档出站策略。现阶段无模型调用。尚未落实的 TLS、bucket、模型维度等配置不得被解释为服务可用。

## 日志和异常

路径 logs/jwm-api/jwm-api-{pid}.jsonl；UTF-8，每行 JSON，UTC 时间。默认单文件 10 MiB、每进程最多 14 个轮转文件；LOG_MAX_BYTES、LOG_BACKUP_COUNT 可调，后者是文件数量而非天数。每进程独立文件避免 Windows 多进程轮转争用；过往进程遗留日志需运维按保存期清理。

日志字段包括 timestamp、level、service、environment、logger、trace_id/request_id、event、fields；异常含 error_type 和只包含文件/行号/函数的 stacktrace，不含异常消息、源码或局部变量。生成的 trace_id 返回 X-Trace-ID，用于关联响应与日志。tenant_id/actor_id/job_id 后续在完成身份验证后加入，不能直接信任请求头。

应用使用 logging.getLogger('jwm.模块')，消息应是固定事件名，动态字段通过 extra={'fields': {...}} 传入。递归过滤密码、token、连接串、正文和 prompt 等字段，并替换已加载 SecretStr 的原值；脱敏并不能推断任意自由文本是否敏感，禁止把原文放进 message 或任意普通字段。SDK/第三方日志未接入应用日志，不主动开启其请求体 debug。CLI 禁用 Uvicorn 原始 URL access log，使用应用的路由模板访问日志。

请求日志不记录请求体、请求头、query string 和未匹配路径。返回错误统一 code/message/trace_id，422 不回显无效输入。生产业务审计仍需 P2/P3 的持久化方案，不能用本地日志替代。

## 验证命令

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -c backend/pyproject.toml
.\.venv\Scripts\ruff.exe check backend
.\.venv\Scripts\ruff.exe format --check backend
```

测试使用临时目录与假密钥，禁用 dotenv，并清理测试进程里的配置环境变量。覆盖优先级、重复键、配置错误脱敏、日志递归脱敏/异常帧/轮转、请求关联、健康接口和生产 fail-closed readiness。不加载真实企业数据，不使用 SQLite 模拟 PG 安全语义。

配置实现依据 [Pydantic Settings](https://docs.pydantic.dev/latest/concepts/pydantic_settings/)，生命周期使用 [FastAPI lifespan](https://fastapi.tiangolo.com/advanced/events/)。

## 本次验证记录

- Python 3.12.14；锁定并安装 27 个依赖包。
- 11 项测试通过；Ruff 静态检查与格式检查通过。当前 Starlette TestClient 对 httpx 发出迁移弃用提示，不影响现有测试；后续升级测试客户端时处理。
- 使用 .env.example 和进程内临时假密钥，真实启动 Uvicorn，通过 HTTP 验证 live=alive、ready=ready、dependencies=not_checked；验证结束后停止进程。
- 实际 `.env` 校验发现 DASHSCOPE_WORKSPACE_ID 存在不同值的重复项，启动会拒绝；未擅自删除或选择任何值。请核对并仅保留目标工作空间配置，再用 --check-config 复验。该错误可能遮蔽其他字段校验，不能声称实际配置已全部有效。
- 首次测试的系统临时目录访问被沙箱限制，在获得执行权限后重跑通过；未改变测试断言。
