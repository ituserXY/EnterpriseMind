# 千问 AI 平台接入与运维

[返回开发方案](development-plan.md) · [官方快速入门](https://platform.qianwenai.com/docs/developer-guides/getting-started/introduction) · [地域与接入地址](https://platform.qianwenai.com/docs/developer-guides/getting-started/regions) · [模型选择](https://platform.qianwenai.com/docs/developer-guides/getting-started/model-selection)

## 接入配置

在千问 AI 平台工作台创建项目专用 API Key，确认该业务空间已开通目标模型。开发和生产使用不同凭据。以北京地域为例，后端通过 HTTPS 调用 OpenAI 兼容 Chat Completions 接口。实际地域、模型权限和计费以平台工作台为准。

| 后端环境变量 | 示例或用途 |
| --- | --- |
| DASHSCOPE_API_KEY | 千问 AI 平台 API Key，按官方示例命名，仅后端读取 |
| QWEN_BASE_URL | https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1 |
| QWEN_MODEL | qwen3.8-flash，作为低成本问答起点。复杂任务可单独评测 qwen3.7-plus |
| QWEN_TIMEOUT_SECONDS | 45，单次请求超时，模型请求预算 102 秒，任务租约 120 秒 |
| MAX_ACTIVE_RUNS / MAX_QUEUE | 2 / 8，按实际限额调整 |
| RERANK_DIR / RERANK_ENABLED | 本地重排模型目录，默认启用，设置 0 可关闭 |
| EMBEDDING_DIR | 部署机上的 BAAI/bge-small-zh-v1.5 模型目录 |

仅后端模型适配器可访问指定平台域名，校验 TLS 和完整目标地址，禁用跨站重定向。开发时参考 [.env.example](../.env.example) 设置进程环境变量。开发模式启动时自动读取 .env。生产由密钥管理服务注入，不通过 VITE_ 变量、浏览器、请求日志或 GitHub 传递。泄露时立即撤销并轮换。

## Windows 冒烟测试

在 PowerShell 7 中运行以下独立测试。先确认账号地域为北京。示例通过隐藏输入读取密钥，只发送虚构文本，真实请求可能产生费用。其他地域应同步更换地址和凭据。

```powershell
$key = Read-Host '千问 AI 平台 API Key' -AsSecureString
try {
    $payload = @{
        model = 'qwen3.8-flash'
        messages = @(@{role='user'; content='模拟资料[1] 上海住宿上限为每人每晚500元。请复述上限并引用编号。'})
        stream = $false
    } | ConvertTo-Json -Depth 6
    $uri = 'https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions'
    $result = Invoke-RestMethod -Method Post -Uri $uri -Authentication Bearer -Token $key -MaximumRedirection 0 -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload)) -TimeoutSec 60
    $result.choices[0].message.content
    $result.usage
} finally {
    $key.Dispose()
    Remove-Variable key
}
```

预期返回非空答案，核对每人每晚 500 元和引用编号。该脚本仅测试接口，未连接业务数据库。实际应用由后端从 DASHSCOPE_API_KEY 读取凭据，Base URL 后只拼一次 /chat/completions。

## 数据与费用控制

- 文档解析、BGE 编码、pgvector 和关键词检索、可选重排留在内网。编码器固定版本并从本地加载，512 维。禁止外发的资料只提供本地原文检索。不得自动切换其他供应商。
- V2 授权云端后由千问规划与复核，检索和重排留在本地。每轮最多 6 次请求，含重试。默认按 UTC 自然日最多 100 次，可通过 DAILY_CALL_LIMIT 设置。按请求记录模型、耗时、状态及 usage，按平台当期计费口径核算。上线前设置应用日预算并对账，预算耗尽时停止新请求。公共 CI 使用模拟响应。
- 缺密钥或 401/403 时停用云端生成并提示管理员核查地域和授权。429 先区分额度耗尽和临时限流，只有临时限流且未输出内容时才按 Retry-After 或退避策略重试一次。超时不盲目重放，避免重复计费。断网或 5xx 时返回授权原文和服务状态。
- 前端事件流在引用校验完成后发送整条结果。取消后不再保存新回答，正在等待平台响应的线程可能保留至超时，已发生的费用仍需核对。原始错误、凭据和完整请求体不写日志。

V2 真实端到端验证请参阅 [V2 测试说明](v2.md)。

## 发布和恢复

1. 在隔离环境用脱敏样本验证镜像、BGE 权重、迁移脚本、千问 API 与断网降级。记录 Git 提交、数据库版本、平台模型名、编码器摘要、提示词版本及索引代次。
2. 发布前冻结写入，备份数据库、原文和当前配置清单。先执行向后兼容的扩展迁移，再启动数据库和编码器、worker、API、网关。检查存活及就绪探针，验证登录、上传、发布、问答、引用、撤权。
3. 按部门小范围开放。监测首个有效回答耗时、总耗时 P95、排队深度、内存、推理失败率、无依据率和索引积压。日志只记请求编号、版本、耗时、数量和错误码。试点告警初值为连续三次探针失败、磁盘使用超过 85% 或出现越权事件。
4. 模型故障时提供已授权原文搜索，明确标记智能回答不可用。数据库或权限服务失效时拒绝访问。发现泄露立即暂停对应入口、保留审计并通知责任人。
5. 发布失败先暂停写入，回退应用镜像、模型配置和索引指针。若存在不兼容迁移，在隔离实例恢复发布前快照并核对新增写入，确认后再切流，不能直接覆盖线上数据库。
6. 每日加密备份数据库与原文到独立存储，保留 30 天，每月做隔离恢复演练。试点建议 RPO 24 小时、RTO 4 小时。恢复后核对文件摘要、权限、版本指针、引用抽样及已删除数据清单，达到要求才恢复服务。保留期和目标须在试点前确认。
