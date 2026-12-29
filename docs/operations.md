# 本地模型部署与内网运维

[返回开发方案](development-plan.md) · 本页是部署设计与操作步骤，仓库还没有应用镜像。模型冒烟测试可在安装 Ollama 并取得权重后独立运行。

## 资源与模型选择

| 用途 | 本地配置 | 使用条件 |
| --- | --- | --- |
| 正式问答候选 | Ollama qwen2.5:7b，Q4_K_M，模型文件约 4.7 GB | 单请求起步，记录冷启动、常驻内存、吞吐和中文引用质量 |
| 日常联调 | qwen2.5:1.5b | 低内存环境调接口、错误分支和页面，独立评测，不能替代 7B 验收 |
| 中文检索 | BAAI/bge-small-zh-v1.5，512 维 | 本地 CPU 编码，查询和文档遵循同一模型卡的编码约定 |
| 可选重排 | BAAI/bge-reranker-base | 默认关闭，仅在离线评测有收益且内存足够时加载 |

约 16 GB 内存、无独立显卡加速保证的开发机，优先原生运行 Ollama、API 和前端，仅数据库用容器。模型文件大小不等于运行内存，还需容纳缓存、编码器、数据库和操作系统。试点服务器先以 32 GB 内存、SSD 为候选，是否配 GPU 取决于并发压测。禁止对外承诺未验证的性能。

## Windows 模型冒烟测试

1. 从 [Ollama Windows](https://ollama.com/download/windows) 安装运行时。联网准备阶段只下载经批准的权重与依赖。使用已安装的 Ollama 服务时先退出托盘应用，避免重复监听。
2. 在第一个 PowerShell 窗口启动本地服务。变量只作用于当前进程，作为长期服务部署时写入服务配置并重启。

```powershell
$env:OLLAMA_HOST = '127.0.0.1:11434'
$env:OLLAMA_NO_CLOUD = '1'
$env:OLLAMA_NUM_PARALLEL = '1'
ollama serve
```

3. 在第二个窗口拉取模型并检查版本。调试模型按需下载。

```powershell
ollama pull qwen2.5:7b
ollama show qwen2.5:7b
ollama list
# ollama pull qwen2.5:1.5b
```

4. 在同一窗口运行本地请求。示例只检验调用链和中文响应，没有接入数据库。

```powershell
$payload = @{
  model = 'qwen2.5:7b'
  messages = @(
    @{role='system'; content='只按给定资料作答，保留金额和单位。'}
    @{role='user'; content='资料[1] 上海住宿上限为每人每晚500元。请回答上限并引用编号。'}
  )
  stream = $false
  options = @{num_ctx=4096; num_predict=256; temperature=0.1}
} | ConvertTo-Json -Depth 6
$result = Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:11434/api/chat' -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes($payload))
$result.message.content
$result | Select-Object load_duration,prompt_eval_count,eval_count,eval_duration
ollama ps
```

期望回答保留“500 元/人/晚”和 [1]，实际输出需人工核验。另用资料中没有的城市验证拒答。用 ollama ps 查看实际 CPU 或 GPU 分配。若出现频繁换页，先暂停重排和入库，减小上下文，再显式切换调试模型并记录。不得静默回退到云端。

## 离线交付与配置

- 在联网准备机下载固定修订的 BGE 权重、分词器、模型许可、Python 依赖包和容器镜像。用版本清单记录来源、修订、摘要和审批人。按组织许可流程把离线包导入内网，复核摘要后再启动。模型和数据均置于仓库之外。
- 编码器从绝对路径加载，使用 local_files_only=True、trust_remote_code=False 和 HF_HUB_OFFLINE=1。语料编码批次从 8 开始，开发机上查询和入库共享一个本地编码进程，避免多份权重常驻。
- 生产只允许浏览器经 HTTPS 网关访问应用。API 和 Ollama 同机原生部署时走回环地址。容器部署时将推理服务放入私有网络，用服务名寻址，不公开映射 11434 或数据库端口。容器内的 127.0.0.1 仅指向当前容器。
- 推理、编码、重排、解析、日志与评测全部在内网完成。禁用外部遥测、在线字体及远程错误上报。运行环境按白名单限制出站，使用断网问答与出站日志联合验证。GitHub 仅托管代码、文档和合成样本。

| 拟定应用变量 | 开发默认值 | 含义 |
| --- | --- | --- |
| LLM_BASE_URL | http://127.0.0.1:11434 | 本地推理服务根地址 |
| LLM_MODEL | qwen2.5:7b | 发布清单另记完整模型摘要 |
| EMBEDDING_DIR | D:/EnterpriseMindData/models/bge-small-zh-v1.5 | 本地已校验模型目录 |
| LLM_CONTEXT / MAX_OUTPUT | 4096 / 512 | 预留指令 512、历史与问题 768、证据 2048、输出 512、余量 256 |
| MAX_ACTIVE_RUNS / MAX_QUEUE | 1 / 5 | 满队列返回 429 与重试提示 |
| RUN_TIMEOUT_SECONDS | 120 | 超时终止，释放执行槽并记录阶段 |
| DATABASE_URL / SESSION_SECRET | 无默认值 | 运行时密钥注入，缺失则拒绝启动 |

按生成模型的实际 token 重新计数，超过预算时先删低相关片段，再压缩历史。保留当前问题、引用标识和系统规则。历史太长时要求用户缩小范围。BGE 分块 token 与千问推理 token 分别计算。

## 发布和恢复

1. 在隔离环境用脱敏样本验证镜像、权重、迁移脚本和离线能力。记录 Git 提交、数据库版本、模型摘要、提示词版本及索引代次。
2. 发布前冻结写入，备份数据库、原文和当前配置清单。先执行向后兼容的扩展迁移，再启动数据库、模型和编码器、worker、API、网关。检查存活及就绪探针，验证登录、上传、发布、问答、引用、撤权。
3. 按部门小范围开放。监测首个有效回答耗时、总耗时 P95、排队深度、内存、推理失败率、无依据率和索引积压。日志只记请求编号、版本、耗时、数量和错误码。试点告警初值为连续三次探针失败、磁盘使用超过 85% 或出现越权事件。
4. 模型故障时提供已授权原文搜索，明确标记智能回答不可用。数据库或权限服务失效时拒绝访问。发现泄露立即暂停对应入口、保留审计并通知责任人。
5. 发布失败先暂停写入，回退应用镜像、模型和索引指针。若存在不兼容迁移，在隔离实例恢复发布前快照并核对新增写入，确认后再切流，不能直接覆盖线上数据库。
6. 每日加密备份数据库与原文到独立存储，保留 30 天，每月做隔离恢复演练。试点建议 RPO 24 小时、RTO 4 小时。恢复后核对文件摘要、权限、版本指针、引用抽样及已删除数据清单，达到要求才恢复服务。保留期和目标须在试点前确认。

## 官方资料

[千问 7B 权重和量化信息](https://ollama.com/library/qwen2.5:7b) · [1.5B 调试模型](https://ollama.com/library/qwen2.5:1.5b) · [Ollama 本地模式与上下文](https://docs.ollama.com/faq) · [Chat 接口](https://docs.ollama.com/api/chat) · [BGE 中文编码器](https://huggingface.co/BAAI/bge-small-zh-v1.5) · [pgvector](https://github.com/pgvector/pgvector)

