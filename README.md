# EnterpriseMind

企业内网知识库问答系统。员工可以查询制度并核对原文，知识管理员负责校对、发布和撤回资料。项目计划使用本地 BGE 与 pgvector 检索资料，由 FastAPI 后端使用千问 AI 平台 API Key 调用 qwen3.8-flash。只有允许外发且通过脱敏检查的问题与必要证据会送往云端。

**当前状态**　开发方案已编写，应用代码、千问 API 联调和性能验收尚未完成。

## 开发文档

| 阅读顺序 | 内容 |
| --- | --- |
| 1. [企业应用开发方案](docs/development-plan.md) | 产品范围、架构图、入库与发布、检索和 Agent |
| 2. [接口与数据设计](docs/contracts.md) | 数据表、权限、HTTP 契约、事件流、幂等和失败处理 |
| 3. [千问 API 接入与运维](docs/operations.md) | 平台密钥、地域配置、本地 BGE、调用预算、故障降级和恢复 |
| 4. [验收与迭代计划](docs/acceptance.md) | 里程碑、GitHub 工作流、回归脚本与评测口径 |

先按[接入指南](docs/operations.md)用合成问题测试千问 API。参考 [.env.example](.env.example) 设置后端环境变量，切勿把真实 Key 写入模板或前端。仓库仅保存代码、设计和脱敏样例。禁止提交真实企业资料、密钥、模型权重、数据库文件和对话日志。
