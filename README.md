# EnterpriseMind V2.0

面向企业制度和 IT 支持的知识库应用。员工可以查询授权资料、核对引用并提交反馈。知识管理员负责校对和发布版本，系统管理员按人和知识库分配权限。系统默认只返回内网资料，启用千问 AI 平台后可基于授权证据生成回答。

[V2 架构与实测](docs/v2.md) · [部署与回滚](docs/release.md) · [V1 验证记录](docs/verification.md) · [千问接入](docs/operations.md) · [OpenAPI](docs/openapi.json) · [持续集成](https://github.com/ituserXY/EnterpriseMind/actions)

![企业知识问答界面](docs/v2-workspace.png)

## 在 Windows 上运行

使用 Python 3.12、Node.js 24 或更新版本、PowerShell 7。在仓库根目录运行。首次安装会下载依赖和经过摘要校验的 BGE 中文编码器和本地交叉编码重排模型。

```powershell
./scripts/start.ps1 -Demo
```

访问 [本地工作台](http://127.0.0.1:8765)。首次随机生成的管理员账号保存在 data/first-login.txt，演示成员在 data/demo-logins.txt。只有空库才使用 -Demo。管理员如由 ADMIN_PASSWORD 初始化，请使用自己的凭据。登录后点击左下角账号可修改密码，随后安全移除初始凭据文件。以后启动只需运行以下命令。

```powershell
.venv/Scripts/python -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8765
```

1. 以员工身份问“普通员工去上海出差，住宿上限是多少”，点击引用核对 V2，再问“那杭州呢”。
2. 以管理员身份进入文档管理，在目标库新建文档，上传 Markdown 或文本 PDF，预览后发布。上传下一个版本，确认旧回答提示依据失效。
3. 在系统管理中创建账号或知识库。新知识库默认没有成员，需要单独分配可读或可管理权限。部门字段用于展示，实际授权按账号执行。
4. 千问密钥只在后端配置。参考 [.env.example](.env.example)，在忽略提交的 .env 中填写 DASHSCOPE_API_KEY 后重启。默认使用北京地域 qwen3.8-flash。仅针对获批的合成资料开启云端策略，选择单个获批库进行验证。版本若勾选“仅限内网”仍只在本地使用。

## 工程组成

| 路径 | 实现 |
| --- | --- |
| backend/app/main.py | FastAPI、Argon2id 登录、CSRF、权限校验、版本切换、SSE、反馈与审计 |
| backend/app/retrieval.py | PDF 与 Markdown 解析、ONNX BGE、分词、向量与关键词排序融合 |
| backend/app/agent.py | LangGraph 流程、千问工具规划、多轮改写、补查和逐项证据复核 |
| backend/app/tools.py、ranking.py | 函数调用参数校验与本地 BGE Reranker 重排 |
| backend/app/provider.py | 千问 AI 平台 Chat Completions、脱敏、调用预算及异常降级 |
| backend/app/worker.py | 数据库任务队列、租约、超时回收、取消及过期结果拦截 |
| frontend/src | Vue 3、TypeScript、知识库问答、文档、反馈、成员授权和审计界面 |
| deploy、compose.yml | PostgreSQL 16、pgvector、Alembic、独立入库服务、Nginx TLS、备份与恢复 |
| tests、evals、scripts | 集成测试、检索回归、并发测试、浏览器验证和发布检查 |

## 开发与验证

```powershell
.venv/Scripts/python -m pip install -r requirements-dev.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m evals.run
.venv/Scripts/python -m evals.load_test
npm.cmd --prefix frontend run build
```

运行集成测试时不要设置生产环境变量。测试默认使用一次性 SQLite 数据库，PostgreSQL 测试必须显式提供相同的 DATABASE_URL 与 TEST_DATABASE_URL，并且只能使用空白测试库。浏览器回归需要已启动的合成演示环境和本机 Edge，执行 scripts/browser_check.py。真实 API 验证会产生费用，详见接入说明。

[最初设计](docs/development-plan.md)、[目标接口](docs/contracts.md)和[验收计划](docs/acceptance.md)记录规划，实际交付以当前代码、OpenAPI 与验证记录为准。正式试点前必须完成目标环境、真实千问和企业资料外发审查。
